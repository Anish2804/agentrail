// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {SessionKeyValidator} from "../../src/modules/SessionKeyValidator.sol";
import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Test} from "forge-std/Test.sol";

/// @dev Plays a (possibly compromised) agent holding the session key, plus the owner toggling pause / revoking /
///      re-granting. Agent actions go through the real EntryPoint; owner actions call the account as the EntryPoint
///      (the same state change an owner passkey op makes). A ghost ledger records every payment that landed.
contract GuardrailsHandler is Test {
    EntryPoint internal immutable ep;
    AgentAccount internal immutable account;
    MockUSDC internal immutable usdc;
    SessionKeyValidator internal immutable sessions;
    uint256 internal immutable agentKey;
    address internal immutable merchant;
    address internal immutable stranger;
    address payable internal immutable bundler = payable(address(0xB0B0));
    SessionKeyValidator.SessionConfig internal cfg;

    struct Paid {
        uint256 timestamp;
        uint256 amount;
        uint256 generation;
    }

    Paid[] public ledger;
    uint256 public generation = 1;
    bool public revoked;
    uint256 public violations; // payments that landed while paused, revoked or outside the session window
    uint256 public attempts;
    uint256 public landed;

    constructor(
        EntryPoint ep_,
        AgentAccount account_,
        MockUSDC usdc_,
        SessionKeyValidator sessions_,
        uint256 agentKey_,
        address merchant_,
        address stranger_,
        SessionKeyValidator.SessionConfig memory cfg_
    ) {
        (ep, account, usdc, sessions, agentKey, merchant, stranger) =
        (ep_, account_, usdc_, sessions_, agentKey_, merchant_, stranger_);
        cfg = cfg_;
    }

    function ledgerLength() external view returns (uint256) {
        return ledger.length;
    }

    // ------------------------------------------------------------------ agent actions

    function pay(uint8 who, uint256 amount, uint32 warp) external {
        vm.warp(block.timestamp + (warp % 12 hours));
        address to = who % 4 == 0 ? stranger : merchant;
        amount = bound(amount, 0, 7_000_000);
        bytes memory exec = abi.encodeCall(
            account.execute,
            (bytes32(0), abi.encodePacked(address(usdc), uint256(0), abi.encodeCall(usdc.transfer, (to, amount))))
        );
        _send(exec);
    }

    function batchPay(uint256 a, uint256 b, bool includeStranger, uint32 warp) external {
        vm.warp(block.timestamp + (warp % 12 hours));
        Execution[] memory x = new Execution[](2);
        x[0] = Execution(address(usdc), 0, abi.encodeCall(usdc.transfer, (merchant, bound(a, 0, 4_000_000))));
        x[1] = Execution(
            address(usdc),
            0,
            abi.encodeCall(usdc.transfer, (includeStranger ? stranger : merchant, bound(b, 0, 4_000_000)))
        );
        _send(abi.encodeCall(account.execute, (bytes32(uint256(0x01) << 248), abi.encode(x))));
    }

    // ------------------------------------------------------------------ owner actions (rarer by selector weight)

    function togglePause() external {
        bool next = !account.isPaused(); // read before prank: a view call would consume it
        vm.prank(address(ep));
        account.setPaused(next);
    }

    function revoke() external {
        if (revoked) return;
        vm.prank(address(account));
        sessions.revokeSession(vm.addr(agentKey));
        revoked = true;
    }

    function reEnable() external {
        address[] memory r = new address[](1);
        r[0] = merchant;
        vm.prank(address(account));
        sessions.enableSession(vm.addr(agentKey), cfg, r, new SessionKeyValidator.CallPermission[](0));
        revoked = false;
        generation += 1;
    }

    // ------------------------------------------------------------------ internals

    function _send(bytes memory executeCall) internal {
        PackedUserOperation memory op;
        op.sender = address(account);
        op.nonce = ep.getNonce(address(account), 0);
        op.callData = abi.encodePacked(account.executeUserOp.selector, executeCall);
        op.accountGasLimits = bytes32((uint256(1_000_000) << 128) | uint256(1_000_000));
        op.preVerificationGas = 50_000;
        op.gasFees = bytes32((uint256(1) << 128) | uint256(1));
        (uint8 v, bytes32 r, bytes32 s) =
            vm.sign(agentKey, MessageHashUtils.toEthSignedMessageHash(ep.getUserOpHash(op)));
        op.signature = abi.encodePacked(address(sessions), vm.addr(agentKey), r, s, v);
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;

        uint256 before = usdc.balanceOf(address(account));
        attempts++;
        vm.prank(bundler, bundler);
        try ep.handleOps(ops, bundler) {} catch {}
        uint256 afterBal = usdc.balanceOf(address(account));
        if (afterBal < before) {
            landed++;
            ledger.push(Paid(block.timestamp, before - afterBal, generation));
            if (account.isPaused() || revoked || block.timestamp < cfg.validAfter || block.timestamp > cfg.validUntil) {
                violations++;
            }
        }
    }
}

