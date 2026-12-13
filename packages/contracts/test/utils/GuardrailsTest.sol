// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {SessionKeyValidator} from "../../src/modules/SessionKeyValidator.sol";
import {SpendGuardHook} from "../../src/modules/SpendGuardHook.sol";
import {AgentRailTest} from "./AgentRailTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 2 fixture: the passkey-owned account gets a SessionKeyValidator and a SpendGuardHook, installed and
///         configured through real owner (passkey) UserOps, plus one agent session key that may pay USDC to
///         `merchant` (5 USDC per op, 8 USDC per rolling 24h, 10 ops per 24h, 7 days).
abstract contract GuardrailsTest is AgentRailTest {
    uint256 internal constant AGENT_KEY = 0xA6E17;
    uint256 internal constant T0 = 1_750_000_000;
    uint128 internal constant MAX_PER_TX = 5_000_000; // 5 USDC
    uint128 internal constant DAILY_LIMIT = 8_000_000; // 8 USDC
    uint32 internal constant MAX_TX_PER_DAY = 10;
    uint128 internal constant HOOK_CAP = 20_000_000; // 20 USDC account-wide

    SessionKeyValidator internal sessions;
    SpendGuardHook internal guard;
    address internal agent;
    address internal merchant;
    address internal stranger;

    function setUp() public virtual override {
        super.setUp();
        vm.warp(T0);
        sessions = new SessionKeyValidator();
        guard = new SpendGuardHook();
        agent = vm.addr(AGENT_KEY);
        merchant = makeAddr("merchant");
        stranger = makeAddr("stranger");
        vm.label(address(sessions), "SessionKeyValidator");
        vm.label(address(guard), "SpendGuardHook");
        usdc.mint(address(account), 100 * USDC_1);

        require(handleOk(ownerOp(abi.encodeCall(account.installModule, (1, address(sessions), "")))), "install sk");
        require(
            handleOk(ownerOp(abi.encodeCall(account.installModule, (4, address(guard), hookInit(HOOK_CAP))))), "hook"
        );
        require(handleOk(ownerOp(enableCall(agent, defaultConfig(), oneRecipient(merchant), noCalls()))), "enable");
    }

    // ------------------------------------------------------------------ config builders

    function defaultConfig() internal view returns (SessionKeyValidator.SessionConfig memory) {
        return SessionKeyValidator.SessionConfig({
            validAfter: uint48(T0),
            validUntil: uint48(T0 + 7 days),
            token: address(usdc),
            maxPerTx: MAX_PER_TX,
            dailyLimit: DAILY_LIMIT,
            maxTxPerDay: MAX_TX_PER_DAY,
            allow1271: true
        });
    }

    function hookInit(uint128 cap) internal view returns (bytes memory) {
        address[] memory assets = new address[](1);
        assets[0] = address(usdc);
        uint128[] memory caps = new uint128[](1);
        caps[0] = cap;
        return abi.encode(assets, caps);
    }

    function oneRecipient(address r) internal pure returns (address[] memory list) {
        list = new address[](1);
        list[0] = r;
    }

    function noCalls() internal pure returns (SessionKeyValidator.CallPermission[] memory) {
        return new SessionKeyValidator.CallPermission[](0);
    }

    /// @dev Owner-side call data: configureModule(sessions, enableSession(...)).
    function enableCall(
        address signer,
        SessionKeyValidator.SessionConfig memory cfg,
        address[] memory recipients,
        SessionKeyValidator.CallPermission[] memory calls
    ) internal view returns (bytes memory) {
        return abi.encodeCall(
            account.configureModule,
            (address(sessions), abi.encodeCall(sessions.enableSession, (signer, cfg, recipients, calls)))
        );
    }

    function revokeCall(address signer) internal view returns (bytes memory) {
        return
            abi.encodeCall(
                account.configureModule, (address(sessions), abi.encodeCall(sessions.revokeSession, (signer)))
            );
    }

    // ------------------------------------------------------------------ session-key ops

    /// @dev An agent op: executeUserOp(execute(...)) signed with the session key (EIP-191 over userOpHash).
    function sessionOp(uint256 key, bytes memory executeCall) internal view returns (PackedUserOperation memory op) {
        op = buildOp(address(account), viaUserOp(executeCall));
        op = signSession(op, key);
    }

    function signSession(PackedUserOperation memory op, uint256 key)
        internal
        view
        returns (PackedUserOperation memory)
    {
        bytes32 digest = MessageHashUtils.toEthSignedMessageHash(ep.getUserOpHash(op));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        op.signature = abi.encodePacked(address(sessions), vm.addr(key), r, s, v);
        return op;
    }

    function pay(address to, uint256 amount) internal view returns (PackedUserOperation memory) {
        return sessionOp(AGENT_KEY, usdcTransferCall(to, amount));
    }

    function batchPay(address[] memory tos, uint256[] memory amounts) internal view returns (bytes memory) {
        Execution[] memory b = new Execution[](tos.length);
        for (uint256 i; i < tos.length; ++i) {
            b[i] = Execution(address(usdc), 0, abi.encodeCall(usdc.transfer, (tos[i], amounts[i])));
        }
        return abi.encodeCall(account.execute, (MODE_BATCH, abi.encode(b)));
    }

    /// @dev Expects handleOps to revert because validation failed for op 0.
    function expectRejected(PackedUserOperation memory op, string memory reason) internal {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        expectFailedOp(reason);
        vm.prank(bundler, bundler);
        ep.handleOps(ops, bundler);
    }
}
