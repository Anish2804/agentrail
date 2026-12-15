// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";
import {PasskeyValidator} from "../src/modules/PasskeyValidator.sol";
import {SessionKeyValidator} from "../src/modules/SessionKeyValidator.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 4 gate setup on a real local chain (Anvil 31337 only): a fresh AgentRail account whose agent may pay
///         the merchant over x402 (ERC-3009 + ERC-1271 session signatures, ADR-036). One passkey-signed op deploys the
///         account and installs the session validator with the agent's session. Writes e2e-out/phase4-env.txt
///         (KEY=value) for scripts/e2e-phase4.sh. The agent key is a throwaway local key.
contract Phase4X402 is ScriptSigning {
    uint256 internal constant AGENT = 0xA6E174;
    uint128 internal constant MAX_PER_TX = 1_000_000; // 1 USDC
    uint128 internal constant DAILY_LIMIT = 64_000_000; // 64 USDC: 1271 per-payment cap = min(1, 64 / 64) = 1 USDC
    uint32 internal constant MAX_TX_PER_DAY = 64;
    string internal constant OUT = "e2e-out/phase4-env.txt";

    function run() external {
        require(block.chainid == 31_337, "Phase4X402: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        address payable deployer = payable(vm.addr(deployerKey));
        address merchant = vm.envAddress("PHASE4_MERCHANT");

        vm.startBroadcast(deployerKey);
        EntryPoint ep = new EntryPoint();
        PasskeyValidator passkey = new PasskeyValidator();
        AgentAccountFactory factory = new AgentAccountFactory(IEntryPoint(address(ep)), address(passkey), deployer);
        MockUSDC usdc = new MockUSDC(deployer);
        SessionKeyValidator sessions = new SessionKeyValidator();
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        bytes memory initData = abi.encode(bytes32(x), bytes32(y), true, bytes("phase4-demo-passkey"));
        address account = factory.getAddress(initData, 4);
        usdc.mint(account, 100_000_000); // 100 USDC
        ep.depositTo{value: 1 ether}(account);
        vm.stopBroadcast();

        address[] memory recipients = new address[](1);
        recipients[0] = merchant;
        SessionKeyValidator.SessionConfig memory cfg = SessionKeyValidator.SessionConfig({
            validAfter: uint48(block.timestamp - 60),
            validUntil: uint48(block.timestamp + 7 days),
            token: address(usdc),
            maxPerTx: MAX_PER_TX,
            dailyLimit: DAILY_LIMIT,
            maxTxPerDay: MAX_TX_PER_DAY,
            allow1271: true
        });
        bytes memory sessionInit =
            abi.encode(vm.addr(AGENT), cfg, recipients, new SessionKeyValidator.CallPermission[](0));

        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0].sender = account;
        ops[0].nonce = 0;
        ops[0].initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, 4)));
        ops[0].callData = abi.encodeCall(AgentAccount.installModule, (1, address(sessions), sessionInit));
        ops[0].accountGasLimits = bytes32((uint256(1_500_000) << 128) | uint256(500_000));
        ops[0].preVerificationGas = 80_000;
        ops[0].gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
        ops[0].signature = abi.encodePacked(address(passkey), _webauthn(ep.getUserOpHash(ops[0])));
        vm.startBroadcast(deployerKey);
        ep.handleOps(ops, deployer);
        vm.stopBroadcast();
        require(sessions.isSessionActive(account, vm.addr(AGENT)), "agent session missing");

        if (vm.exists(OUT)) vm.removeFile(OUT);
        vm.writeLine(OUT, string.concat("PHASE4_USDC=", vm.toString(address(usdc))));
        vm.writeLine(OUT, string.concat("PHASE4_ACCOUNT=", vm.toString(account)));
        vm.writeLine(OUT, string.concat("PHASE4_VALIDATOR=", vm.toString(address(sessions))));
        vm.writeLine(OUT, string.concat("PHASE4_AGENT=", vm.toString(vm.addr(AGENT))));
        vm.writeLine(OUT, string.concat("PHASE4_AGENT_KEY=", vm.toString(bytes32(AGENT))));
        vm.writeLine(OUT, string.concat("PHASE4_MAX_TX_PER_DAY=", vm.toString(uint256(MAX_TX_PER_DAY))));
    }
}
