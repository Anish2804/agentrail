// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../../src/compute/ComputeMarketplace.sol";
import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {Test} from "forge-std/Test.sol";

/// @notice Fixture for ComputeMarketplace tests: USDC, a marketplace, a registered provider with a worker key.
abstract contract ComputeTest is Test {
    uint128 internal constant MIN_STAKE = 100e6;
    uint128 internal constant PRICE = 2e6;
    uint32 internal constant WINDOW = 1 hours;
    uint32 internal constant UNSTAKE_DELAY = 2 days;
    bytes32 internal constant MODEL = keccak256("onnx:mnist-12@sha256:deadbeef");
    bytes32 internal constant INPUT = keccak256("input-1");
    bytes32 internal constant OUTPUT = keccak256("output-1");
    bytes32 internal constant WRONG = keccak256("not-what-the-model-says");
    uint32 internal constant VERDICT_WINDOW = 30 minutes;
    uint128 internal constant MIN_BOND = 5e5;

    MockUSDC internal usdc;
    ComputeMarketplace internal market;
    address internal owner = makeAddr("owner");
    address internal provider = makeAddr("provider");
    address internal buyer = makeAddr("buyer");
    uint256 internal workerKey = 0xC0FFEE;
    address internal worker;
    uint256 internal nonce;
    /// @dev Verifiers, sorted by address after setUp (attestations must be ascending).
    uint256[3] internal verifierKeys = [uint256(0x7E51), 0x7E52, 0x7E53];
    address[3] internal verifiers;
    address internal challenger = makeAddr("challenger");

    function setUp() public virtual {
        worker = vm.addr(workerKey);
        usdc = new MockUSDC(address(this));
        market = new ComputeMarketplace(usdc, owner, defaultParams(), defaultDispute());
        _sortVerifiers();
        for (uint256 i; i < 3; ++i) {
            vm.prank(owner);
            market.setVerifier(verifiers[i], true);
        }
        usdc.mint(challenger, 1000e6);
        vm.prank(challenger);
        usdc.approve(address(market), type(uint256).max);
        usdc.mint(provider, 1000e6);
        usdc.mint(buyer, 1000e6);
        vm.prank(provider);
        usdc.approve(address(market), type(uint256).max);
        vm.prank(buyer);
        usdc.approve(address(market), type(uint256).max);
        vm.prank(provider);
        market.register(worker, 200e6);
    }

    function defaultParams() internal pure returns (ComputeMarketplace.Params memory) {
        return ComputeMarketplace.Params({
            unstakeDelay: UNSTAKE_DELAY,
            challengeWindow: WINDOW,
            feeBps: 500, // 5%
            collateralBps: 20_000, // 2x the price
            minStake: MIN_STAKE
        });
    }

    function defaultDispute() internal pure returns (ComputeMarketplace.DisputeParams memory) {
        return ComputeMarketplace.DisputeParams({
            verdictWindow: VERDICT_WINDOW,
            challengeBondBps: 5000, // half the price
            slashRewardBps: 5000,
            falseChallengeRewardBps: 6000,
            threshold: 2,
            minChallengeBond: MIN_BOND
        });
    }

    function _sortVerifiers() private {
        for (uint256 i; i < 3; ++i) {
            for (uint256 k = i + 1; k < 3; ++k) {
                if (vm.addr(verifierKeys[k]) < vm.addr(verifierKeys[i])) {
                    (verifierKeys[i], verifierKeys[k]) = (verifierKeys[k], verifierKeys[i]);
                }
            }
        }
        for (uint256 i; i < 3; ++i) verifiers[i] = vm.addr(verifierKeys[i]);
    }

    function challengeJob(uint256 jobId) internal returns (uint256 bond) {
        vm.prank(challenger);
        bond = market.challenge(jobId);
    }

    /// @dev Attestations of `output` for a job by verifiers `idx` (ascending indices give ascending addresses).
    function attest(uint256 jobId, bytes32 output, uint256[] memory idx)
        internal
        view
        returns (address[] memory vs, bytes[] memory sigs)
    {
        bytes32 digest = market.attestationDigest(jobId, market.jobOf(jobId).outputHash, output);
        vs = new address[](idx.length);
        sigs = new bytes[](idx.length);
        for (uint256 i; i < idx.length; ++i) {
            vs[i] = verifiers[idx[i]];
            sigs[i] = sign(verifierKeys[idx[i]], digest);
        }
    }

    function two() internal pure returns (uint256[] memory idx) {
        idx = new uint256[](2);
        (idx[0], idx[1]) = (0, 1);
    }

    function resolve(uint256 jobId, bytes32 output) internal {
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, output, two());
        market.resolveChallenge(jobId, output, vs, sigs);
    }

    function quote(uint128 price) internal returns (ComputeMarketplace.Quote memory q) {
        q = ComputeMarketplace.Quote({
            provider: provider,
            buyer: buyer,
            modelId: MODEL,
            inputHash: INPUT,
            price: price,
            deadline: uint48(block.timestamp + 10 minutes),
            expiry: uint48(block.timestamp + 1 minutes),
            nonce: ++nonce
        });
    }

    function sign(uint256 key, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }

    function signQuote(ComputeMarketplace.Quote memory q) internal view returns (bytes memory) {
        return sign(workerKey, market.quoteDigest(q));
    }

    function createJob(uint128 price) internal returns (uint256 jobId) {
        ComputeMarketplace.Quote memory q = quote(price);
        bytes memory sig = signQuote(q);
        vm.prank(buyer);
        jobId = market.createJob(q, sig);
    }

    function receipt(uint256 jobId, bytes32 output) internal view returns (bytes memory) {
        return sign(workerKey, market.receiptDigest(jobId, MODEL, INPUT, output));
    }

    function submit(uint256 jobId) internal {
        market.submitReceipt(jobId, OUTPUT, receipt(jobId, OUTPUT));
    }

    function assertSolvent() internal view {
        assertGe(usdc.balanceOf(address(market)), market.liabilities(), "insolvent");
    }
}
