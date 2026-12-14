// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {PaymasterTest} from "../utils/PaymasterTest.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Gas of a session-key USDC payment (with SpendGuardHook) through EntryPoint.handleOps paid three ways: by
///         the account's own deposit (baseline, same as guardrails.json), SPONSORED, and TOKEN (USDC pre-charge +
///         refund). Snapshot group: snapshots/paymaster.json. Reproduce: `make gas`.
contract PaymasterGasTest is PaymasterTest {
    function _measure(string memory name, PackedUserOperation memory op) internal {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.prank(bundler, bundler);
        vm.startSnapshotGas("paymaster", name);
        ep.handleOps(ops, bundler);
        vm.stopSnapshotGas();
    }

    function test_gas_selfPaid_baseline() public {
        _measure("session_usdcTransfer_first_selfPaid", pay(merchant, 1_000_000));
        vm.warp(block.timestamp + 1 hours);
        _measure("session_usdcTransfer_next_selfPaid", pay(merchant, 1_000_000));
    }

    function test_gas_sponsored() public {
        _measure("session_usdcTransfer_first_sponsored", sponsoredPay(merchant, 1_000_000, sponsored()));
        vm.warp(block.timestamp + 1 hours);
        _measure("session_usdcTransfer_next_sponsored", sponsoredPay(merchant, 1_000_000, sponsored()));
    }

    function test_gas_token() public {
        approvePaymaster(50 * USDC_1);
        _measure("session_usdcTransfer_first_token", sponsoredPay(merchant, 1_000_000, inToken()));
        vm.warp(block.timestamp + 1 hours);
        _measure("session_usdcTransfer_next_token", sponsoredPay(merchant, 1_000_000, inToken()));
    }
}
