// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";
import {PasskeyValidator} from "../src/modules/PasskeyValidator.sol";
import {RecoveryExecutor} from "../src/modules/RecoveryExecutor.sol";
import {SessionKeyValidator} from "../src/modules/SessionKeyValidator.sol";
import {SpendGuardHook} from "../src/modules/SpendGuardHook.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 2 milestone on a real local chain (Anvil 31337 only).
///   Broadcast (setup): deploy EntryPoint v0.7, PasskeyValidator, factory, MockUSDC, SessionKeyValidator,
///   SpendGuardHook; one passkey-signed bundle deploys the account, installs the session validator with agent A's
///   session, installs the hook, and grants agent B a session.
///   Then pre-signs every scenario step (UserOps for later nonces, ERC-3009 authorizations) and writes them to
///   e2e-out/phase2-steps.txt. scripts/e2e-phase2.sh submits each step as a real transaction and checks the receipt.
///   Agents hold only their secp256k1 session keys (throwaway local keys); the owner key is the demo passkey.
contract Phase2Guardrails is ScriptSigning {
    /// @dev Throwaway local session keys (Anvil only).
    uint256 internal constant AGENT_A = 0xA6E17A;
    uint256 internal constant AGENT_B = 0xA6E17B;
    uint128 internal constant MAX_PER_TX = 5_000_000; // 5 USDC
    uint128 internal constant DAILY_LIMIT = 6_000_000; // 6 USDC per rolling 24h
    string internal constant OUT = "e2e-out/phase2-steps.txt";

    EntryPoint internal ep;
    PasskeyValidator internal passkey;
    SessionKeyValidator internal sessions;
    MockUSDC internal usdc;
    address internal account;
    address internal merchant = address(0x00000000000000000000000000000000000CA5E1);
    address internal stranger = address(0x000000000000000000000000000000000BaD0BAD);
    address payable internal beneficiary;

    function run() external {
        require(block.chainid == 31_337, "Phase2Guardrails: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        beneficiary = payable(vm.addr(deployerKey));

        vm.startBroadcast(deployerKey);
        ep = new EntryPoint();
        passkey = new PasskeyValidator();
        AgentAccountFactory factory = new AgentAccountFactory(
            IEntryPoint(address(ep)), address(passkey), address(new RecoveryExecutor()), beneficiary
        );
        usdc = new MockUSDC(beneficiary);
        sessions = new SessionKeyValidator();
        SpendGuardHook guard = new SpendGuardHook();
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        bytes memory initData = abi.encode(bytes32(x), bytes32(y), true, bytes("phase2-demo-passkey"));
        account = factory.getAddress(initData, 2);
        usdc.mint(account, 100_000_000); // 100 USDC
        ep.depositTo{value: 1 ether}(account);
        vm.stopBroadcast();

        // ---- setup bundle: deploy + install sessions(A) + install hook + grant B (owner passkey, nonces 0..2)
        PackedUserOperation[] memory setup = new PackedUserOperation[](3);
        bytes memory sessionInit = abi.encode(vm.addr(AGENT_A), _cfg(), _merchantOnly(), _noCalls());
        setup[0] = _ownerOp(0, abi.encodeCall(AgentAccount.installModule, (1, address(sessions), sessionInit)));
        setup[0].initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, 2)));
        setup[0] = _signOwner(setup[0]);
        address[] memory assets = new address[](1);
        assets[0] = address(usdc);
        uint128[] memory caps = new uint128[](1);
        caps[0] = 20_000_000;
        setup[1] = _signOwner(
            _ownerOp(1, abi.encodeCall(AgentAccount.installModule, (4, address(guard), abi.encode(assets, caps))))
        );
        setup[2] = _signOwner(
            _ownerOp(
                2,
                abi.encodeCall(
                    AgentAccount.configureModule,
                    (
                        address(sessions),
                        abi.encodeCall(sessions.enableSession, (vm.addr(AGENT_B), _cfg(), _merchantOnly(), _noCalls()))
                    )
                )
            )
        );
        vm.startBroadcast(deployerKey);
        ep.handleOps(setup, beneficiary);
        vm.stopBroadcast();
        require(sessions.isSessionActive(account, vm.addr(AGENT_A)), "agent A session missing");
        require(sessions.isSessionActive(account, vm.addr(AGENT_B)), "agent B session missing");

        // ---- scenario steps (pre-signed; executed and checked by scripts/e2e-phase2.sh)
        if (vm.exists(OUT)) vm.removeFile(OUT);
        vm.writeLine(OUT, string.concat("addr usdc ", vm.toString(address(usdc))));
        vm.writeLine(OUT, string.concat("addr account ", vm.toString(account)));
        vm.writeLine(OUT, string.concat("addr merchant ", vm.toString(merchant)));
        vm.writeLine(OUT, string.concat("addr stranger ", vm.toString(stranger)));
        vm.writeLine(OUT, string.concat("addr entrypoint ", vm.toString(address(ep))));

        _step("authorized_payment_2.5_USDC", 3, AGENT_A, _pay(merchant, 2_500_000), "success", "-");
        _step("wrong_recipient", 4, AGENT_A, _pay(stranger, 1_000_000), "rejected", "AA24");
        _step("over_per_tx_cap_6_USDC", 4, AGENT_A, _pay(merchant, 6_000_000), "rejected", "AA24");
        _step(
            "over_daily_cap_4_USDC_after_2.5_of_6",
            4,
            AGENT_A,
            _pay(merchant, 4_000_000),
            "opfailed",
            "WindowLimitExceeded"
        );
        _x402("x402_1271_payment_agentB_1_USDC", AGENT_B, 1_000_000, 0, "success", "-");
        _ownerStep(
            "owner_revokes_agentA",
            5,
            abi.encodeCall(
                AgentAccount.configureModule,
                (address(sessions), abi.encodeCall(sessions.revokeSession, (vm.addr(AGENT_A))))
            )
        );
        _step("after_revoke_agentA", 6, AGENT_A, _pay(merchant, 500_000), "rejected", "AA24");
        _ownerStep("owner_pauses_account", 6, abi.encodeCall(AgentAccount.setPaused, (true)));
        _step("after_pause_agentB", 7, AGENT_B, _pay(merchant, 500_000), "rejected", "AA24");
        _x402("after_pause_x402_1271_agentB", AGENT_B, 500_000, 1, "reverted", "InvalidSignature");
    }

    // ------------------------------------------------------------------ builders

    function _cfg() internal view returns (SessionKeyValidator.SessionConfig memory) {
        return SessionKeyValidator.SessionConfig({
            validAfter: uint48(block.timestamp - 60),
            validUntil: uint48(block.timestamp + 7 days),
            token: address(usdc),
            maxPerTx: MAX_PER_TX,
            dailyLimit: DAILY_LIMIT,
            maxTxPerDay: 5, // ERC-1271 per-payment cap = min(5, 6 / 5) = 1.2 USDC (ADR-036)
            allow1271: true
        });
    }

    function _merchantOnly() internal view returns (address[] memory r) {
        r = new address[](1);
        r[0] = merchant;
    }

    function _noCalls() internal pure returns (SessionKeyValidator.CallPermission[] memory) {
        return new SessionKeyValidator.CallPermission[](0);
    }

    function _pay(address to, uint256 amount) internal view returns (bytes memory) {
        bytes memory exec = abi.encodePacked(address(usdc), uint256(0), abi.encodeCall(usdc.transfer, (to, amount)));
        return
            abi.encodePacked(
                AgentAccount.executeUserOp.selector, abi.encodeCall(AgentAccount.execute, (bytes32(0), exec))
            );
    }

    function _ownerOp(uint256 nonce, bytes memory callData) internal view returns (PackedUserOperation memory op) {
        op.sender = account;
        op.nonce = nonce;
        op.callData = callData;
        op.accountGasLimits = bytes32((uint256(1_500_000) << 128) | uint256(500_000));
        op.preVerificationGas = 80_000;
        op.gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
    }

    function _signOwner(PackedUserOperation memory op) internal view returns (PackedUserOperation memory) {
        op.signature = abi.encodePacked(address(passkey), _webauthn(ep.getUserOpHash(op)));
        return op;
    }

    function _bundle(PackedUserOperation memory op) internal view returns (bytes memory) {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        return abi.encodeCall(ep.handleOps, (ops, beneficiary));
    }

    function _step(
        string memory name,
        uint256 nonce,
        uint256 key,
        bytes memory callData,
        string memory expect,
        string memory reason
    ) internal {
        PackedUserOperation memory op = _ownerOp(nonce, callData);
        op.accountGasLimits = bytes32((uint256(400_000) << 128) | uint256(300_000));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, MessageHashUtils.toEthSignedMessageHash(ep.getUserOpHash(op)));
        op.signature = abi.encodePacked(address(sessions), vm.addr(key), r, s, v);
        _write(name, address(ep), _bundle(op), expect, reason);
    }

    function _ownerStep(string memory name, uint256 nonce, bytes memory callData) internal {
        _write(name, address(ep), _bundle(_signOwner(_ownerOp(nonce, callData))), "success", "-");
    }

    /// @dev An x402 "exact" (ERC-3009) authorization signed by the agent's session key for the smart account; the
    ///      facilitator role (deployer EOA) settles it with the bytes-signature variant.
    function _x402(
        string memory name,
        uint256 key,
        uint256 value,
        uint256 slot,
        string memory expect,
        string memory reason
    ) internal {
        // ADR-036: the ERC-3009 nonce is the session's slot nonce for today
        bytes32 nonce = sessions.x402Nonce(account, vm.addr(key), block.timestamp / 1 days, slot);
        uint256 validAfter = block.timestamp - 60;
        uint256 validBefore = block.timestamp + 1 hours;
        bytes32 digest = MessageHashUtils.toTypedDataHash(
            usdc.DOMAIN_SEPARATOR(),
            keccak256(
                abi.encode(
                    usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(),
                    account,
                    merchant,
                    value,
                    validAfter,
                    validBefore,
                    nonce
                )
            )
        );
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, sessions.replaySafeHash(account, digest));
        bytes memory sig = abi.encodePacked(
            address(sessions),
            vm.addr(key),
            r,
            s,
            v,
            abi.encode(account, merchant, value, validAfter, validBefore, nonce),
            abi.encode(slot)
        );
        bytes memory data = abi.encodeWithSignature(
            "transferWithAuthorization(address,address,uint256,uint256,uint256,bytes32,bytes)",
            account,
            merchant,
            value,
            validAfter,
            validBefore,
            nonce,
            sig
        );
        _write(name, address(usdc), data, expect, reason);
    }

    /// @dev Line format: step <name> <to> <expected outcome> <expected revert reason or -> <calldata>
    function _write(string memory name, address to, bytes memory data, string memory expect, string memory reason)
        internal
    {
        vm.writeLine(
            OUT, string.concat("step ", name, " ", vm.toString(to), " ", expect, " ", reason, " ", vm.toString(data))
        );
    }
}
