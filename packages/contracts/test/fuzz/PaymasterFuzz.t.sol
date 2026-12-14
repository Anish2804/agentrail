// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentPaymaster} from "../../src/paymaster/AgentPaymaster.sol";
import {PaymasterTest} from "../utils/PaymasterTest.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Vm} from "forge-std/Test.sol";

/// @notice TOKEN mode under user-chosen (sponsor-signed) gas limits and fees: whatever the limits, the token charge
///         covers what the EntryPoint billed the paymaster deposit, the charge never exceeds the prefund, and the
///         account gets exactly prefund - charge back.
contract PaymasterFuzzTest is PaymasterTest {
    function setUp() public override {
        super.setUp();
        approvePaymaster(100 * USDC_1);
        vm.prank(pmOwner);
        AgentPaymaster.Config memory c = defaultPmConfig();
        c.maxCostPerOp = 1 ether;
        pm.setConfig(c);
    }

    function testFuzz_token_chargeCoversDeposit(
        uint32 callGas,
        uint32 postOpGas,
        uint32 pvg,
        uint64 maxFee,
        uint64 prio,
        uint256 price,
        bool failExecution
    ) public {
        callGas = uint32(bound(callGas, 120_000, 3_000_000));
        postOpGas = uint32(bound(postOpGas, MIN_POSTOP_GAS, 3_000_000));
        pvg = uint32(bound(pvg, 50_000, 500_000));
        maxFee = uint64(bound(maxFee, 1, 20 gwei));
        prio = uint64(bound(prio, 0, maxFee));
        price = bound(price, MIN_PRICE, 10_000e6);
        vm.fee(maxFee / 2);
        // Failing case: 5 USDC already spent, so 4 more passes validation but breaks the 8 USDC daily cap in execution.
        if (failExecution) require(handleOk(sponsoredPay(merchant, 5_000_000, sponsored())), "pre-spend");

        PackedUserOperation memory op =
            buildOp(address(account), viaUserOp(usdcTransferCall(merchant, failExecution ? 4_000_000 : 1)));
        op.accountGasLimits = bytes32((uint256(400_000) << 128) | uint256(callGas));
        op.preVerificationGas = pvg;
        op.gasFees = bytes32((uint256(prio) << 128) | uint256(maxFee));
        Sponsorship memory s = inToken();
        s.price = price;
        s.postOpGas = postOpGas;
        op = signSession(sponsor_(op, s), AGENT_KEY);

        uint256 prefund = pm.tokenCost(
            (400_000 + uint256(callGas) + pvg + PM_VERIFICATION_GAS + postOpGas) * maxFee
                + (uint256(POSTOP_OVERHEAD) + (uint256(callGas) + postOpGas) / 10) * maxFee,
            price
        );
        // The transfer itself must fit the 100 USDC approval and the balance: keep the prefund affordable.
        vm.assume(prefund <= 80 * USDC_1);

        uint256 depositBefore = pm.getDeposit();
        uint256 accountUsdc = usdc.balanceOf(address(account));
        vm.recordLogs();
        handle(op);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        (uint256 charged, bool found) = charged_(logs);
        assertTrue(found);
        (, bool success) = lastOpSucceeded(logs);
        if (failExecution) assertFalse(success);
        uint256 spentWei = depositBefore - pm.getDeposit();
        assertGe(charged, pm.tokenCost(spentWei, price), "deposit subsidised a token op");
        assertLe(charged, prefund);
        // A low fuzzed callGasLimit can also make execution run out of gas: gas is charged either way.
        uint256 paidOut = success ? 1 : 0;
        assertEq(usdc.balanceOf(address(account)), accountUsdc - charged - paidOut);
        assertEq(usdc.balanceOf(address(pm)), charged);
    }

    function charged_(Vm.Log[] memory logs) internal view returns (uint256 charged, bool found) {
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(pm) && logs[i].topics[0] == AgentPaymaster.GasPaidInToken.selector) {
                (charged,) = abi.decode(logs[i].data, (uint256, uint256));
                found = true;
            }
        }
    }
}
