// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Gas of a session-key USDC payment through EntryPoint.handleOps (no P-256 involved: secp256k1 session key),
///         with and without SpendGuardHook. Snapshot group: snapshots/guardrails.json. Reproduce: `make gas`.
contract GuardrailsGasTest is GuardrailsTest {
    function _measure(string memory name, PackedUserOperation memory op) internal {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.prank(bundler, bundler);
        vm.startSnapshotGas("guardrails", name);
        ep.handleOps(ops, bundler);
        vm.stopSnapshotGas();
    }

    function test_gas_sessionPayment_withHook() public {
        _measure("session_usdcTransfer_first_withHook", pay(merchant, 1_000_000));
        vm.warp(block.timestamp + 1 hours);
        _measure("session_usdcTransfer_next_withHook", pay(merchant, 1_000_000));
        assertEq(usdc.balanceOf(merchant), 2_000_000);
    }

    function test_gas_sessionPayment_withoutHook() public {
        require(handleOk(ownerOp(abi.encodeCall(account.uninstallModule, (4, address(guard), "")))));
        _measure("session_usdcTransfer_first_noHook", pay(merchant, 1_000_000));
        vm.warp(block.timestamp + 1 hours);
        _measure("session_usdcTransfer_next_noHook", pay(merchant, 1_000_000));
        assertEq(usdc.balanceOf(merchant), 2_000_000);
    }

    function test_gas_rejectedOverDailyLimit_stillCostsGas() public {
        require(handleOk(pay(merchant, 5_000_000)));
        require(handleOk(pay(merchant, 3_000_000)));
        _measure("session_overDailyLimit_includedButReverted", pay(merchant, 1));
    }
}
