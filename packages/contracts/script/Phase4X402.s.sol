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
///         With PHASE4_REUSE=true (the console demo) it uses the contracts of deployments/31337.json instead of
///         fresh ones, so the indexer, which follows that deployment, sees the account.
contract Phase4X402 is ScriptSigning {
    uint256 internal constant AGENT = 0xA6E174;
    uint128 internal constant MAX_PER_TX = 1_000_000; // 1 USDC
    uint128 internal constant DAILY_LIMIT = 64_000_000; // 64 USDC: 1271 per-payment cap = min(1, 64 / 64) = 1 USDC
    uint32 internal constant MAX_TX_PER_DAY = 64;
    string internal constant OUT = "e2e-out/phase4-env.txt";

    function _fresh(address owner)
        internal
        returns (EntryPoint, address, AgentAccountFactory, MockUSDC, SessionKeyValidator)
    {
        EntryPoint ep = new EntryPoint();
        address passkey = address(new PasskeyValidator());
        return (
            ep,
            passkey,
            new AgentAccountFactory(IEntryPoint(address(ep)), passkey, owner),
            new MockUSDC(owner),
            new SessionKeyValidator()
        );
    }

    function _deployed()
        internal
        view
        returns (EntryPoint, address, AgentAccountFactory, MockUSDC, SessionKeyValidator)
    {
        string memory dep = vm.readFile("deployments/31337.json");
        return (
            EntryPoint(payable(vm.parseJsonAddress(dep, ".entryPoint"))),
            vm.parseJsonAddress(dep, ".passkeyValidator"),
            AgentAccountFactory(vm.parseJsonAddress(dep, ".factory")),
            MockUSDC(vm.parseJsonAddress(dep, ".token")),
            SessionKeyValidator(vm.parseJsonAddress(dep, ".sessionValidator"))
        );
    }

    function run() external {
        require(block.chainid == 31_337, "Phase4X402: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        address payable deployer = payable(vm.addr(deployerKey));
        address merchant = vm.envAddress("PHASE4_MERCHANT");

        bool reuse = vm.envOr("PHASE4_REUSE", false);
        uint256 salt = reuse ? block.timestamp : 4;
        vm.startBroadcast(deployerKey);
        (EntryPoint ep, address passkey, AgentAccountFactory factory, MockUSDC usdc, SessionKeyValidator sessions) =
            reuse ? _deployed() : _fresh(deployer);
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        bytes memory initData = abi.encode(bytes32(x), bytes32(y), true, bytes("phase4-demo-passkey"));
        address account = factory.getAddress(initData, salt);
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
        ops[0].initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, salt)));
        ops[0].callData = abi.encodeCall(AgentAccount.installModule, (1, address(sessions), sessionInit));
        ops[0].accountGasLimits = bytes32((uint256(1_500_000) << 128) | uint256(500_000));
        ops[0].preVerificationGas = 80_000;
        ops[0].gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
        ops[0].signature = abi.encodePacked(passkey, _webauthn(ep.getUserOpHash(ops[0])));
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
