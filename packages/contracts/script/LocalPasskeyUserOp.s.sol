// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";
import {PasskeyValidator} from "../src/modules/PasskeyValidator.sol";
import {RecoveryExecutor} from "../src/modules/RecoveryExecutor.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {console} from "forge-std/Script.sol";

/// @notice Phase 1 gate on a real local chain (Anvil, chain 31337 only):
///         deploys EntryPoint v0.7 (pinned source), PasskeyValidator, AgentAccountFactory, MockUSDC; then submits
///         ONE UserOperation that deploys a passkey-owned AgentAccount from initCode and pays 2.5 USDC.
///         The passkey assertion is produced with forge's P-256 signer in the exact browser WebAuthn format.
/// Run:   make e2e   (requires `make up`)
contract LocalPasskeyUserOp is ScriptSigning {
    function run() external {
        require(block.chainid == 31_337, "LocalPasskeyUserOp: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        address deployer = vm.addr(deployerKey);
        address merchant = address(0x00000000000000000000000000000000000CA5E1);

        vm.startBroadcast(deployerKey);
        EntryPoint ep = new EntryPoint();
        PasskeyValidator passkey = new PasskeyValidator();
        AgentAccountFactory factory = new AgentAccountFactory(
            IEntryPoint(address(ep)), address(passkey), address(new RecoveryExecutor()), deployer
        );
        MockUSDC usdc = new MockUSDC(deployer);
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        bytes memory initData = abi.encode(bytes32(x), bytes32(y), true, bytes("local-demo-passkey"));
        address account = factory.getAddress(initData, 0);
        usdc.mint(account, 10_000_000); // 10 USDC (6 decimals) to the not-yet-deployed account
        ep.depositTo{value: 1 ether}(account); // gas prefund (paymaster arrives in Phase 3)
        vm.stopBroadcast();

        PackedUserOperation memory op;
        op.sender = account;
        op.nonce = ep.getNonce(account, 0);
        op.initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, 0)));
        op.callData = abi.encodeCall(
            AgentAccount.execute,
            (
                bytes32(0),
                abi.encodePacked(address(usdc), uint256(0), abi.encodeCall(usdc.transfer, (merchant, 2_500_000)))
            )
        );
        op.accountGasLimits = bytes32((uint256(800_000) << 128) | uint256(150_000));
        op.preVerificationGas = 60_000;
        op.gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
        op.signature = abi.encodePacked(address(passkey), _webauthn(ep.getUserOpHash(op)));

        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.startBroadcast(deployerKey);
        ep.handleOps(ops, payable(deployer));
        vm.stopBroadcast();

        require(usdc.balanceOf(merchant) == 2_500_000, "payment not received");
        require(account.code.length > 0, "account not deployed");
        console.log("entryPoint", address(ep));
        console.log("factory", address(factory));
        console.log("passkeyValidator", address(passkey));
        console.log("usdc", address(usdc));
        console.log("account", account);
        console.log("merchant USDC (base units)", usdc.balanceOf(merchant));
    }
}
