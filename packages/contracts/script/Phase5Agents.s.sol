// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";
import {PasskeyValidator} from "../src/modules/PasskeyValidator.sol";
import {RecoveryExecutor} from "../src/modules/RecoveryExecutor.sol";
import {SessionKeyValidator} from "../src/modules/SessionKeyValidator.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 5b gate setup (Anvil 31337 only): two AgentRail accounts for an agent-to-agent payment.
///         ORCHESTRATOR account: its agent may pay only the RESEARCH account (x402, ERC-1271, ADR-036).
///         RESEARCH account: its agent may pay only the merchant (the demo paid API).
///         Each account is deployed with one passkey-signed op that installs the session validator with its agent's
///         session. Writes e2e-out/phase5-env.txt (KEY=value) for scripts/e2e-phase5b.sh. Agent keys are throwaway
///         local keys.
contract Phase5Agents is ScriptSigning {
    uint256 internal constant ORCH_AGENT = 0xA6E175;
    uint256 internal constant RESEARCH_AGENT = 0xA6E176;
    uint256 internal constant ORCH_SALT = 5;
    uint256 internal constant RESEARCH_SALT = 6;
    uint128 internal constant MAX_PER_TX = 1_000_000; // 1 USDC
    uint128 internal constant DAILY_LIMIT = 64_000_000; // per-payment cap min(1, 64 / 64) = 1 USDC
    uint32 internal constant MAX_TX_PER_DAY = 64;
    string internal constant OUT = "e2e-out/phase5-env.txt";

    EntryPoint internal ep;
    PasskeyValidator internal passkey;
    AgentAccountFactory internal factory;
    MockUSDC internal usdc;
    SessionKeyValidator internal sessions;
    bytes internal initData;

    function run() external {
        require(block.chainid == 31_337, "Phase5Agents: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        address payable deployer = payable(vm.addr(deployerKey));
        address merchant = vm.envAddress("PHASE5_MERCHANT");

        vm.startBroadcast(deployerKey);
        ep = new EntryPoint();
        passkey = new PasskeyValidator();
        factory = new AgentAccountFactory(
            IEntryPoint(address(ep)), address(passkey), address(new RecoveryExecutor()), deployer
        );
        usdc = new MockUSDC(deployer);
        sessions = new SessionKeyValidator();
        vm.stopBroadcast();
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        initData = abi.encode(bytes32(x), bytes32(y), true, bytes("phase5-demo-passkey"));

        address research = factory.getAddress(initData, RESEARCH_SALT);
        address orch = factory.getAddress(initData, ORCH_SALT);
        _deploy(deployerKey, RESEARCH_SALT, RESEARCH_AGENT, merchant);
        _deploy(deployerKey, ORCH_SALT, ORCH_AGENT, research);
        require(sessions.isSessionActive(research, vm.addr(RESEARCH_AGENT)), "research session missing");
        require(sessions.isSessionActive(orch, vm.addr(ORCH_AGENT)), "orchestrator session missing");

        if (vm.exists(OUT)) vm.removeFile(OUT);
        vm.writeLine(OUT, string.concat("PHASE5_USDC=", vm.toString(address(usdc))));
        vm.writeLine(OUT, string.concat("PHASE5_VALIDATOR=", vm.toString(address(sessions))));
        vm.writeLine(OUT, string.concat("PHASE5_ORCH_ACCOUNT=", vm.toString(orch)));
        vm.writeLine(OUT, string.concat("PHASE5_ORCH_AGENT=", vm.toString(vm.addr(ORCH_AGENT))));
        vm.writeLine(OUT, string.concat("PHASE5_ORCH_AGENT_KEY=", vm.toString(bytes32(ORCH_AGENT))));
        vm.writeLine(OUT, string.concat("PHASE5_RESEARCH_ACCOUNT=", vm.toString(research)));
        vm.writeLine(OUT, string.concat("PHASE5_RESEARCH_AGENT=", vm.toString(vm.addr(RESEARCH_AGENT))));
        vm.writeLine(OUT, string.concat("PHASE5_RESEARCH_AGENT_KEY=", vm.toString(bytes32(RESEARCH_AGENT))));
    }

    /// @dev Funds the counterfactual account, then deploys it with the agent's session (recipient: `payee` only).
    function _deploy(uint256 deployerKey, uint256 salt, uint256 agentKey, address payee) internal {
        address account = factory.getAddress(initData, salt);
        vm.startBroadcast(deployerKey);
        usdc.mint(account, 100_000_000); // 100 USDC
        ep.depositTo{value: 1 ether}(account);
        vm.stopBroadcast();

        address[] memory recipients = new address[](1);
        recipients[0] = payee;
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
            abi.encode(vm.addr(agentKey), cfg, recipients, new SessionKeyValidator.CallPermission[](0));

        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0].sender = account;
        ops[0].nonce = 0;
        ops[0].initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, salt)));
        ops[0].callData = abi.encodeCall(AgentAccount.installModule, (1, address(sessions), sessionInit));
        ops[0].accountGasLimits = bytes32((uint256(1_500_000) << 128) | uint256(500_000));
        ops[0].preVerificationGas = 80_000;
        ops[0].gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
        ops[0].signature = abi.encodePacked(address(passkey), _webauthn(ep.getUserOpHash(ops[0])));
        vm.startBroadcast(deployerKey);
        ep.handleOps(ops, payable(vm.addr(deployerKey)));
        vm.stopBroadcast();
    }
}
