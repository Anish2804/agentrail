// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../../src/compute/ComputeMarketplace.sol";
import {ComputeTest} from "../utils/ComputeTest.sol";

/// @notice Gas of every ComputeMarketplace step (snapshots/compute.json; CI diffs it).
contract ComputeGasTest is ComputeTest {
    function test_gas_lifecycle() public {
        ComputeMarketplace.Quote memory q = quote(PRICE);
        bytes memory sig = signQuote(q);
        vm.prank(buyer);
        vm.startSnapshotGas("compute", "createJob_transferFrom");
        uint256 jobId = market.createJob(q, sig);
        vm.stopSnapshotGas();

        bytes memory r = receipt(jobId, OUTPUT);
        vm.startSnapshotGas("compute", "submitReceipt");
        market.submitReceipt(jobId, OUTPUT, r);
        vm.stopSnapshotGas();

        vm.warp(block.timestamp + WINDOW);
        vm.startSnapshotGas("compute", "finalize");
        market.finalize(jobId);
        vm.stopSnapshotGas();

        vm.prank(provider);
        vm.startSnapshotGas("compute", "claim");
        market.claim();
        vm.stopSnapshotGas();
    }

    function test_gas_createJob_fromSameTxTransfer() public {
        ComputeMarketplace.Quote memory q = quote(PRICE);
        bytes memory sig = signQuote(q);
        vm.startPrank(buyer);
        usdc.transfer(address(market), PRICE);
        vm.startSnapshotGas("compute", "createJob_surplus");
        market.createJob(q, sig);
        vm.stopSnapshotGas();
        vm.stopPrank();
    }

    function test_gas_reclaim() public {
        uint256 jobId = createJob(PRICE);
        vm.warp(block.timestamp + 11 minutes);
        vm.startSnapshotGas("compute", "reclaim");
        market.reclaim(jobId);
        vm.stopSnapshotGas();
    }

    function test_gas_register() public {
        address p2 = makeAddr("p2");
        usdc.mint(p2, MIN_STAKE);
        vm.startPrank(p2);
        usdc.approve(address(market), MIN_STAKE);
        vm.startSnapshotGas("compute", "register");
        market.register(worker, MIN_STAKE);
        vm.stopSnapshotGas();
        vm.stopPrank();
    }

    function test_gas_disputes() public {
        uint256 slashJob = createJob(PRICE);
        submit(slashJob);
        uint256 falseJob = createJob(PRICE);
        submit(falseJob);
        vm.prank(challenger);
        vm.startSnapshotGas("compute", "challenge");
        market.challenge(slashJob);
        vm.stopSnapshotGas();
        challengeJob(falseJob);

        (address[] memory vs, bytes[] memory sigs) = attest(slashJob, WRONG, two());
        vm.startSnapshotGas("compute", "resolveChallenge_slash");
        market.resolveChallenge(slashJob, WRONG, vs, sigs);
        vm.stopSnapshotGas();

        (vs, sigs) = attest(falseJob, OUTPUT, two());
        vm.startSnapshotGas("compute", "resolveChallenge_false");
        market.resolveChallenge(falseJob, OUTPUT, vs, sigs);
        vm.stopSnapshotGas();
    }

    function test_gas_expireChallenge() public {
        uint256 jobId = createJob(PRICE);
        submit(jobId);
        challengeJob(jobId);
        vm.warp(block.timestamp + VERDICT_WINDOW + 1);
        vm.startSnapshotGas("compute", "expireChallenge");
        market.expireChallenge(jobId);
        vm.stopSnapshotGas();
    }
}
