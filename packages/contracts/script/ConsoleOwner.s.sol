// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../src/core/AgentAccount.sol";
import {PasskeyValidator} from "../src/modules/PasskeyValidator.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Local console setup (Anvil 31337 only, ADR-043): makes a passkey created in the browser the owner of a
///         local demo account. The account's current owner, the public demo passkey, signs one owner UserOp:
///         `configureModule(ownerValidator, rotatePasskey(x, y, requireUV = true, credentialId))`.
///         Env: CONSOLE_ACCOUNT, CONSOLE_PASSKEY_X, CONSOLE_PASSKEY_Y, CONSOLE_CREDENTIAL_ID (bytes, hex),
///         ANVIL_DEPLOYER_PRIVATE_KEY (pays handleOps). On a real chain the owner rotates with their own passkey.
contract ConsoleOwner is ScriptSigning {
    function run() external {
        require(block.chainid == 31_337, "ConsoleOwner: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        AgentAccount account = AgentAccount(payable(vm.envAddress("CONSOLE_ACCOUNT")));
        bytes32 x = vm.envBytes32("CONSOLE_PASSKEY_X");
        bytes32 y = vm.envBytes32("CONSOLE_PASSKEY_Y");
        bytes memory credentialId = vm.envBytes("CONSOLE_CREDENTIAL_ID");
        PasskeyValidator passkey = PasskeyValidator(account.ownerValidator());
        EntryPoint ep = EntryPoint(payable(address(account.entryPoint())));

        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0].sender = address(account);
        ops[0].nonce = ep.getNonce(address(account), 0);
        ops[0].callData = abi.encodeCall(
            AgentAccount.configureModule,
            (address(passkey), abi.encodeCall(passkey.rotatePasskey, (abi.encode(x, y, true, credentialId))))
        );
        ops[0].accountGasLimits = bytes32((uint256(300_000) << 128) | uint256(200_000)); // verification, call
        ops[0].preVerificationGas = 80_000;
        ops[0].gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
        ops[0].signature = abi.encodePacked(address(passkey), _webauthn(ep.getUserOpHash(ops[0])));

        vm.startBroadcast(deployerKey);
        ep.handleOps(ops, payable(vm.addr(deployerKey)));
        vm.stopBroadcast();
        PasskeyValidator.Passkey memory pk = passkey.passkeyOf(address(account));
        require(pk.x == x && pk.y == y, "ConsoleOwner: passkey not rotated");
    }
}
