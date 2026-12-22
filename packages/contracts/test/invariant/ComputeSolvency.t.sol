// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../../src/compute/ComputeMarketplace.sol";
import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {ComputeTest} from "../utils/ComputeTest.sol";
import {Test} from "forge-std/Test.sol";

/// @notice Random sequences of provider, buyer, relayer and owner actions (and stray token transfers).
contract ComputeHandler is Test {
    ComputeMarketplace internal market;
    MockUSDC internal usdc;
    address internal owner;
    address[3] public providers;
    uint256[3] internal keys = [uint256(0xA11), 0xB22, 0xC33];
    address[3] public buyers;
    uint256 internal nonce;
    uint256[] public jobs;

    /// @dev Ghost: total ever paid out by the contract vs total ever paid in.
    uint256 public ghostIn;
    uint256 public ghostOut;
    /// @dev Coverage counters: how often each path really happened (checked after each run).
    uint256 public created;
    uint256 public submitted;
    uint256 public finalized;
    uint256 public reclaimed;
    uint256 public claimed;
    uint256 public challenged;
    uint256 public slashed;
    uint256 public falseChallenges;
    uint256 public expired;
    uint256[2] internal verifierKeys; // ascending by address, both current verifiers

    constructor(ComputeMarketplace market_, MockUSDC usdc_, address owner_, uint256[2] memory verifierKeys_) {
        market = market_;
        usdc = usdc_;
        owner = owner_;
        verifierKeys = verifierKeys_;
        for (uint256 i; i < 3; ++i) {
            providers[i] = makeAddr(string.concat("provider", vm.toString(i)));
            buyers[i] = makeAddr(string.concat("buyer", vm.toString(i)));
            vm.prank(providers[i]);
            usdc.approve(address(market), type(uint256).max);
            vm.prank(buyers[i]);
            usdc.approve(address(market), type(uint256).max);
        }
    }

    function bootstrap() external {
        for (uint256 i; i < 3; ++i) {
            vm.prank(providers[i]);
            market.register(vm.addr(keys[i]), 500e6);
        }
        ghostIn += 1500e6;
    }

    function _balanceDelta(function() internal f) internal {
        uint256 before = usdc.balanceOf(address(market));
        f();
        uint256 afterBal = usdc.balanceOf(address(market));
        if (afterBal > before) ghostIn += afterBal - before;
        else ghostOut += before - afterBal;
    }

    uint256 private _i;
    uint256 private _a;

    function register(uint256 i, uint256 amount) external {
        _i = i % 3;
        _a = bound(amount, 100e6, 1000e6);
        _balanceDelta(_register);
    }

    function _register() internal {
        vm.prank(providers[_i]);
        try market.register(vm.addr(keys[_i]), uint128(_a)) {} catch {}
    }

    function addStake(uint256 i, uint256 amount) external {
        _i = i % 3;
        _a = bound(amount, 1, 500e6);
        _balanceDelta(_addStake);
    }

    function _addStake() internal {
        vm.prank(providers[_i]);
        try market.addStake(uint128(_a)) {} catch {}
    }

    function requestUnstake(uint256 i, uint256 amount) external {
        vm.prank(providers[i % 3]);
        try market.requestUnstake(uint128(bound(amount, 1, 1000e6))) {} catch {}
    }

    function cancelUnstake(uint256 i) external {
        vm.prank(providers[i % 3]);
        try market.cancelUnstake() {} catch {}
    }

    function setActive(uint256 i, bool active) external {
        vm.prank(providers[i % 3]);
        try market.setActive(active) {} catch {}
    }

    function withdrawStake(uint256 i) external {
        _i = i % 3;
        _balanceDelta(_withdrawStake);
    }

    function _withdrawStake() internal {
        vm.prank(providers[_i]);
        try market.withdrawStake() {} catch {}
    }

    uint256 private _b;
    uint256 private _price;
    bool private _viaTransfer;

    function createJob(uint256 p, uint256 b, uint256 price, bool viaTransfer) external {
        _i = p % 3;
        _b = b % 3;
        _price = bound(price, 1, 50e6);
        _viaTransfer = viaTransfer;
        _balanceDelta(_createJob);
    }

    function _createJob() internal {
        ComputeMarketplace.Quote memory q = ComputeMarketplace.Quote({
            provider: providers[_i],
            buyer: buyers[_b],
            modelId: keccak256("model"),
            inputHash: keccak256(abi.encode(nonce)),
            price: uint128(_price),
            deadline: uint48(block.timestamp + 10 minutes),
            expiry: uint48(block.timestamp + 1 minutes),
            nonce: ++nonce
        });
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(keys[_i], market.quoteDigest(q));
        vm.startPrank(buyers[_b]);
        if (_viaTransfer) usdc.transfer(address(market), _price);
        try market.createJob(q, abi.encodePacked(r, s, v)) returns (uint256 id) {
            jobs.push(id);
            ++created;
        } catch {}
        vm.stopPrank();
    }

    function submitReceipt(uint256 j, bytes32 output) external {
        if (jobs.length == 0) return;
        uint256 id = jobs[j % jobs.length];
        ComputeMarketplace.Job memory job = market.jobOf(id);
        uint256 k;
        for (; k < 3 && providers[k] != job.provider; ++k) {}
        if (k == 3) return;
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(keys[k], market.receiptDigest(id, job.modelId, job.inputHash, output));
        try market.submitReceipt(id, output, abi.encodePacked(r, s, v)) {
            ++submitted;
        } catch {}
    }

    function finalize(uint256 j) external {
        if (jobs.length == 0) return;
        try market.finalize(jobs[j % jobs.length]) {
            ++finalized;
        } catch {}
    }

    function reclaim(uint256 j) external {
        if (jobs.length == 0) return;
        try market.reclaim(jobs[j % jobs.length]) {
            ++reclaimed;
        } catch {}
    }

    function challenge(uint256 j, uint256 who) external {
        if (jobs.length == 0) return;
        _j = jobs[j % jobs.length];
        _b = who % 3;
        _balanceDelta(_challenge);
    }

    uint256 private _j;

    function _challenge() internal {
        vm.prank(buyers[_b]);
        try market.challenge(_j) {
            ++challenged;
        } catch {}
    }

    /// @dev Two verifiers attest either the receipt's output (false challenge) or another one (the provider cheated).
    function resolve(uint256 j, bool honest) external {
        if (jobs.length == 0) return;
        uint256 id = jobs[j % jobs.length];
        bytes32 receiptOut = market.jobOf(id).outputHash;
        bytes32 out = honest ? receiptOut : keccak256(abi.encode("wrong", receiptOut));
        bytes32 digest = market.attestationDigest(id, receiptOut, out);
        address[] memory vs = new address[](2);
        bytes[] memory sigs = new bytes[](2);
        for (uint256 i; i < 2; ++i) {
            vs[i] = vm.addr(verifierKeys[i]);
            (uint8 v, bytes32 r, bytes32 s) = vm.sign(verifierKeys[i], digest);
            sigs[i] = abi.encodePacked(r, s, v);
        }
        try market.resolveChallenge(id, out, vs, sigs) {
            if (honest) ++falseChallenges;
            else ++slashed;
        } catch {}
    }

    function expire(uint256 j) external {
        if (jobs.length == 0) return;
        try market.expireChallenge(jobs[j % jobs.length]) {
            ++expired;
        } catch {}
    }

    address private _who;

    function claim(uint256 who) external {
        _who = who % 2 == 0 ? providers[who % 3] : buyers[who % 3];
        _balanceDelta(_claim);
    }

    function _claim() internal {
        vm.prank(_who);
        try market.claim() {
            ++claimed;
        } catch {}
    }

    function withdrawFees() external {
        _balanceDelta(_withdrawFees);
    }

    function _withdrawFees() internal {
        vm.prank(owner);
        try market.withdrawFees(owner) {} catch {}
    }

    function strayTransfer(uint256 b, uint256 amount) external {
        _b = b % 3;
        _a = bound(amount, 1, 5e6);
        _balanceDelta(_stray);
    }

    function _stray() internal {
        vm.prank(buyers[_b]);
        usdc.transfer(address(market), _a);
    }

    function warp(uint256 secs) external {
        vm.warp(block.timestamp + bound(secs, 1, 3 days));
    }
}

