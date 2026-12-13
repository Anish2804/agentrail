// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Vm} from "forge-std/Test.sol";

/// @notice Phase 1 gate, in-EVM: passkey-signed UserOps through the real EntryPoint v0.7.
contract PasskeyUserOpTest is AgentRailTest {
    address internal merchant = makeAddr("merchant");

    function test_ownerUserOp_transfersUsdc() public {
        usdc.mint(address(account), 100 * USDC_1);
        vm.recordLogs();
        handle(ownerOp(usdcTransferCall(merchant, 25 * USDC_1)));
        (bool found, bool success) = lastOpSucceeded(vm.getRecordedLogs());
        assertTrue(found && success, "userOp not successful");
        assertEq(usdc.balanceOf(merchant), 25 * USDC_1);
        assertEq(usdc.balanceOf(address(account)), 75 * USDC_1);
    }

    function test_counterfactualDeploy_viaInitCode_thenExecute() public {
        uint256 key = 0xB0B;
        bytes memory initData = initDataFor(key, true);
        address predicted = factory.getAddress(initData, 42);
        assertEq(predicted.code.length, 0);
        usdc.mint(predicted, 10 * USDC_1); // funds can arrive before deployment
        vm.deal(predicted, 1 ether); // prefund for gas (no paymaster until Phase 3)

        PackedUserOperation memory op = buildOp(predicted, usdcTransferCall(merchant, 3 * USDC_1));
        op.initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, 42)));
        op = signWithPasskey(op, key);
        vm.recordLogs();
        handle(op);
        (, bool success) = lastOpSucceeded(vm.getRecordedLogs());

        assertTrue(success);
        assertGt(predicted.code.length, 0, "not deployed");
        assertEq(AgentAccount(payable(predicted)).ownerValidator(), address(passkey));
        assertEq(usdc.balanceOf(merchant), 3 * USDC_1);
    }

    function test_wrongPasskey_rejectedByEntryPoint() public {
        usdc.mint(address(account), 100 * USDC_1);
        PackedUserOperation memory op =
            signWithPasskey(buildOp(address(account), usdcTransferCall(merchant, USDC_1)), 0xBAD);
        expectFailedOp("AA24 signature error");
        handle(op);
        assertEq(usdc.balanceOf(merchant), 0);
    }

    function test_tamperedCallData_afterSigning_rejected() public {
        usdc.mint(address(account), 100 * USDC_1);
        PackedUserOperation memory op = ownerOp(usdcTransferCall(merchant, USDC_1));
        op.callData = usdcTransferCall(merchant, 99 * USDC_1); // userOpHash changes -> passkey sig invalid
        expectFailedOp("AA24 signature error");
        handle(op);
    }

    function test_replayedUserOp_rejectedByNonce() public {
        usdc.mint(address(account), 100 * USDC_1);
        PackedUserOperation memory op = ownerOp(usdcTransferCall(merchant, USDC_1));
        handle(op);
        expectFailedOp("AA25 invalid account nonce");
        handle(op);
        assertEq(usdc.balanceOf(merchant), USDC_1);
    }
}
