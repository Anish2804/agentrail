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

    MockUSDC internal usdc;
    ComputeMarketplace internal market;
    address internal owner = makeAddr("owner");
    address internal provider = makeAddr("provider");
    address internal buyer = makeAddr("buyer");
    uint256 internal workerKey = 0xC0FFEE;
    address internal worker;
    uint256 internal nonce;

    function setUp() public virtual {
        worker = vm.addr(workerKey);
        usdc = new MockUSDC(address(this));
        market = new ComputeMarketplace(usdc, owner, defaultParams());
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