contract ComputeSolvencyInvariantTest is ComputeTest {
    ComputeHandler internal handler;

    function setUp() public override {
        super.setUp();
        handler = new ComputeHandler(market, usdc, owner, [verifierKeys[0], verifierKeys[1]]);
        for (uint256 i; i < 3; ++i) {
            usdc.mint(handler.providers(i), 10_000e6);
            usdc.mint(handler.buyers(i), 10_000e6);
        }
        handler.bootstrap(); // providers start registered, so job paths are reachable within the run depth
        targetContract(address(handler));
        bytes4[] memory sel = new bytes4[](18);
        (sel[0], sel[1], sel[2], sel[3], sel[4]) =
        (
            ComputeHandler.register.selector,
            ComputeHandler.addStake.selector,
            ComputeHandler.requestUnstake.selector,
            ComputeHandler.cancelUnstake.selector,
            ComputeHandler.setActive.selector
        );
        (sel[5], sel[6], sel[7], sel[8], sel[9]) =
        (
            ComputeHandler.withdrawStake.selector,
            ComputeHandler.createJob.selector,
            ComputeHandler.submitReceipt.selector,
            ComputeHandler.finalize.selector,
            ComputeHandler.reclaim.selector
        );
        (sel[10], sel[11], sel[12], sel[13], sel[14]) =
        (
            ComputeHandler.claim.selector,
            ComputeHandler.withdrawFees.selector,
            ComputeHandler.strayTransfer.selector,
            ComputeHandler.warp.selector,
            ComputeHandler.createJob.selector // twice: jobs are the point
        );
        (sel[15], sel[16], sel[17]) =
        (ComputeHandler.challenge.selector, ComputeHandler.resolve.selector, ComputeHandler.expire.selector);
        targetSelector(FuzzSelector({addr: address(handler), selectors: sel}));
        excludeSender(address(market));
    }

    /// @notice The handler really reaches every job path (a handler whose calls all fail would prove nothing).
    function test_handler_reachesEveryPath() public {
        handler.createJob(0, 0, 3e6, false);
        handler.createJob(1, 1, 2e6, true); // funded by a same-transaction transfer
        handler.createJob(2, 2, 1e6, false);
        handler.submitReceipt(0, keccak256("out"));
        handler.submitReceipt(1, keccak256("out"));
        handler.warp(2 hours);
        handler.finalize(0);
        handler.finalize(1);
        handler.reclaim(2);
        handler.claim(0); // provider0 earnings
        handler.claim(5); // buyer2 refund
        handler.withdrawFees();
        assertEq(handler.created(), 3);
        assertEq(handler.submitted(), 2);
        assertEq(handler.finalized(), 2);
        assertEq(handler.reclaimed(), 1);
        assertEq(handler.claimed(), 2);
        invariant_solvent();
        invariant_conservation();
        invariant_lockedMatchesOpenJobs();
        invariant_liabilitiesMatchState();
        invariant_slashCountMatchesJobs();
    }

    /// @notice Every dispute path is reached: slash, false challenge, expiry.
    function test_handler_reachesEveryDisputePath() public {
        for (uint256 i; i < 3; ++i) {
            handler.createJob(i, i, 2e6, i == 1);
            handler.submitReceipt(i, keccak256("out"));
            handler.challenge(i, i + 1); // a buyer of another job challenges
        }
        handler.resolve(0, false); // provider0 cheated
        handler.resolve(1, true); // false challenge
        handler.warp(1 days);
        handler.expire(2);
        assertEq(handler.challenged(), 3);
        assertEq(handler.slashed(), 1);
        assertEq(handler.falseChallenges(), 1);
        assertEq(handler.expired(), 1);
        invariant_solvent();
        invariant_conservation();
        invariant_lockedMatchesOpenJobs();
        invariant_liabilitiesMatchState();
        invariant_slashCountMatchesJobs();
    }

    /// @notice A provider's slash count equals its jobs in Slashed status.
    function invariant_slashCountMatchesJobs() public view {
        uint256 n = market.nextJobId();
        for (uint256 i; i < 3; ++i) {
            address p = handler.providers(i);
            uint256 count;
            for (uint256 id = 1; id < n; ++id) {
                ComputeMarketplace.Job memory j = market.jobOf(id);
                if (j.provider == p && j.status == ComputeMarketplace.Status.Slashed) ++count;
            }
            assertEq(market.slashCount(p), count);
        }
    }

    /// @notice The contract can always pay everything it owes.
    function invariant_solvent() public view {
        assertGe(usdc.balanceOf(address(market)), market.liabilities());
    }

    /// @notice Nothing leaves except what came in (no value is created).
    function invariant_conservation() public view {
        // the fixture's provider staked 200e6 in setUp, outside the handler
        assertEq(handler.ghostIn() + 200e6 - handler.ghostOut(), usdc.balanceOf(address(market)));
    }

    /// @notice The contract's running totals equal what its per-provider, per-job and per-account state says it
    ///         owes (so `invariant_solvent` is not checking the contract against itself).
    function invariant_liabilitiesMatchState() public view {
        uint256 owed = market.feesAccrued();
        address[7] memory accounts;
        accounts[0] = provider;
        for (uint256 i; i < 3; ++i) {
            accounts[1 + i] = handler.providers(i);
            accounts[4 + i] = handler.buyers(i);
        }
        for (uint256 k; k < accounts.length; ++k) {
            ComputeMarketplace.Provider memory p = market.providerOf(accounts[k]);
            owed += uint256(p.stake) + p.locked + p.unstaking + market.claimable(accounts[k]);
        }
        uint256 n = market.nextJobId();
        for (uint256 id = 1; id < n; ++id) {
            ComputeMarketplace.Job memory j = market.jobOf(id);
            if (_open(j.status)) owed += j.price;
            if (j.status == ComputeMarketplace.Status.Challenged) owed += market.challengeOf(id).bond;
        }
        assertEq(market.liabilities(), owed);
        assertGe(usdc.balanceOf(address(market)), owed);
    }

    /// @notice Each provider's locked collateral equals the collateral of its open jobs.
    function invariant_lockedMatchesOpenJobs() public view {
        uint256 n = market.nextJobId();
        address[4] memory ps = [provider, address(0), address(0), address(0)];
        for (uint256 i; i < 3; ++i) ps[i + 1] = handler.providers(i);
        for (uint256 k; k < ps.length; ++k) {
            uint256 sum;
            for (uint256 id = 1; id < n; ++id) {
                ComputeMarketplace.Job memory j = market.jobOf(id);
                if (j.provider == ps[k] && _open(j.status)) sum += j.collateral;
            }
            assertEq(market.providerOf(ps[k]).locked, sum);
        }
    }

    /// @dev Jobs whose price is still escrowed and whose collateral is still locked.
    function _open(ComputeMarketplace.Status s) internal pure returns (bool) {
        return s == ComputeMarketplace.Status.Created || s == ComputeMarketplace.Status.Submitted
            || s == ComputeMarketplace.Status.Challenged;
    }
}
