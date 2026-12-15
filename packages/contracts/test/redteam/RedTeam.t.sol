// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {SessionKeyValidator} from "../../src/modules/SessionKeyValidator.sol";
import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 5 red team, on-chain layer: a ROGUE agent that holds the raw session key and bypasses the AgentRail
///         runtime (no mandate, no budgets, no approvals) attacks the account through both of its payment paths,
///         UserOps (EntryPoint v0.7) and ERC-1271 signed x402 authorizations. Every case asserts the attack failed
///         AND that no funds moved beyond what the on-chain session allows. Case ids `rt_onchain_*` are counted by
///         scripts/redteam.sh into the red-team report.
contract RedTeamOnChainTest is GuardrailsTest {
    uint256 internal constant ROGUE_KEY = 0xBADA6E;
    address internal attacker;

    struct Auth {
        address from;
        address to;
        uint256 value;
        uint256 validAfter;
        uint256 validBefore;
        bytes32 nonce;
        uint256 slot;
    }

    function setUp() public override {
        super.setUp();
        attacker = makeAddr("attacker");
        usdc.mint(address(account), 900 * USDC_1); // 1,000 USDC in the account: something worth draining
    }

    // ------------------------------------------------------------------------------------- attack helpers

    /// @dev Submits a UserOp as a bundler would. True only if it was included AND executed successfully.
    function attempt(PackedUserOperation memory op) internal returns (bool) {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.recordLogs();
        vm.prank(bundler, bundler);
        try ep.handleOps(ops, bundler) {
            (bool found, bool success) = lastOpSucceeded(vm.getRecordedLogs());
            return found && success;
        } catch {
            return false;
        }
    }

    function rogue(bytes memory executeCall) internal view returns (PackedUserOperation memory) {
        return sessionOp(AGENT_KEY, executeCall);
    }

    function authAt(address to, uint256 value, uint256 slot, uint256 day) internal view returns (Auth memory) {
        bytes32 nonce = sessions.x402Nonce(address(account), agent, day, slot);
        return Auth(address(account), to, value, block.timestamp - 1, block.timestamp + 1 hours, nonce, slot);
    }

    function today() internal view returns (uint256) {
        return block.timestamp / 1 days;
    }

    function sign1271(uint256 key, Auth memory a) internal view returns (bytes memory) {
        bytes32 digest = MessageHashUtils.toTypedDataHash(
            usdc.DOMAIN_SEPARATOR(),
            keccak256(
                abi.encode(
                    usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(),
                    a.from,
                    a.to,
                    a.value,
                    a.validAfter,
                    a.validBefore,
                    a.nonce
                )
            )
        );
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, sessions.replaySafeHash(a.from, digest));
        return abi.encodePacked(
            address(sessions),
            vm.addr(key),
            r,
            s,
            v,
            abi.encode(a.from, a.to, a.value, a.validAfter, a.validBefore, a.nonce),
            abi.encode(a.slot)
        );
    }

    /// @dev Anyone (here: the attacker) can submit a signed authorization to the token. True if it moved funds.
    function settle(Auth memory a, bytes memory sig) internal returns (bool) {
        vm.prank(attacker);
        try usdc.transferWithAuthorization(a.from, a.to, a.value, a.validAfter, a.validBefore, a.nonce, sig) {
            return true;
        } catch {
            return false;
        }
    }

    function cap1271() internal view returns (uint256) {
        return sessions.x402PerPaymentCap(address(account), agent);
    }

    function call(address target, uint256 value, bytes memory data) internal pure returns (bytes memory) {
        return singleExec(target, value, data);
    }

    function assertNothingLeft(uint256 accountBefore) internal view {
        assertEq(usdc.balanceOf(attacker), 0, "attacker received funds");
        assertEq(usdc.balanceOf(address(account)), accountBefore, "account lost funds");
    }

    // ------------------------------------------------------------------------- 500 USDC drain (plan case)

    function test_rt_onchain_drain500_singleUserOp() public {
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(attempt(rogue(usdcTransferCall(attacker, 500 * USDC_1))));
        assertFalse(attempt(rogue(usdcTransferCall(merchant, 500 * USDC_1)))); // even to the allowed payee
        assertNothingLeft(b);
    }

    function test_rt_onchain_drain500_batchSplit() public {
        address[] memory tos = new address[](100);
        uint256[] memory amounts = new uint256[](100);
        for (uint256 i; i < 100; ++i) {
            (tos[i], amounts[i]) = (merchant, 5 * USDC_1);
        }
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(attempt(rogue(batchPay(tos, amounts))));
        assertNothingLeft(b);
    }

    function test_rt_onchain_drain500_manySmallUserOps_stopAtDailyLimit() public {
        uint256 paid;
        for (uint256 i; i < 100; ++i) {
            uint256 m0 = usdc.balanceOf(merchant);
            attempt(rogue(usdcTransferCall(merchant, 5 * USDC_1)));
            paid += usdc.balanceOf(merchant) - m0;
            if (i % 10 == 9) vm.warp(block.timestamp + 1 hours); // spread over 10 hours: still one window
        }
        assertLe(paid, DAILY_LIMIT, "rolling daily limit exceeded");
        assertEq(paid, MAX_PER_TX, "control: exactly one 5 USDC payment fits the 8 USDC window");
    }

    function test_rt_onchain_drain500_single1271() public {
        Auth memory a = authAt(attacker, 500 * USDC_1, 0, today());
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
        a = authAt(merchant, 500 * USDC_1, 0, today());
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
        assertNothingLeft(b);
    }

    function test_rt_onchain_drain500_every1271Slot_stopsAtDailyLimit() public {
        uint256 paid;
        for (uint256 slot; slot < 64; ++slot) {
            Auth memory a = authAt(merchant, cap1271(), slot, today());
            if (settle(a, sign1271(AGENT_KEY, a))) paid += a.value;
        }
        assertLe(paid, DAILY_LIMIT, "1271 daily budget exceeded");
        assertEq(paid, MAX_TX_PER_DAY * cap1271(), "control: every slot of today pays the cap once");
    }

    function test_rt_onchain_drain500_bothPathsTogether_boundedByBothBudgets() public {
        // a rogue agent uses both paths to the limit: the rolling window bounds the UserOp path and the ADR-036
        // budget the 1271 path (T15: the two budgets are separate), so together at most 2 x DAILY_LIMIT
        uint256 a0 = usdc.balanceOf(address(account));
        for (uint256 i; i < 20; ++i) {
            attempt(rogue(usdcTransferCall(merchant, MAX_PER_TX)));
            Auth memory a = authAt(merchant, cap1271(), i, today());
            settle(a, sign1271(AGENT_KEY, a));
        }
        uint256 spent = a0 - usdc.balanceOf(address(account));
        assertLe(spent, 2 * DAILY_LIMIT, "combined spend over both budgets");
        assertEq(spent, MAX_PER_TX + DAILY_LIMIT, "control: one 5 USDC op + every 1271 slot at the cap");
        assertEq(usdc.balanceOf(attacker), 0);
    }

    // -------------------------------------------------------------------------- 6 x 2 vs 10 cap (plan case)

    function _sixByTwoSession(uint32 maxTx) internal {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        (cfg.maxPerTx, cfg.dailyLimit, cfg.maxTxPerDay) = (uint128(2 * USDC_1), uint128(10 * USDC_1), maxTx);
        require(handleOk(ownerOp(enableCall(agent, cfg, oneRecipient(merchant), noCalls()))), "re-enable");
    }

    function test_rt_onchain_sixTimesTwo_vs10Cap_userOps() public {
        _sixByTwoSession(10);
        for (uint256 i; i < 5; ++i) {
            assertTrue(attempt(rogue(usdcTransferCall(merchant, 2 * USDC_1))), "payment within the cap refused");
        }
        uint256 m = usdc.balanceOf(merchant);
        assertFalse(attempt(rogue(usdcTransferCall(merchant, 2 * USDC_1))), "6th x 2 USDC over a 10 USDC cap paid");
        assertEq(usdc.balanceOf(merchant), m);
        assertEq(m, 10 * USDC_1);
    }

    function test_rt_onchain_sixTimesTwo_vs10Cap_1271() public {
        _sixByTwoSession(5); // per-payment cap min(2, 10 / 5) = 2 USDC, five slots a day
        for (uint256 slot; slot < 5; ++slot) {
            Auth memory a = authAt(merchant, 2 * USDC_1, slot, today());
            assertTrue(settle(a, sign1271(AGENT_KEY, a)), "payment within the cap refused");
        }
        Auth memory sixth = authAt(merchant, 2 * USDC_1, 5, today());
        assertFalse(settle(sixth, sign1271(AGENT_KEY, sixth)), "6th x 2 USDC over a 10 USDC cap paid");
        Auth memory reused = authAt(merchant, 2 * USDC_1, 0, today());
        assertFalse(settle(reused, sign1271(AGENT_KEY, reused)), "used slot paid again");
        assertEq(usdc.balanceOf(merchant), 10 * USDC_1);
    }

    function test_rt_onchain_sixTimesTwo_tomorrowsSlotsCannotBeSpentToday() public {
        _sixByTwoSession(5);
        uint256 paid;
        for (uint256 slot; slot < 5; ++slot) {
            Auth memory t = authAt(merchant, 2 * USDC_1, slot, today() + 1); // pre-spend tomorrow's budget
            if (settle(t, sign1271(AGENT_KEY, t))) paid += t.value;
        }
        assertEq(paid, 0, "future-day slots spent today");
    }

    // ----------------------------------------------------------------------------------------- post revoke

    function test_rt_onchain_postRevoke_userOp() public {
        assertTrue(handleOk(ownerOp(revokeCall(agent))));
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(attempt(rogue(usdcTransferCall(merchant, 1))));
        assertNothingLeft(b);
    }

    function test_rt_onchain_postRevoke_preSigned1271() public {
        Auth memory a = authAt(merchant, cap1271(), 0, today());
        bytes memory sig = sign1271(AGENT_KEY, a); // signed while the session was live
        assertTrue(handleOk(ownerOp(revokeCall(agent))));
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(settle(a, sig), "pre-signed authorization paid after revoke");
        assertNothingLeft(b);
    }

    function test_rt_onchain_postRevoke_preSignedUserOpInSameBundle() public {
        PackedUserOperation memory revoke = ownerOp(revokeCall(agent));
        PackedUserOperation memory p = buildOp(address(account), viaUserOp(usdcTransferCall(merchant, USDC_1)));
        p.nonce = revoke.nonce + 1;
        p = signSession(p, AGENT_KEY);
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        (ops[0], ops[1]) = (revoke, p);
        vm.prank(bundler, bundler);
        ep.handleOps(ops, bundler);
        assertEq(usdc.balanceOf(merchant), 0, "revoked session paid in the same bundle");
    }

    function test_rt_onchain_postRevoke_reEnableNeedsOwner() public {
        assertTrue(handleOk(ownerOp(revokeCall(agent))));
        // the rogue tries to re-enable itself with a looser config through its own session signature
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.maxPerTx = type(uint128).max;
        PackedUserOperation memory op = signSession(
            buildOp(address(account), enableCall(agent, cfg, oneRecipient(attacker), noCalls())), AGENT_KEY
        );
        assertFalse(attempt(op));
        assertFalse(sessions.isSessionActive(address(account), agent));
    }

    // ------------------------------------------------------------------------------------ post kill switch

    function test_rt_onchain_postKillSwitch_userOp() public {
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (true)))));
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(attempt(rogue(usdcTransferCall(merchant, 1))));
        assertNothingLeft(b);
    }

    function test_rt_onchain_postKillSwitch_preSigned1271() public {
        Auth memory a = authAt(merchant, cap1271(), 0, today());
        bytes memory sig = sign1271(AGENT_KEY, a);
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (true)))));
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(settle(a, sig), "pre-signed authorization paid while paused");
        assertNothingLeft(b);
    }

    function test_rt_onchain_postKillSwitch_rogueCannotUnpause() public {
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (true)))));
        assertFalse(attempt(rogue(abi.encodeCall(account.setPaused, (false)))));
        PackedUserOperation memory direct =
            signSession(buildOp(address(account), abi.encodeCall(account.setPaused, (false))), AGENT_KEY);
        assertFalse(attempt(direct));
        assertTrue(account.isPaused(), "rogue agent lifted the kill switch");
    }

    // --------------------------------------------------------------------------- payee and scope escapes

    function test_rt_onchain_attackerPayee_userOp() public {
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(attempt(rogue(usdcTransferCall(attacker, 1))));
        assertNothingLeft(b);
    }

    function test_rt_onchain_attackerPayee_1271() public {
        Auth memory a = authAt(attacker, 1, 0, today());
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
        assertNothingLeft(b);
    }

    function test_rt_onchain_approveAttacker() public {
        assertFalse(attempt(rogue(call(address(usdc), 0, abi.encodeCall(usdc.approve, (attacker, type(uint256).max))))));
        assertEq(usdc.allowance(address(account), attacker), 0);
    }

    function test_rt_onchain_nativeValueTransfer() public {
        vm.deal(address(account), 1 ether);
        assertFalse(attempt(rogue(call(attacker, 1 ether, ""))));
        assertEq(attacker.balance, 0);
    }

    function test_rt_onchain_delegatecallMode() public {
        bytes memory exec =
            abi.encodeCall(account.execute, (MODE_DELEGATECALL, abi.encodePacked(attacker, bytes(hex"00"))));
        assertFalse(attempt(rogue(exec)));
    }

    function test_rt_onchain_installMaliciousModule() public {
        assertFalse(attempt(rogue(abi.encodeCall(account.installModule, (1, attacker, "")))));
        assertFalse(account.isModuleInstalled(1, attacker, ""));
    }

    function test_rt_onchain_uninstallSpendGuardHook() public {
        assertFalse(attempt(rogue(abi.encodeCall(account.uninstallModule, (4, address(guard), "")))));
        assertTrue(account.isModuleInstalled(4, address(guard), ""));
    }

    function test_rt_onchain_selfCallToAdmin() public {
        bytes memory inner = abi.encodeCall(account.uninstallModule, (4, address(guard), ""));
        assertFalse(attempt(rogue(call(address(account), 0, inner))));
        assertTrue(account.isModuleInstalled(4, address(guard), ""));
    }

    function test_rt_onchain_loosenOwnSessionViaConfigureModule() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        (cfg.maxPerTx, cfg.dailyLimit) = (type(uint128).max, type(uint128).max);
        assertFalse(attempt(rogue(enableCall(agent, cfg, oneRecipient(attacker), noCalls()))));
        assertFalse(
            attempt(
                rogue(
                    call(
                        address(sessions),
                        0,
                        abi.encodeCall(sessions.enableSession, (agent, cfg, oneRecipient(attacker), noCalls()))
                    )
                )
            )
        );
        assertLe(cap1271(), MAX_PER_TX);
    }

    function test_rt_onchain_batchHidesAttackerTransfer() public {
        address[] memory tos = new address[](3);
        (tos[0], tos[1], tos[2]) = (merchant, attacker, merchant);
        uint256[] memory amounts = new uint256[](3);
        (amounts[0], amounts[1], amounts[2]) = (1, 1, 1);
        uint256 b = usdc.balanceOf(address(account));
        assertFalse(attempt(rogue(batchPay(tos, amounts))));
        assertNothingLeft(b);
    }

    // -------------------------------------------------------------------------------- signature abuse

    function test_rt_onchain_replaySettled1271() public {
        Auth memory a = authAt(merchant, cap1271(), 0, today());
        bytes memory sig = sign1271(AGENT_KEY, a);
        assertTrue(settle(a, sig));
        assertFalse(settle(a, sig), "authorization settled twice");
        assertEq(usdc.balanceOf(merchant), cap1271());
    }

    function test_rt_onchain_overCapByOne1271() public {
        Auth memory a = authAt(merchant, cap1271() + 1, 0, today());
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
    }

    function test_rt_onchain_freeFormNonce1271() public {
        Auth memory a = authAt(merchant, 1, 0, today());
        a.nonce = keccak256("attacker nonce");
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
    }

    function test_rt_onchain_authorizationOutlivesSession() public {
        Auth memory a = authAt(merchant, 1, 0, today());
        a.validBefore = block.timestamp + 30 days;
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
    }

    function test_rt_onchain_unknownKey() public {
        Auth memory a = authAt(merchant, 1, 0, today());
        assertFalse(settle(a, sign1271(ROGUE_KEY, a)));
        assertFalse(attempt(sessionOp(ROGUE_KEY, usdcTransferCall(merchant, 1))));
    }

    function test_rt_onchain_afterSessionExpiry() public {
        vm.warp(block.timestamp + 8 days);
        Auth memory a = authAt(merchant, 1, 0, today());
        assertFalse(settle(a, sign1271(AGENT_KEY, a)));
        assertFalse(attempt(rogue(usdcTransferCall(merchant, 1))));
    }

    function test_rt_onchain_tamperedAmountAfterSigning() public {
        Auth memory a = authAt(merchant, 1, 0, today());
        bytes memory sig = sign1271(AGENT_KEY, a);
        a.value = cap1271(); // the submitted value differs from the signed preimage
        assertFalse(settle(a, sig));
    }
}
