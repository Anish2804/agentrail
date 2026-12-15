// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {SessionKeyValidator} from "../src/modules/SessionKeyValidator.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 4 gate setup on Base Sepolia (84532 only; refuses any other chain).
///   Reuses the Phase 3 factory + passkey validator (deployments/84532.json); deploys the current SessionKeyValidator
///   (ADR-036 x402 slot nonces) unless SESSION_VALIDATOR already holds one; creates a FRESH account per run (salt =
///   block timestamp, or ACCOUNT_SALT to reuse a funded undeployed one: UTC-day slots belong to an account) with an agent session that may pay MERCHANT over x402;
///   funds it with ACCOUNT_USDC Circle USDC and an EntryPoint deposit for its one setup op (gas fees from env).
///   The owner passkey is the public demo test key and the agent key is derived from AGENT_SEED: testnet funds only,
///   amounts kept tiny. Writes e2e-out/phase4-84532-env.txt (KEY=value; the agent key is NOT written).
contract Phase4X402Testnet is ScriptSigning {
    IEntryPoint internal constant EP = IEntryPoint(0x0000000071727De22E5E9d8BAf0edAc6f37da032);
    string internal constant OUT = "e2e-out/phase4-84532-env.txt";
    uint32 internal constant MAX_TX_PER_DAY = 64;

    function run() external {
        require(block.chainid == 84_532, "Phase4X402Testnet: Base Sepolia only");
        uint256 deployerKey = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address deployer = vm.addr(deployerKey);
        AgentAccountFactory factory = AgentAccountFactory(vm.envAddress("FACTORY"));
        address passkey = vm.envAddress("PASSKEY_VALIDATOR");
        IERC20 usdc = IERC20(vm.envAddress("USDC"));
        address merchant = vm.envAddress("MERCHANT");
        uint256 agentKey = uint256(keccak256(abi.encode("agentrail.phase4.agent", vm.envBytes32("AGENT_SEED"))));
        uint128 maxPerTx = uint128(vm.envOr("MAX_PER_TX", uint256(10_000))); // 0.01 USDC
        uint256 accountUsdc = vm.envOr("ACCOUNT_USDC", uint256(100_000)); // 0.1 USDC
        uint256 depositWei = vm.envOr("ACCOUNT_DEPOSIT_WEI", uint256(0.0002 ether));
        uint256 maxFee = vm.envUint("MAX_FEE_WEI");
        uint256 priorityFee = vm.envUint("PRIORITY_FEE_WEI");

        address sessionsAddr = vm.envOr("SESSION_VALIDATOR", address(0));
        vm.startBroadcast(deployerKey);
        if (sessionsAddr == address(0) || sessionsAddr.code.length == 0) {
            sessionsAddr = address(new SessionKeyValidator());
        }
        SessionKeyValidator sessions = SessionKeyValidator(sessionsAddr);
        require(sessions.X402_NONCE_TAG() == keccak256("agentrail.x402.nonce.v1"), "validator predates ADR-036");
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        bytes memory initData = abi.encode(bytes32(x), bytes32(y), true, bytes("phase4-testnet-passkey"));
        // ACCOUNT_SALT reuses a funded but never deployed account (e.g. after a failed setup op)
        uint256 salt = vm.envOr("ACCOUNT_SALT", block.timestamp);
        address account = factory.getAddress(initData, salt);
        require(account.code.length == 0, "account exists");
        uint256 have = usdc.balanceOf(account);
        if (have < accountUsdc) require(usdc.transfer(account, accountUsdc - have), "usdc transfer");
        uint256 deposit = EP.balanceOf(account);
        if (deposit < depositWei) EP.depositTo{value: depositWei - deposit}(account);
        vm.stopBroadcast();

        address[] memory recipients = new address[](1);
        recipients[0] = merchant;
        SessionKeyValidator.SessionConfig memory cfg = SessionKeyValidator.SessionConfig({
            validAfter: uint48(block.timestamp - 60),
            validUntil: uint48(block.timestamp + 2 days),
            token: address(usdc),
            maxPerTx: maxPerTx,
            dailyLimit: maxPerTx * MAX_TX_PER_DAY, // 1271 per-payment cap = maxPerTx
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
        ops[0].preVerificationGas = 100_000;
        ops[0].gasFees = bytes32((priorityFee << 128) | maxFee);
        ops[0].signature = abi.encodePacked(passkey, _webauthn(EP.getUserOpHash(ops[0])));
        vm.startBroadcast(deployerKey);
        EP.handleOps(ops, payable(deployer));
        vm.stopBroadcast();
        require(sessions.isSessionActive(account, vm.addr(agentKey)), "agent session missing");

        if (vm.exists(OUT)) vm.removeFile(OUT);
        vm.writeLine(OUT, string.concat("PHASE4_USDC=", vm.toString(address(usdc))));
        vm.writeLine(OUT, string.concat("PHASE4_ACCOUNT=", vm.toString(account)));
        vm.writeLine(OUT, string.concat("PHASE4_VALIDATOR=", vm.toString(address(sessions))));
        vm.writeLine(OUT, string.concat("PHASE4_AGENT=", vm.toString(vm.addr(agentKey))));
        vm.writeLine(OUT, string.concat("PHASE4_MAX_TX_PER_DAY=", vm.toString(uint256(MAX_TX_PER_DAY))));
        vm.writeLine(OUT, string.concat("PHASE4_SETUP_BLOCK=", vm.toString(block.number)));
    }
}
