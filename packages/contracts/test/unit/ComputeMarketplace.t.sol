// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../../src/compute/ComputeMarketplace.sol";
import {ComputeTest} from "../utils/ComputeTest.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

contract ComputeMarketplaceTest is ComputeTest {
    // ------------------------------------------------------------------ deploy / admin

    function test_constructor() public view {
        assertEq(address(market.token()), address(usdc));
        assertEq(market.owner(), owner);
        assertEq(market.params().minStake, MIN_STAKE);
        assertEq(market.nextJobId(), 1);
    }

    function test_constructor_rejectsZeroToken() public {
        vm.expectRevert(ComputeMarketplace.ZeroAddress.selector);
        new ComputeMarketplace(IERC20(address(0)), owner, defaultParams(), defaultDispute());
    }

    function test_setParams_bounds() public {
        ComputeMarketplace.Params memory p = defaultParams();
        vm.startPrank(owner);
        p.feeBps = 1001;
        vm.expectRevert(ComputeMarketplace.InvalidParams.selector);
        market.setParams(p);
        p = defaultParams();
        p.collateralBps = 50_001;
        vm.expectRevert(ComputeMarketplace.InvalidParams.selector);
        market.setParams(p);
        p = defaultParams();
        p.minStake = 0;
        vm.expectRevert(ComputeMarketplace.InvalidParams.selector);
        market.setParams(p);
        p = defaultParams();
        p.unstakeDelay = WINDOW - 1; // stake must stay slashable through the challenge window
        vm.expectRevert(ComputeMarketplace.InvalidParams.selector);
        market.setParams(p);
        p = defaultParams();
        p.challengeWindow = 31 days;
        p.unstakeDelay = 31 days;
        vm.expectRevert(ComputeMarketplace.InvalidParams.selector);
        market.setParams(p);
        p = defaultParams();
        p.feeBps = 1000;
        p.collateralBps = 50_000;
        market.setParams(p);
        vm.stopPrank();
        assertEq(market.params().feeBps, 1000);
    }

    function test_admin_onlyOwner() public {
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(this)));
        market.setParams(defaultParams());
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(this)));
        market.setPaused(true);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(this)));
        market.withdrawFees(address(this));
    }

    function test_pause_blocksNewWorkOnly() public {
        uint256 jobId = createJob(PRICE);
        vm.prank(owner);
        market.setPaused(true);
        ComputeMarketplace.Quote memory q = quote(PRICE);
        bytes memory sig = signQuote(q);
        vm.prank(buyer);
        vm.expectRevert(ComputeMarketplace.Paused.selector);
        market.createJob(q, sig);
        vm.prank(makeAddr("p2"));
        vm.expectRevert(ComputeMarketplace.Paused.selector);
        market.register(worker, MIN_STAKE);
        // everything that releases funds still works while paused
        submit(jobId);
        vm.warp(block.timestamp + WINDOW);
        market.finalize(jobId);
        vm.prank(provider);
        market.claim();
        vm.prank(owner);
        market.withdrawFees(owner);
        assertSolvent();
    }

    // ------------------------------------------------------------------ providers

    function test_register() public view {
        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(p.signer, worker);
        assertTrue(p.active);
        assertEq(p.stake, 200e6);
        assertEq(usdc.balanceOf(address(market)), 200e6);
        assertEq(market.liabilities(), 200e6);
    }

    function test_register_errors() public {
        vm.prank(provider);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.AlreadyRegistered.selector, provider));
        market.register(worker, MIN_STAKE);
        address p2 = makeAddr("p2");
        vm.startPrank(p2);
        vm.expectRevert(ComputeMarketplace.ZeroAddress.selector);
        market.register(address(0), MIN_STAKE);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.StakeBelowMinimum.selector, MIN_STAKE - 1, MIN_STAKE));
        market.register(worker, MIN_STAKE - 1);
        vm.stopPrank();
    }

    function test_unregistered_errors() public {
        address stranger = makeAddr("stranger");
        vm.startPrank(stranger);
        bytes memory err = abi.encodeWithSelector(ComputeMarketplace.NotRegistered.selector, stranger);
        vm.expectRevert(err);
        market.setSigner(worker);
        vm.expectRevert(err);
        market.setActive(false);
        vm.expectRevert(err);
        market.addStake(1);
        vm.expectRevert(err);
        market.requestUnstake(1);
        vm.expectRevert(err);
        market.cancelUnstake();
        vm.expectRevert(err);
        market.withdrawStake();
        vm.stopPrank();
    }

    function test_setSigner_invalidatesOldQuotesAndReceipts() public {
        uint256 jobId = createJob(PRICE);
        ComputeMarketplace.Quote memory q = quote(PRICE);
        bytes memory oldSig = signQuote(q);
        vm.prank(provider);
        vm.expectRevert(ComputeMarketplace.ZeroAddress.selector);
        market.setSigner(address(0));
        vm.prank(provider);
        market.setSigner(vm.addr(0xBEEF));
        vm.prank(buyer);
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.createJob(q, oldSig);
        bytes memory oldReceipt = receipt(jobId, OUTPUT);
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.submitReceipt(jobId, OUTPUT, oldReceipt);
        market.submitReceipt(jobId, OUTPUT, sign(0xBEEF, market.receiptDigest(jobId, MODEL, INPUT, OUTPUT)));
    }

    function test_addStake() public {
        vm.prank(provider);
        vm.expectRevert(ComputeMarketplace.ZeroAmount.selector);
        market.addStake(0);
        vm.prank(provider);
        market.addStake(50e6);
        assertEq(market.providerOf(provider).stake, 250e6);
        assertEq(market.liabilities(), 250e6);
    }

    function test_unstake_delayAndWithdraw() public {
        vm.prank(provider);
        market.requestUnstake(100e6);
        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(p.stake, 100e6);
        assertEq(p.unstaking, 100e6);
        assertEq(p.unstakeReadyAt, block.timestamp + UNSTAKE_DELAY);
        vm.prank(provider);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.UnstakeNotReady.selector, p.unstakeReadyAt));
        market.withdrawStake();
        vm.warp(p.unstakeReadyAt);
        uint256 before = usdc.balanceOf(provider);
        vm.prank(provider);
        market.withdrawStake();
        assertEq(usdc.balanceOf(provider) - before, 100e6);
        assertEq(market.liabilities(), 100e6);
        vm.prank(provider);
        vm.expectRevert(ComputeMarketplace.NothingToWithdraw.selector);
        market.withdrawStake();
        assertSolvent();
    }

    function test_unstake_activeProviderKeepsMinimum() public {
        vm.startPrank(provider);
        vm.expectRevert(ComputeMarketplace.ZeroAmount.selector);
        market.requestUnstake(0);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.InsufficientStake.selector, 201e6, 200e6));
        market.requestUnstake(201e6);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.StakeBelowMinimum.selector, 99e6, MIN_STAKE));
        market.requestUnstake(101e6);
        market.setActive(false);
        market.requestUnstake(200e6); // inactive: may leave entirely
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.StakeBelowMinimum.selector, 0, MIN_STAKE));
        market.setActive(true);
        vm.stopPrank();
    }

    function test_unstake_lockedCollateralCannotLeave() public {
        createJob(50e6); // locks 100e6 of 200e6
        vm.prank(provider);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.InsufficientStake.selector, 101e6, 100e6));
        market.requestUnstake(101e6);
    }

    function test_unstake_cancelAndRestart() public {
        vm.startPrank(provider);
        vm.expectRevert(ComputeMarketplace.NothingToWithdraw.selector);
        market.cancelUnstake();
        market.requestUnstake(50e6);
        vm.warp(block.timestamp + 1 days);
        market.requestUnstake(10e6); // restarts the delay for the whole queue
        assertEq(market.providerOf(provider).unstakeReadyAt, block.timestamp + UNSTAKE_DELAY);
        market.cancelUnstake();
        vm.stopPrank();
        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(p.stake, 200e6);
        assertEq(p.unstaking, 0);
    }

    // ------------------------------------------------------------------ jobs: happy path

    function test_job_fullLifecycle() public {
        uint256 b0 = usdc.balanceOf(buyer);
        uint256 jobId = createJob(PRICE);
        assertEq(jobId, 1);
        assertEq(b0 - usdc.balanceOf(buyer), PRICE);
        ComputeMarketplace.Job memory j = market.jobOf(jobId);
        assertEq(uint8(j.status), uint8(ComputeMarketplace.Status.Created));
        assertEq(j.collateral, 2 * PRICE);
        assertEq(j.fee, PRICE / 20);
        assertEq(market.providerOf(provider).locked, 2 * PRICE);
        assertEq(market.liabilities(), 200e6 + PRICE);

        vm.expectEmit(true, false, false, true, address(market));
        emit ComputeMarketplace.ReceiptSubmitted(jobId, OUTPUT, block.timestamp + WINDOW);
        submit(jobId);
        j = market.jobOf(jobId);
        assertEq(uint8(j.status), uint8(ComputeMarketplace.Status.Submitted));
        assertEq(j.outputHash, OUTPUT);

        vm.warp(j.finalizeAfter - 1);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.ChallengeWindowOpen.selector, j.finalizeAfter));
        market.finalize(jobId);
        vm.warp(j.finalizeAfter);
        market.finalize(jobId);

        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(p.locked, 0);
        assertEq(p.stake, 200e6);
        assertEq(p.completed, 1);
        assertEq(market.claimable(provider), PRICE - PRICE / 20);
        assertEq(market.feesAccrued(), PRICE / 20);
        assertSolvent();

        uint256 p0 = usdc.balanceOf(provider);
        vm.prank(provider);
        assertEq(market.claim(), PRICE - PRICE / 20);
        assertEq(usdc.balanceOf(provider) - p0, PRICE - PRICE / 20);
        vm.prank(provider);
        vm.expectRevert(ComputeMarketplace.NothingToWithdraw.selector);
        market.claim();
        vm.prank(owner);
        market.withdrawFees(owner);
        assertEq(usdc.balanceOf(owner), PRICE / 20);
        vm.prank(owner);
        vm.expectRevert(ComputeMarketplace.NothingToWithdraw.selector);
        market.withdrawFees(owner);
        vm.prank(owner);
        vm.expectRevert(ComputeMarketplace.ZeroAddress.selector);
        market.withdrawFees(address(0));
        assertEq(market.liabilities(), 200e6);
        assertEq(usdc.balanceOf(address(market)), 200e6);
    }

    function test_job_reclaimAfterDeadline() public {
        uint256 jobId = createJob(PRICE);
        uint48 deadline = market.jobOf(jobId).deadline;
        vm.warp(deadline);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.DeadlineNotPassed.selector, deadline));
        market.reclaim(jobId);
        vm.warp(deadline + 1);
        bytes memory r = receipt(jobId, OUTPUT);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.DeadlinePassed.selector, deadline));
        market.submitReceipt(jobId, OUTPUT, r);
        vm.prank(makeAddr("anyone"));
        market.reclaim(jobId);
        assertEq(market.claimable(buyer), PRICE);
        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(p.locked, 0);
        assertEq(p.missed, 1);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Reclaimed)
        );
        market.reclaim(jobId);
        uint256 b0 = usdc.balanceOf(buyer);
        vm.prank(buyer);
        market.claim();
        assertEq(usdc.balanceOf(buyer) - b0, PRICE);
        assertSolvent();
    }

    function test_job_statusGuards() public {
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, 9, ComputeMarketplace.Status.None)
        );
        market.finalize(9);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, 9, ComputeMarketplace.Status.None)
        );
        market.submitReceipt(9, OUTPUT, "");
        uint256 jobId = createJob(PRICE);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Created)
        );
        market.finalize(jobId);
        submit(jobId);
        bytes memory r = receipt(jobId, OUTPUT);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Submitted)
        );
        market.submitReceipt(jobId, OUTPUT, r);
        vm.warp(block.timestamp + 1 days);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Submitted)
        );
        market.reclaim(jobId); // a submitted job is not reclaimable, even after the deadline
        market.finalize(jobId);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Finalized)
        );
        market.finalize(jobId);
    }

    function test_job_openJobsKeepTheirFeeAndWindow() public {
        uint256 jobId = createJob(PRICE);
        ComputeMarketplace.Params memory p = defaultParams();
        p.feeBps = 1000;
        p.challengeWindow = 2 days;
        vm.prank(owner);
        market.setParams(p);
        assertEq(market.jobOf(jobId).fee, PRICE / 20); // fee fixed at creation
        submit(jobId); // window read at receipt time
        assertEq(market.jobOf(jobId).finalizeAfter, block.timestamp + 2 days);
    }

    // ------------------------------------------------------------------ jobs: quote checks

    function test_createJob_quoteChecks() public {
        ComputeMarketplace.Quote memory q = quote(PRICE);
        bytes memory sig = signQuote(q);

        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.NotBuyer.selector, address(this), buyer));
        market.createJob(q, sig);

        vm.startPrank(buyer);
        ComputeMarketplace.Quote memory bad = quote(PRICE); // a copy: memory structs alias
        bad.price = 0;
        bytes memory badSig = signQuote(bad);
        vm.expectRevert(ComputeMarketplace.ZeroAmount.selector);
        market.createJob(bad, badSig);

        vm.warp(q.expiry + 1);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.QuoteExpired.selector, q.expiry));
        market.createJob(q, sig);
        vm.warp(q.expiry);

        bad = quote(PRICE);
        bad.deadline = uint48(block.timestamp);
        badSig = signQuote(bad);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.BadDeadline.selector, bad.deadline));
        market.createJob(bad, badSig);
        bad.deadline = uint48(block.timestamp + 30 days + 1);
        badSig = signQuote(bad);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.BadDeadline.selector, bad.deadline));
        market.createJob(bad, badSig);

        bad = quote(PRICE);
        bad.provider = makeAddr("nobody");
        badSig = signQuote(bad);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.ProviderInactive.selector, bad.provider));
        market.createJob(bad, badSig);

        bad = quote(PRICE);
        badSig = sign(0xBAD, market.quoteDigest(bad));
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.createJob(bad, badSig);
        bad.price = PRICE + 1; // tampered after signing
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.createJob(bad, sig);

        market.createJob(q, sig);
        bytes32 digest = market.quoteDigest(q);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.QuoteAlreadyUsed.selector, digest));
        market.createJob(q, sig);
        vm.stopPrank();
    }

    function test_createJob_inactiveProvider() public {
        vm.prank(provider);
        market.setActive(false);
        ComputeMarketplace.Quote memory q = quote(PRICE);
        bytes memory sig = signQuote(q);
        vm.prank(buyer);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.ProviderInactive.selector, provider));
        market.createJob(q, sig);
    }

    function test_createJob_needsFreeStakeForCollateral() public {
        createJob(100e6); // locks all 200e6
        ComputeMarketplace.Quote memory q = quote(1);
        bytes memory sig = signQuote(q);
        vm.prank(buyer);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.InsufficientStake.selector, 2, 0));
        market.createJob(q, sig);
    }

    function test_receipt_bindsJobModelInputAndOutput() public {
        uint256 jobId = createJob(PRICE);
        uint256 other = createJob(PRICE);
        bytes32 h = keccak256("other");
        bytes[4] memory wrong = [
            sign(workerKey, market.receiptDigest(other, MODEL, INPUT, OUTPUT)),
            sign(workerKey, market.receiptDigest(jobId, h, INPUT, OUTPUT)),
            sign(workerKey, market.receiptDigest(jobId, MODEL, h, OUTPUT)),
            sign(workerKey, market.receiptDigest(jobId, MODEL, INPUT, h))
        ];
        for (uint256 i; i < wrong.length; ++i) {
            vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
            market.submitReceipt(jobId, OUTPUT, wrong[i]);
        }
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.submitReceipt(jobId, OUTPUT, hex"00");
    }

    // ------------------------------------------------------------------ funding sources

    function test_fund_fromSurplusInSameTransaction() public {
        // what a session key does: transfer(marketplace, price) then createJob, batched in one UserOp
        address agent = makeAddr("agent");
        usdc.mint(agent, PRICE);
        ComputeMarketplace.Quote memory q = quote(PRICE);
        q.buyer = agent;
        bytes memory sig = signQuote(q);
        assertEq(market.surplus(), 0);
        vm.startPrank(agent);
        usdc.transfer(address(market), PRICE); // no approval needed
        assertEq(market.surplus(), PRICE);
        market.createJob(q, sig);
        vm.stopPrank();
        assertEq(market.surplus(), 0);
        assertEq(usdc.allowance(agent, address(market)), 0);
        assertEq(market.liabilities(), usdc.balanceOf(address(market)));
    }

    /// @dev Regression (ADR-048, found by the Phase 7 gate): a buyer with credit who batches transfer + createJob
    ///      paid with the credit, and the transferred amount was left for the next caller to spend.
    function test_fund_transferIsNotLeftBehindWhenTheBuyerHasCredit() public {
        uint256 id = createJob(PRICE);
        vm.warp(block.timestamp + 11 minutes);
        market.reclaim(id);
        assertEq(market.claimable(buyer), PRICE);
        vm.prank(buyer);
        usdc.transfer(address(market), PRICE); // same transaction as createJob
        createJob(PRICE);
        assertEq(market.surplus(), 0, "the transfer paid for the job");
        assertEq(market.claimable(buyer), PRICE, "the credit is still the buyer's");
        assertSolvent();
    }

    function test_fund_surplusThenCreditThenTransferFrom() public {
        uint256 jobId = createJob(PRICE);
        vm.warp(market.jobOf(jobId).deadline + 1);
        market.reclaim(jobId); // buyer credit: PRICE
        uint256 b0 = usdc.balanceOf(buyer);
        vm.prank(buyer);
        usdc.transfer(address(market), 1e6); // surplus 1e6
        createJob(PRICE + 2e6); // surplus 1e6, credit PRICE, transferFrom 1e6
        assertEq(market.claimable(buyer), 0);
        assertEq(market.surplus(), 0);
        assertEq(b0 - usdc.balanceOf(buyer), 2e6);
        assertEq(market.liabilities(), usdc.balanceOf(address(market)));
    }

    function test_fund_partialCreditOnly() public {
        uint256 jobId = createJob(PRICE);
        vm.warp(market.jobOf(jobId).deadline + 1);
        market.reclaim(jobId);
        createJob(PRICE / 2); // paid from credit alone
        assertEq(market.claimable(buyer), PRICE / 2);
        assertSolvent();
    }

    function test_fund_withoutFundsReverts() public {
        address poor = makeAddr("poor");
        ComputeMarketplace.Quote memory q = quote(PRICE);
        q.buyer = poor;
        bytes memory sig = signQuote(q);
        vm.prank(poor);
        vm.expectRevert(); // ERC20InsufficientAllowance
        market.createJob(q, sig);
    }

    function test_fund_surplusIsNotStakeOrEscrow() public {
        createJob(PRICE);
        // the contract holds stake + escrow; none of it is surplus
        assertEq(market.surplus(), 0);
        address agent = makeAddr("agent");
        ComputeMarketplace.Quote memory q = quote(PRICE);
        q.buyer = agent;
        bytes memory sig = signQuote(q);
        vm.prank(agent);
        vm.expectRevert();
        market.createJob(q, sig);
    }

    // ------------------------------------------------------------------ fuzz

    function testFuzz_lifecycle_accountsExactly(uint128 price, uint16 feeBps, uint16 collateralBps, bool deliver)
        public
    {
        feeBps = uint16(bound(feeBps, 0, 1000));
        collateralBps = uint16(bound(collateralBps, 0, 50_000));
        price = uint128(bound(price, 1, 40e6));
        ComputeMarketplace.Params memory p = defaultParams();
        p.feeBps = feeBps;
        p.collateralBps = collateralBps;
        vm.prank(owner);
        market.setParams(p);

        uint256 jobId = createJob(price);
        uint256 collateral = (uint256(price) * collateralBps) / 10_000;
        assertEq(market.providerOf(provider).locked, collateral);
        assertSolvent();
        if (deliver) {
            submit(jobId);
            vm.warp(block.timestamp + WINDOW);
            market.finalize(jobId);
            uint256 fee = (uint256(price) * feeBps) / 10_000;
            assertEq(market.claimable(provider) + market.feesAccrued(), price);
            assertEq(market.feesAccrued(), fee);
        } else {
            vm.warp(block.timestamp + 11 minutes);
            market.reclaim(jobId);
            assertEq(market.claimable(buyer), price);
        }
        ComputeMarketplace.Provider memory pr = market.providerOf(provider);
        assertEq(pr.locked, 0);
        assertEq(pr.stake, 200e6);
        assertEq(market.liabilities(), usdc.balanceOf(address(market)));
    }
}