/// Invariants (Phase 2 gate):
///  * a session's outflow in ANY rolling 24h window <= dailyLimit, and its op count <= maxTxPerDay (exact, from a ghost
///    ledger of payments that actually moved funds);
///  * account-wide outflow in any 24h window <= the SpendGuardHook cap, across session re-grants;
///  * every payment <= maxPerTx; nothing ever reaches a non-allowlisted recipient;
///  * nothing moves while paused, after revoke, or outside the session's validity window.
contract GuardrailsInvariant is GuardrailsTest {
    GuardrailsHandler internal handler;

    function setUp() public override {
        super.setUp();
        handler = new GuardrailsHandler(ep, account, usdc, sessions, AGENT_KEY, merchant, stranger, defaultConfig());
        usdc.mint(address(account), 10_000 * USDC_1);
        // weight: agent actions much more often than owner actions
        bytes4[] memory selectors = new bytes4[](9);
        selectors[0] = handler.pay.selector;
        selectors[1] = handler.pay.selector;
        selectors[2] = handler.pay.selector;
        selectors[3] = handler.pay.selector;
        selectors[4] = handler.batchPay.selector;
        selectors[5] = handler.batchPay.selector;
        selectors[6] = handler.togglePause.selector;
        selectors[7] = handler.revoke.selector;
        selectors[8] = handler.reEnable.selector;
        targetSelector(FuzzSelector({addr: address(handler), selectors: selectors}));
        targetContract(address(handler));
    }

    function _entry(uint256 i) internal view returns (uint256 ts, uint256 amount, uint256 gen) {
        (ts, amount, gen) = handler.ledger(i);
    }

    function invariant_sessionRollingDailyLimit_andCount() public view {
        uint256 n = handler.ledgerLength();
        for (uint256 i; i < n; ++i) {
            (uint256 ti, uint256 ai, uint256 gi) = _entry(i);
            assertLe(ai, MAX_PER_TX, "payment over maxPerTx");
            uint256 sum;
            uint256 count;
            for (uint256 j; j <= i; ++j) {
                (uint256 tj, uint256 aj, uint256 gj) = _entry(j);
                if (gj == gi && tj + 1 days > ti) {
                    sum += aj;
                    ++count;
                }
            }
            assertLe(sum, DAILY_LIMIT, "session rolling 24h outflow over dailyLimit");
            assertLe(count, MAX_TX_PER_DAY, "session rolling 24h payments over maxTxPerDay");
        }
    }

    function invariant_accountRollingCap_acrossSessions() public view {
        uint256 n = handler.ledgerLength();
        for (uint256 i; i < n; ++i) {
            (uint256 ti,,) = _entry(i);
            uint256 sum;
            for (uint256 j; j <= i; ++j) {
                (uint256 tj, uint256 aj,) = _entry(j);
                if (tj + 1 days > ti) sum += aj;
            }
            assertLe(sum, HOOK_CAP, "account rolling 24h outflow over SpendGuardHook cap");
        }
    }

    function invariant_neverPaysStranger() public view {
        assertEq(usdc.balanceOf(stranger), 0);
    }

    function invariant_nothingMovesWhenPausedRevokedOrExpired() public view {
        assertEq(handler.violations(), 0);
    }

    /// Non-vacuity: the handler really lands payments through the EntryPoint (and is stopped where it must be).
    function test_handler_landsPayments_andIsBlockedWhenPaused() public {
        handler.pay(1, 2_000_000, 0);
        assertEq(handler.landed(), 1);
        assertEq(usdc.balanceOf(merchant), 2_000_000);
        handler.togglePause();
        handler.pay(1, 1_000_000, 0);
        assertEq(handler.landed(), 1);
        handler.togglePause();
        handler.revoke();
        handler.pay(1, 1_000_000, 0);
        assertEq(handler.landed(), 1);
        handler.reEnable();
        handler.batchPay(1_000_000, 1_000_000, false, 0);
        assertEq(handler.landed(), 2);
        assertEq(handler.violations(), 0);
    }

    function afterInvariant() external view {
        assertGt(handler.attempts(), 0, "no attempts");
    }
}
