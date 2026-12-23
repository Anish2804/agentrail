// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {SessionKeyValidator} from "../../src/modules/SessionKeyValidator.sol";
import {MockTarget} from "../mocks/MockModules.sol";
import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {PackedUserOperation as OzOp} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Session keys end to end through the real EntryPoint v0.7. Validation-phase rejections surface as
///         FailedOp(AA24 signature error) / AA22 (time range); execution-phase rejections (rolling daily limit,
///         daily op count, revoked between validation and execution) are included ops with success == false.
contract SessionKeyValidatorTest is GuardrailsTest {
    // ================================================================ milestone: authorized payment

    function test_authorizedPayment_succeeds_andIsAccounted() public {
        assertTrue(handleOk(pay(merchant, 2_500_000)));
        assertEq(usdc.balanceOf(merchant), 2_500_000);
        (uint256 sum, uint256 count) = sessions.spentInWindow(address(account), agent);
        assertEq(sum, 2_500_000);
        assertEq(count, 1);
        (uint256 hookSum,) = guard.spentInWindow(address(account), address(usdc));
        assertEq(hookSum, 2_500_000);
    }

    function test_batchPayment_toAllowedRecipient_succeeds() public {
        address[] memory tos = new address[](2);
        (tos[0], tos[1]) = (merchant, merchant);
        uint256[] memory amounts = new uint256[](2);
        (amounts[0], amounts[1]) = (1_000_000, 2_000_000);
        assertTrue(handleOk(sessionOp(AGENT_KEY, batchPay(tos, amounts))));
        assertEq(usdc.balanceOf(merchant), 3_000_000);
    }

    // ================================================================ milestone: unauthorized payments rejected

    function test_wrongRecipient_rejectedAtValidation() public {
        expectRejected(pay(stranger, 1_000_000), "AA24 signature error");
    }

    function test_overPerTxCap_rejectedAtValidation() public {
        expectRejected(pay(merchant, MAX_PER_TX + 1), "AA24 signature error");
    }

    function test_batchSumOverPerTxCap_rejected() public {
        address[] memory tos = new address[](2);
        (tos[0], tos[1]) = (merchant, merchant);
        uint256[] memory amounts = new uint256[](2);
        (amounts[0], amounts[1]) = (3_000_000, 2_000_001);
        expectRejected(sessionOp(AGENT_KEY, batchPay(tos, amounts)), "AA24 signature error");
    }

    function test_batchWithOneBadRecipient_rejected() public {
        address[] memory tos = new address[](2);
        (tos[0], tos[1]) = (merchant, stranger);
        uint256[] memory amounts = new uint256[](2);
        (amounts[0], amounts[1]) = (1, 1);
        expectRejected(sessionOp(AGENT_KEY, batchPay(tos, amounts)), "AA24 signature error");
    }

    function test_overDailyLimit_opFailsOnChain_noFundsMove() public {
        assertTrue(handleOk(pay(merchant, 5_000_000)));
        assertTrue(handleOk(pay(merchant, 3_000_000))); // 8 USDC = limit
        uint256 before = usdc.balanceOf(merchant);
        assertFalse(handleOk(pay(merchant, 1)), "payment over the rolling daily limit succeeded");
        assertEq(usdc.balanceOf(merchant), before);
        (uint256 sum, uint256 count) = sessions.spentInWindow(address(account), agent);
        assertEq(sum, 8_000_000);
        assertEq(count, 2);
    }

    function test_dailyLimit_isRolling_exactly24h() public {
        assertTrue(handleOk(pay(merchant, 5_000_000))); // T0
        vm.warp(T0 + 12 hours);
        assertTrue(handleOk(pay(merchant, 3_000_000))); // window = 8
        vm.warp(T0 + 24 hours - 1);
        assertFalse(handleOk(pay(merchant, 1)), "T0 spend must still count 1s before it expires");
        vm.warp(T0 + 24 hours);
        assertTrue(handleOk(pay(merchant, 5_000_000)), "T0 spend must expire after exactly 24h");
        vm.warp(T0 + 36 hours - 1);
        assertFalse(handleOk(pay(merchant, 1)));
        vm.warp(T0 + 36 hours);
        assertTrue(handleOk(pay(merchant, 3_000_000)));
    }

    function test_maxTxPerDay_enforced() public {
        for (uint256 i; i < MAX_TX_PER_DAY; ++i) {
            assertTrue(handleOk(pay(merchant, 1)));
        }
        assertFalse(handleOk(pay(merchant, 1)), "op over maxTxPerDay succeeded");
        vm.warp(T0 + 1 days);
        assertTrue(handleOk(pay(merchant, 1)));
    }

    function test_afterRevoke_rejected() public {
        assertTrue(handleOk(ownerOp(revokeCall(agent))));
        assertFalse(sessions.isSessionActive(address(account), agent));
        expectRejected(pay(merchant, 1), "AA24 signature error");
    }

    function test_revokeInSameBundle_beforeExecution_blocksAlreadyValidatedOp() public {
        PackedUserOperation memory revoke = ownerOp(revokeCall(agent));
        PackedUserOperation memory p = buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1_000_000)));
        p.nonce = revoke.nonce + 1;
        p = signSession(p, AGENT_KEY);
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        (ops[0], ops[1]) = (revoke, p);
        vm.prank(bundler, bundler);
        ep.handleOps(ops, bundler); // both validate (session still active), revoke executes first
        assertEq(usdc.balanceOf(merchant), 0, "revoked session paid");
    }

    function test_afterPause_rejected() public {
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (true)))));
        expectRejected(pay(merchant, 1), "AA24 signature error");
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (false)))));
        assertTrue(handleOk(pay(merchant, 1)));
    }

    function test_beforeValidAfter_andAfterValidUntil_rejectedByEntryPoint() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.validAfter = uint48(T0 + 1 hours);
        assertTrue(handleOk(ownerOp(enableCall(agent, cfg, oneRecipient(merchant), noCalls()))));
        expectRejected(pay(merchant, 1), "AA22 expired or not due");
        vm.warp(T0 + 1 hours);
        assertTrue(handleOk(pay(merchant, 1)));
        vm.warp(T0 + 7 days + 1);
        expectRejected(pay(merchant, 1), "AA22 expired or not due");
    }

    // ================================================================ call-shape restrictions

    function test_plainExecute_withSessionKey_rejected() public {
        PackedUserOperation memory op = buildOp(address(account), usdcTransferCall(merchant, 1));
        op = signSession(op, AGENT_KEY);
        expectRejected(op, "AA24 signature error");
    }

    function test_tokenFunctionsOtherThanTransfer_rejected() public {
        bytes[] memory calls = new bytes[](3);
        calls[0] = abi.encodeCall(usdc.approve, (merchant, 1));
        calls[1] = abi.encodeCall(usdc.transferFrom, (address(account), merchant, 1));
        calls[2] =
            abi.encodeWithSignature("transferWithAuthorization(address,address,uint256,uint256,uint256,bytes32,bytes)");
        for (uint256 i; i < calls.length; ++i) {
            expectRejected(sessionOp(AGENT_KEY, singleExec(address(usdc), 0, calls[i])), "AA24 signature error");
        }
    }

    function test_nonCanonicalTransfer_rejected() public {
        // dirty upper bits in the recipient word, and trailing bytes
        bytes memory dirty =
            abi.encodePacked(usdc.transfer.selector, bytes32(uint256(uint160(merchant)) | (1 << 200)), uint256(1));
        expectRejected(sessionOp(AGENT_KEY, singleExec(address(usdc), 0, dirty)), "AA24 signature error");
        bytes memory trailing = abi.encodePacked(abi.encodeCall(usdc.transfer, (merchant, 1)), hex"00");
        expectRejected(sessionOp(AGENT_KEY, singleExec(address(usdc), 0, trailing)), "AA24 signature error");
    }

    function test_nativeValue_andTryMode_andEmptyBatch_rejected() public {
        expectRejected(sessionOp(AGENT_KEY, singleExec(merchant, 1, hex"12345678")), "AA24 signature error");
        bytes memory tryCall = abi.encodeCall(
            account.execute,
            (MODE_TRY_SINGLE, abi.encodePacked(address(usdc), uint256(0), abi.encodeCall(usdc.transfer, (merchant, 1))))
        );
        expectRejected(sessionOp(AGENT_KEY, tryCall), "AA24 signature error");
        bytes memory empty = abi.encodeCall(account.execute, (MODE_BATCH, abi.encode(new Execution[](0))));
        expectRejected(sessionOp(AGENT_KEY, empty), "AA24 signature error");
    }

    function test_callPermissions_targetAndSelectorPair() public {
        MockTarget t = new MockTarget();
        SessionKeyValidator.CallPermission[] memory calls = new SessionKeyValidator.CallPermission[](1);
        calls[0] = SessionKeyValidator.CallPermission(address(t), t.setValue.selector);
        assertTrue(handleOk(ownerOp(enableCall(agent, defaultConfig(), oneRecipient(merchant), calls))));
        assertTrue(handleOk(sessionOp(AGENT_KEY, singleExec(address(t), 0, abi.encodeCall(t.setValue, (5))))));
        assertEq(t.value(), 5);
        expectRejected(
            sessionOp(AGENT_KEY, singleExec(address(t), 0, abi.encodeCall(t.boom, ()))), "AA24 signature error"
        );
        assertTrue(sessions.isCallAllowed(address(account), agent, address(t), t.setValue.selector));
        // zero-amount operations still count against maxTxPerDay
        (, uint256 count) = sessions.spentInWindow(address(account), agent);
        assertEq(count, 1);
    }

    function test_wrongSigner_orBadSignature_rejected() public {
        PackedUserOperation memory op = pay(merchant, 1);
        // signed by another key but claims to be the agent
        bytes32 digest = MessageHashUtils.toEthSignedMessageHash(ep.getUserOpHash(op));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(0xBAD, digest);
        op.signature = abi.encodePacked(address(sessions), agent, r, s, v);
        expectRejected(op, "AA24 signature error");
        // a key with no session
        expectRejected(sessionOp(0xBAD, usdcTransferCall(merchant, 1)), "AA24 signature error");
        // wrong length
        op.signature = abi.encodePacked(address(sessions), agent, r, s);
        expectRejected(op, "AA24 signature error");
    }

    function test_validateUserOp_senderMismatch_fails() public {
        OzOp memory op;
        op.sender = address(0xdead);
        op.callData = viaUserOp(usdcTransferCall(merchant, 1));
        op.signature = new bytes(85);
        vm.prank(address(account));
        assertEq(sessions.validateUserOp(op, bytes32(0)), 1);
    }

    function test_validationData_carriesTimeBounds() public {
        PackedUserOperation memory p = pay(merchant, 1);
        OzOp memory op;
        op.sender = address(account);
        op.callData = p.callData;
        op.signature = _strip(p.signature);
        bytes32 h = ep.getUserOpHash(p);
        vm.prank(address(account));
        uint256 vd = sessions.validateUserOp(op, h);
        assertEq(vd, (uint256(T0 + 7 days) << 160) | (uint256(T0) << 208));
    }

    // ================================================================ lifecycle

    function test_enableSession_invalidConfigs_revert() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        vm.startPrank(address(account));
        vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
        sessions.enableSession(address(0), cfg, oneRecipient(merchant), noCalls());

        cfg.validUntil = cfg.validAfter;
        vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());

        cfg = defaultConfig();
        cfg.dailyLimit = cfg.maxPerTx - 1;
        vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());

        cfg = defaultConfig();
        cfg.maxTxPerDay = 0;
        vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());

        cfg.maxTxPerDay = 257;
        vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());

        cfg = defaultConfig();
        cfg.token = address(0);
        vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());

        cfg = defaultConfig();
        vm.expectRevert(abi.encodeWithSelector(SessionKeyValidator.InvalidPermission.selector, address(0)));
        sessions.enableSession(agent, cfg, oneRecipient(address(0)), noCalls());
        vm.expectRevert(abi.encodeWithSelector(SessionKeyValidator.InvalidPermission.selector, address(account)));
        sessions.enableSession(agent, cfg, oneRecipient(address(account)), noCalls());

        SessionKeyValidator.CallPermission[] memory calls = new SessionKeyValidator.CallPermission[](1);
        address[4] memory badTargets = [address(0), address(account), address(usdc), address(sessions)];
        for (uint256 i; i < badTargets.length; ++i) {
            calls[0] = SessionKeyValidator.CallPermission(badTargets[i], bytes4(0x12345678));
            vm.expectRevert(abi.encodeWithSelector(SessionKeyValidator.InvalidPermission.selector, badTargets[i]));
            sessions.enableSession(agent, cfg, new address[](0), calls);
        }

        address[] memory many = new address[](65);
        vm.expectRevert(SessionKeyValidator.TooManyEntries.selector);
        sessions.enableSession(agent, cfg, many, noCalls());
        vm.stopPrank();
    }

    function test_callOnlySession_withoutToken_isAllowed() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        (cfg.token, cfg.maxPerTx, cfg.dailyLimit, cfg.allow1271) = (address(0), 0, 0, false);
        MockTarget t = new MockTarget();
        SessionKeyValidator.CallPermission[] memory calls = new SessionKeyValidator.CallPermission[](1);
        calls[0] = SessionKeyValidator.CallPermission(address(t), t.setValue.selector);
        vm.prank(address(account));
        sessions.enableSession(agent, cfg, new address[](0), calls);
        assertTrue(handleOk(sessionOp(AGENT_KEY, singleExec(address(t), 0, abi.encodeCall(t.setValue, (1))))));
        expectRejected(pay(merchant, 1), "AA24 signature error");
    }

    function test_reEnable_startsFreshSession() public {
        assertTrue(handleOk(pay(merchant, 5_000_000)));
        bytes32 oldId = sessions.sessionId(address(account), agent);
        address other = makeAddr("other");
        assertTrue(handleOk(ownerOp(enableCall(agent, defaultConfig(), oneRecipient(other), noCalls()))));
        assertTrue(sessions.sessionId(address(account), agent) != oldId);
        assertFalse(sessions.isRecipientAllowed(address(account), agent, merchant), "old allowlist leaked");
        (uint256 sum,) = sessions.spentInWindow(address(account), agent);
        assertEq(sum, 0);
        expectRejected(pay(merchant, 1), "AA24 signature error");
        assertTrue(handleOk(pay(other, 1)));
    }

    function test_uninstall_invalidatesAllSessions_reinstallDoesNotRevive() public {
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.uninstallModule, (1, address(sessions), "")))));
        assertFalse(sessions.isSessionActive(address(account), agent));
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.installModule, (1, address(sessions), "")))));
        assertFalse(sessions.isSessionActive(address(account), agent));
        expectRejected(pay(merchant, 1), "AA24 signature error");
    }

    function test_onInstall_withInitialSession() public {
        // fresh account via the factory, session granted at install time
        bytes memory init = initDataFor(0xC0FFEE, true);
        address acct = address(factory.createAccount(init, 7));
        bytes memory data = abi.encode(agent, defaultConfig(), oneRecipient(merchant), noCalls());
        vm.prank(address(ep));
        (bool ok,) = acct.call(abi.encodeCall(account.installModule, (1, address(sessions), data)));
        assertTrue(ok);
        assertTrue(sessions.isSessionActive(acct, agent));
        assertTrue(sessions.isRecipientAllowed(acct, agent, merchant));
    }

    function test_revoke_inactive_reverts() public {
        vm.prank(address(account));
        vm.expectRevert(abi.encodeWithSelector(SessionKeyValidator.SessionNotActive.selector, stranger));
        sessions.revokeSession(stranger);
    }

    function test_onExecuteUserOp_directCalls() public {
        bytes memory exec = usdcTransferCall(merchant, 1);
        // no session for this caller
        vm.expectRevert(abi.encodeWithSelector(SessionKeyValidator.SessionNotActive.selector, agent));
        sessions.onExecuteUserOp(abi.encodePacked(agent, new bytes(65)), exec);
        vm.startPrank(address(account));
        vm.expectRevert(SessionKeyValidator.SessionPolicyViolation.selector);
        sessions.onExecuteUserOp(hex"1234", exec);
        vm.expectRevert(SessionKeyValidator.SessionPolicyViolation.selector);
        sessions.onExecuteUserOp(abi.encodePacked(agent), usdcTransferCall(stranger, 1));
        vm.warp(T0 + 8 days);
        vm.expectRevert(abi.encodeWithSelector(SessionKeyValidator.SessionNotActive.selector, agent));
        sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        vm.stopPrank();
    }

    function test_sessionOf_view_andMalformedExecuteCall_inGuard() public {
        SessionKeyValidator.Session memory st = sessions.sessionOf(address(account), agent);
        assertTrue(st.enabled);
        assertEq(st.token, address(usdc));
        assertEq(st.maxPerTx, MAX_PER_TX);
        assertEq(st.validUntil, T0 + 7 days);
        vm.prank(address(account));
        vm.expectRevert(SessionKeyValidator.SessionPolicyViolation.selector);
        sessions.onExecuteUserOp(abi.encodePacked(agent), hex"deadbeef");
    }

    function test_moduleType() public view {
        assertTrue(sessions.isModuleType(1));
        assertFalse(sessions.isModuleType(4));
    }

    // ================================================================ ERC-1271: x402 / ERC-3009 bytes variant

    struct Auth {
        address from;
        address to;
        uint256 value;
        uint256 validAfter;
        uint256 validBefore;
        bytes32 nonce;
        uint256 slot;
    }

    /// @dev Per-payment cap of the default session: min(5 USDC, 8 USDC / 10) = 0.8 USDC.
    uint256 internal constant CAP_1271 = DAILY_LIMIT / MAX_TX_PER_DAY;

    function _auth(address to, uint256 value) internal view returns (Auth memory) {
        return _authAt(to, value, 0);
    }

    function _authAt(address to, uint256 value, uint256 slot) internal view returns (Auth memory) {
        bytes32 nonce = sessions.x402Nonce(address(account), agent, block.timestamp / 1 days, slot);
        return Auth(address(account), to, value, block.timestamp - 1, block.timestamp + 1 hours, nonce, slot);
    }

    function _digest(Auth memory a) internal view returns (bytes32) {
        bytes32 structHash = keccak256(
            abi.encode(
                usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(), a.from, a.to, a.value, a.validAfter, a.validBefore, a.nonce
            )
        );
        return MessageHashUtils.toTypedDataHash(usdc.DOMAIN_SEPARATOR(), structHash);
    }

    function _sign1271(uint256 key, address acct, Auth memory a) internal view returns (bytes memory) {
        return _sign1271Hash(key, acct, a, _digest(a));
    }

    /// @dev Signs `h` but describes the payment `a`.
    function _sign1271Hash(uint256 key, address acct, Auth memory a, bytes32 h) internal view returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, sessions.replaySafeHash(acct, h));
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

    function _settle(Auth memory a, bytes memory sig) internal {
        usdc.transferWithAuthorization(a.from, a.to, a.value, a.validAfter, a.validBefore, a.nonce, sig);
    }

    function test_1271_x402Payment_settles() public {
        Auth memory a = _auth(merchant, CAP_1271);
        _settle(a, _sign1271(AGENT_KEY, address(account), a));
        assertEq(usdc.balanceOf(merchant), CAP_1271);
        assertEq(sessions.x402PerPaymentCap(address(account), agent), CAP_1271);
    }

    function test_1271_rejections() public {
        Auth memory a = _auth(stranger, 1_000_000); // recipient not allowed
        bytes memory sig = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert();
        _settle(a, sig);

        a = _auth(merchant, CAP_1271 + 1); // over the per-payment cap (below maxPerTx)
        sig = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert();
        _settle(a, sig);

        a = _auth(merchant, 1);
        a.validBefore = T0 + 8 days; // outlives the session
        sig = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert();
        _settle(a, sig);

        a = _auth(merchant, 1);
        sig = _sign1271(0xBAD, address(account), a); // no session for this key
        vm.expectRevert();
        _settle(a, sig);
    }

    // ---------------------------------------------------------------- daily budget (ADR-036)

    function test_1271_budget_exhaustsAfterMaxTxPerDay_resetsNextDay() public {
        for (uint256 i; i < MAX_TX_PER_DAY; ++i) {
            Auth memory a = _authAt(merchant, CAP_1271, i);
            _settle(a, _sign1271(AGENT_KEY, address(account), a));
        }
        assertEq(usdc.balanceOf(merchant), DAILY_LIMIT, "exactly the daily limit");
        // every slot of today is used on the token: replays fail, the next slot is out of range
        for (uint256 i; i < MAX_TX_PER_DAY; ++i) {
            Auth memory a = _authAt(merchant, 1, i);
            bytes memory sig = _sign1271(AGENT_KEY, address(account), a);
            vm.expectRevert(MockUSDC.AuthorizationAlreadyUsed.selector);
            _settle(a, sig);
        }
        Auth memory over = _authAt(merchant, 1, MAX_TX_PER_DAY);
        bytes memory overSig = _sign1271(AGENT_KEY, address(account), over);
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        _settle(over, overSig);

        vm.warp(block.timestamp + 1 days);
        Auth memory next = _authAt(merchant, CAP_1271, 0);
        _settle(next, _sign1271(AGENT_KEY, address(account), next));
        assertEq(usdc.balanceOf(merchant), DAILY_LIMIT + CAP_1271);
    }

    function test_1271_budget_nonceMustBeTodaysSlotNonce() public {
        Auth memory a = _auth(merchant, 1);
        a.nonce = keccak256("free-form nonce"); // pre-ADR-036 style: refused
        bytes memory sig = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        _settle(a, sig);

        // a nonce for yesterday or tomorrow, valid in every other respect
        uint256 today = block.timestamp / 1 days;
        for (uint256 d; d < 2; ++d) {
            a = _auth(merchant, 1);
            a.nonce = sessions.x402Nonce(address(account), agent, d == 0 ? today - 1 : today + 1, 0);
            sig = _sign1271(AGENT_KEY, address(account), a);
            vm.expectRevert(MockUSDC.InvalidSignature.selector);
            _settle(a, sig);
        }

        // slot field and nonce must agree
        a = _authAt(merchant, 1, 3);
        a.slot = 4;
        sig = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        _settle(a, sig);
    }

    function test_1271_budget_newSessionGetsNewNonces_capIsMaxPerTxWhenSmaller() public {
        Auth memory old = _auth(merchant, 1);
        bytes memory oldSig = _sign1271(AGENT_KEY, address(account), old);
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.maxPerTx = 100_000; // 0.1 USDC < 8 USDC / 10
        assertTrue(handleOk(ownerOp(enableCall(agent, cfg, oneRecipient(merchant), noCalls()))));
        assertEq(sessions.x402PerPaymentCap(address(account), agent), 100_000);
        assertTrue(sessions.x402Nonce(address(account), agent, block.timestamp / 1 days, 0) != old.nonce);
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        _settle(old, oldSig); // signed for the previous session's nonce space

        Auth memory a = _auth(merchant, 100_001);
        bytes memory sig = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        _settle(a, sig);
        a = _auth(merchant, 100_000);
        _settle(a, _sign1271(AGENT_KEY, address(account), a));
    }

    function test_1271_directChecks() public {
        Auth memory a = _auth(merchant, 1);
        bytes memory sig = _sign1271(AGENT_KEY, address(account), a);
        bytes32 h = _digest(a);
        assertEq(account.isValidSignature(h, sig), bytes4(0xffffffff), "caller is not the session token");
        bytes memory stripped = _strip(sig);
        // wrong sender (not the token)
        assertEq(_v(address(0x1234), h, stripped), bytes4(0xffffffff));
        // correct sender, but hash differs from the preimage digest
        assertEq(_v(address(usdc), keccak256("other"), stripped), bytes4(0xffffffff));
        // correct
        assertEq(_v(address(usdc), h, stripped), bytes4(0x1626ba7e));
        // wrong length
        assertEq(_v(address(usdc), h, hex"00"), bytes4(0xffffffff));
    }

    function test_1271_fromMustBeAccount_andSessionWindowLive() public {
        Auth memory a = _auth(merchant, 1);
        a.from = stranger;
        bytes memory sig = _strip(_sign1271(AGENT_KEY, address(account), a));
        assertEq(_v(address(usdc), _digest(a), sig), bytes4(0xffffffff));
        vm.warp(T0 + 8 days); // session expired: live check at settlement
        a = _auth(merchant, 1);
        sig = _strip(_sign1271(AGENT_KEY, address(account), a));
        assertEq(_v(address(usdc), _digest(a), sig), bytes4(0xffffffff));
    }

    function test_1271_disabled_revoked_paused() public {
        Auth memory a = _auth(merchant, 1);
        bytes memory sig = _sign1271(AGENT_KEY, address(account), a);

        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.allow1271 = false;
        assertTrue(handleOk(ownerOp(enableCall(agent, cfg, oneRecipient(merchant), noCalls()))));
        vm.expectRevert();
        _settle(a, sig);

        assertTrue(handleOk(ownerOp(enableCall(agent, defaultConfig(), oneRecipient(merchant), noCalls()))));
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (true)))));
        vm.expectRevert();
        _settle(a, sig);

        assertTrue(handleOk(ownerOp(abi.encodeCall(account.setPaused, (false)))));
        assertTrue(handleOk(ownerOp(revokeCall(agent))));
        vm.expectRevert();
        _settle(a, sig);
    }

    function test_1271_signatureForOneAccount_invalidForAnother() public {
        // second account, same agent key, same session config
        address acct2 = address(factory.createAccount(initDataFor(0xC0FFEE, true), 9));
        vm.startPrank(address(ep));
        (bool ok,) = acct2.call(
            abi.encodeCall(
                account.installModule,
                (1, address(sessions), abi.encode(agent, defaultConfig(), oneRecipient(merchant), noCalls()))
            )
        );
        vm.stopPrank();
        assertTrue(ok);
        usdc.mint(acct2, 10 * USDC_1);
        Auth memory a = _auth(merchant, 1);
        a.from = acct2;
        a.nonce = sessions.x402Nonce(acct2, agent, block.timestamp / 1 days, 0); // nonces are per account too
        bytes memory sigForAccount1 = _sign1271(AGENT_KEY, address(account), a);
        vm.expectRevert();
        _settle(a, sigForAccount1);
        _settle(a, _sign1271(AGENT_KEY, acct2, a));
        assertEq(usdc.balanceOf(merchant), 1);
    }

    // ================================================================ found by mutation testing (ADR-057)

    /// The preimage in the signature is what the policy checks, so the session key must not get another hash accepted
    /// by describing a harmless payment next to it.
    function test_1271_signedHashMustBeTheDescribedPayment() public {
        Auth memory shown = _auth(merchant, 1);
        Auth memory real = _auth(stranger, 100 * USDC_1);
        bytes memory sig = _strip(_sign1271Hash(AGENT_KEY, address(account), shown, _digest(real)));
        assertEq(_v(address(usdc), _digest(real), sig), bytes4(0xffffffff));
    }

    /// Everything about the op is valid except that it belongs to another account.
    function test_validateUserOp_validOpOfAnotherSender_fails() public {
        OzOp memory op;
        op.callData = viaUserOp(usdcTransferCall(merchant, 1));
        bytes32 h = keccak256("op");
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(AGENT_KEY, MessageHashUtils.toEthSignedMessageHash(h));
        op.signature = abi.encodePacked(agent, r, s, v);
        op.sender = stranger;
        vm.prank(address(account));
        assertEq(sessions.validateUserOp(op, h), 1);
        op.sender = address(account);
        vm.prank(address(account));
        assertEq(uint160(sessions.validateUserOp(op, h)), 0);
    }

    /// The live session window at settlement, to the second. The authorization itself is fine throughout.
    function test_1271_sessionWindow_exactBounds() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.validAfter = uint48(T0 + 100);
        cfg.validUntil = uint48(T0 + 200);
        vm.prank(address(account));
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());
        Auth memory a = _auth(merchant, 1);
        a.validBefore = T0 + 200;
        bytes memory sig = _strip(_sign1271(AGENT_KEY, address(account), a));
        bytes32 h = _digest(a);
        bytes4 yes = 0x1626ba7e;
        bytes4 no = 0xffffffff;
        vm.warp(T0 + 99);
        assertEq(_v(address(usdc), h, sig), no, "before the session");
        vm.warp(T0 + 100);
        assertEq(_v(address(usdc), h, sig), yes, "first second");
        vm.warp(T0 + 200);
        assertEq(_v(address(usdc), h, sig), yes, "last second");
        vm.warp(T0 + 201);
        assertEq(_v(address(usdc), h, sig), no, "after the session");
    }

    function test_onExecuteUserOp_sessionWindow_exactBounds() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.validAfter = uint48(T0 + 100);
        cfg.validUntil = uint48(T0 + 200);
        vm.startPrank(address(account));
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());
        bytes memory exec = usdcTransferCall(merchant, 1);
        bytes memory inactive = abi.encodeWithSelector(SessionKeyValidator.SessionNotActive.selector, agent);
        vm.warp(T0 + 99);
        vm.expectRevert(inactive);
        sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        vm.warp(T0 + 100);
        sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        vm.warp(T0 + 200);
        sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        vm.warp(T0 + 201);
        vm.expectRevert(inactive);
        sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        vm.stopPrank();
    }

    /// The indexer rebuilds sessions and spending from these events.
    function test_events_carryTheRecordedState() public {
        bytes32 sid = sessions.sessionId(address(account), agent);
        bytes memory exec = usdcTransferCall(merchant, 2);
        vm.startPrank(address(account));
        for (uint256 i = 1; i <= 2; ++i) {
            vm.expectEmit(address(sessions));
            emit SessionKeyValidator.SessionSpend(address(account), agent, 2, 2 * i, i);
            sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        }
        vm.warp(T0 + 1 days); // both leave the window, so the count starts again
        vm.expectEmit(address(sessions));
        emit SessionKeyValidator.SessionSpend(address(account), agent, 2, 2, 1);
        sessions.onExecuteUserOp(abi.encodePacked(agent), exec);
        vm.expectEmit(address(sessions));
        emit SessionKeyValidator.SessionRevoked(address(account), agent, sid);
        sessions.revokeSession(agent);
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        vm.expectEmit(address(sessions));
        emit SessionKeyValidator.SessionEnabled(address(account), agent, keccak256(abi.encode(agent, uint64(2))), cfg);
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());
        vm.stopPrank();
    }

    function test_x402PerPaymentCap_unknownSessionAndSinglePaymentADay() public {
        assertEq(sessions.x402PerPaymentCap(address(account), stranger), 0);
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.maxTxPerDay = 1;
        vm.prank(address(account));
        sessions.enableSession(agent, cfg, oneRecipient(merchant), noCalls());
        assertEq(sessions.x402PerPaymentCap(address(account), agent), MAX_PER_TX);
    }

    function test_enableSession_acceptsTheLimitsThemselves() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.maxTxPerDay = 256;
        cfg.dailyLimit = cfg.maxPerTx;
        cfg.validUntil = cfg.validAfter + 1;
        address[] memory recipients = new address[](64);
        SessionKeyValidator.CallPermission[] memory calls = new SessionKeyValidator.CallPermission[](64);
        for (uint160 i; i < 64; ++i) {
            recipients[i] = address(0x1000 + i);
            calls[i] = SessionKeyValidator.CallPermission(address(0x2000 + i), bytes4(0x12345678));
        }
        vm.startPrank(address(account));
        sessions.enableSession(agent, cfg, recipients, calls);
        assertTrue(sessions.isRecipientAllowed(address(account), agent, recipients[63]));
        assertTrue(sessions.isCallAllowed(address(account), agent, calls[63].target, calls[63].selector));
        vm.expectRevert(SessionKeyValidator.TooManyEntries.selector);
        sessions.enableSession(agent, cfg, recipients, new SessionKeyValidator.CallPermission[](65));
        vm.stopPrank();
    }

    /// Without a token, each payment setting alone is a mistake.
    function test_enableSession_withoutToken_refusesEveryPaymentSetting() public {
        SessionKeyValidator.SessionConfig memory cfg = defaultConfig();
        cfg.token = address(0);
        for (uint256 i; i < 3; ++i) {
            cfg.maxPerTx = i == 0 ? 1 : 0;
            cfg.allow1271 = i == 1;
            address[] memory recipients = i == 2 ? oneRecipient(merchant) : new address[](0);
            vm.prank(address(account));
            vm.expectRevert(SessionKeyValidator.InvalidSessionConfig.selector);
            sessions.enableSession(agent, cfg, recipients, noCalls());
        }
    }

    // ================================================================ helpers

    /// @dev ERC-1271 path exactly as the account calls it (msg.sender = account).
    function _v(address sender, bytes32 h, bytes memory sig) internal returns (bytes4) {
        vm.prank(address(account));
        return sessions.isValidSignatureWithSender(sender, h, sig);
    }

    function _strip(bytes memory sig) internal pure returns (bytes memory out) {
        out = new bytes(sig.length - 20);
        for (uint256 i; i < out.length; ++i) {
            out[i] = sig[i + 20];
        }
    }
}
