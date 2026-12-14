// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {SessionKeyValidator} from "../../src/modules/SessionKeyValidator.sol";
import {AgentPaymaster} from "../../src/paymaster/AgentPaymaster.sol";
import {PaymasterTest} from "../utils/PaymasterTest.sol";
import {PackedUserOperation as OzOp} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Test, Vm, console} from "forge-std/Test.sol";

/// @dev Plays an attacker who controls the agent session key and the bundler but NOT the sponsor key: forges
///      sponsorships, replays and tampers with real ones, picks gas limits and fees, and mixes in honest sponsored
///      ops (SPONSORED and TOKEN mode). The paymaster owner pauses and unpauses. Ghost totals track who paid what.
contract PaymasterDrainHandler is Test {
    EntryPoint internal immutable ep;
    AgentAccount internal immutable account;
    MockUSDC internal immutable usdc;
    AgentPaymaster internal immutable pm;
    address internal immutable validator;
    address internal immutable merchant;
    address internal immutable pmOwner;
    uint256 internal immutable agentKey;
    uint256 internal immutable sponsorKey;
    address payable internal constant BUNDLER = payable(address(0xB0B0));

    /// @dev Deposit spent on ops that the sponsor key did not sign as submitted: must stay 0.
    uint256 public depositSpentUnauthorized;
    /// @dev TOKEN mode: tokens charged vs. the deposit spend valued at the signed price.
    uint256 public tokenCharged;
    uint256 public tokenValueOfDepositSpent;
    uint256 public honestOps;
    uint256 public forgedOps;
    bytes internal lastPmData; // a real sponsorship to replay
    bytes internal lastCallData;

    constructor(
        EntryPoint ep_,
        AgentAccount account_,
        MockUSDC usdc_,
        AgentPaymaster pm_,
        address validator_,
        address merchant_,
        address pmOwner_,
        uint256 agentKey_,
        uint256 sponsorKey_
    ) {
        (ep, account, usdc, pm, validator, merchant, pmOwner, agentKey, sponsorKey) =
        (ep_, account_, usdc_, pm_, validator_, merchant_, pmOwner_, agentKey_, sponsorKey_);
    }

    // ------------------------------------------------------------------ actions

    function honest(
        bool tokenMode,
        uint256 amount,
        uint32 callGas,
        uint32 postOpGas,
        uint64 fee,
        uint256 price,
        uint32 warp
    ) external {
        vm.warp(block.timestamp + (warp % 6 hours));
        PackedUserOperation memory op = _op(bound(amount, 1, 3_000_000), callGas, fee);
        price = bound(price, 100e6, 10_000e6);
        uint128 pog = uint128(bound(postOpGas, 60_000, 1_500_000));
        op = _sponsor(op, tokenMode ? 1 : 0, price, pog, sponsorKey);
        lastPmData = op.paymasterAndData;
        lastCallData = op.callData;
        op = _signSession(op);
        uint256 depositBefore = pm.getDeposit();
        (bool included, uint256 charged) = _submit(op);
        if (!included) return;
        honestOps++;
        uint256 spent = depositBefore - pm.getDeposit();
        if (tokenMode) {
            tokenCharged += charged;
            tokenValueOfDepositSpent += pm.tokenCost(spent, price);
        }
    }

    function forged(uint256 key, bool tokenMode, uint256 amount, uint64 fee) external {
        key = bound(key, 1, 1e30);
        if (key == sponsorKey) key += 1;
        PackedUserOperation memory op = _op(bound(amount, 1, 3_000_000), 300_000, fee);
        op = _signSession(_sponsor(op, tokenMode ? 1 : 0, 3000e6, 80_000, key));
        _unauthorized(op);
    }

    function replayLast(uint64 fee) external {
        if (lastPmData.length == 0) return;
        PackedUserOperation memory op = _op(1, 300_000, fee);
        op.callData = lastCallData;
        op.paymasterAndData = lastPmData;
        _unauthorized(_signSession(op));
    }

    function tamper(uint8 what, uint64 fee) external {
        PackedUserOperation memory op = _op(1_000_000, 300_000, fee);
        op = _sponsor(op, what % 2, 3000e6, 80_000, sponsorKey);
        uint8 w = what % 4;
        if (w == 0) op.callData = _transferCall(merchant, 2_000_000);
        else if (w == 1) op.gasFees = bytes32((uint256(50 gwei) << 128) | uint256(50 gwei));
        else if (w == 2) op.accountGasLimits = bytes32((uint256(900_000) << 128) | uint256(3_000_000));
        else op.preVerificationGas += 1;
        _unauthorized(_signSession(op));
    }

    function togglePause() external {
        bool next = !pm.paused();
        vm.prank(pmOwner);
        pm.setPaused(next);
    }

    // ------------------------------------------------------------------ internals

    function _unauthorized(PackedUserOperation memory op) private {
        uint256 depositBefore = pm.getDeposit();
        (bool included,) = _submit(op);
        if (included) forgedOps++;
        depositSpentUnauthorized += depositBefore - pm.getDeposit();
    }

    function _submit(PackedUserOperation memory op) private returns (bool included, uint256 charged) {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.recordLogs();
        vm.prank(BUNDLER, BUNDLER);
        try ep.handleOps(ops, BUNDLER) {
            included = true;
        } catch {
            return (false, 0);
        }
        Vm.Log[] memory logs = vm.getRecordedLogs();
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(pm) && logs[i].topics[0] == AgentPaymaster.GasPaidInToken.selector) {
                (charged,) = abi.decode(logs[i].data, (uint256, uint256));
            }
        }
    }

    function _transferCall(address to, uint256 amount) private view returns (bytes memory) {
        bytes memory exec = abi.encodeCall(
            account.execute,
            (bytes32(0), abi.encodePacked(address(usdc), uint256(0), abi.encodeCall(usdc.transfer, (to, amount))))
        );
        return abi.encodePacked(account.executeUserOp.selector, exec);
    }

    function _op(uint256 amount, uint32 callGas, uint64 fee) private view returns (PackedUserOperation memory op) {
        op.sender = address(account);
        op.nonce = ep.getNonce(address(account), 0);
        op.callData = _transferCall(merchant, amount);
        op.accountGasLimits = bytes32((uint256(400_000) << 128) | uint256(bound(callGas, 150_000, 2_000_000)));
        op.preVerificationGas = 60_000;
        uint256 f = bound(fee, 1, 5 gwei);
        op.gasFees = bytes32((f << 128) | f);
    }

    function _sponsor(PackedUserOperation memory op, uint8 mode, uint256 price, uint128 postOpGas, uint256 key)
        private
        view
        returns (PackedUserOperation memory)
    {
        uint48 until = uint48(block.timestamp + 1 hours);
        bytes memory head = abi.encodePacked(address(pm), uint128(150_000), postOpGas, mode, until, uint48(0));
        op.paymasterAndData = mode == 1 ? abi.encodePacked(head, price) : head;
        bytes32 digest =
            pm.getHash(abi.decode(abi.encode(op), (OzOp)), AgentPaymaster.Mode(mode), mode == 1 ? price : 0, 0, until);
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        op.paymasterAndData = abi.encodePacked(op.paymasterAndData, r, s, v);
        return op;
    }

    function _signSession(PackedUserOperation memory op) private view returns (PackedUserOperation memory) {
        (uint8 v, bytes32 r, bytes32 s) =
            vm.sign(agentKey, MessageHashUtils.toEthSignedMessageHash(ep.getUserOpHash(op)));
        op.signature = abi.encodePacked(validator, vm.addr(agentKey), r, s, v);
        return op;
    }
}

/// @notice T7 (paymaster drain): only sponsor-signed ops, exactly as signed, ever spend the deposit; TOKEN-mode ops
///         always pay at least what they cost the deposit; USDC is conserved and the paymaster holds exactly the charges.
contract PaymasterDrainInvariantTest is PaymasterTest {
    PaymasterDrainHandler internal h;
    uint256 internal usdcTotal;

    function setUp() public override {
        super.setUp();
        usdc.mint(address(account), 900 * USDC_1);
        approvePaymaster(type(uint256).max);
        // Long-lived session with a high daily budget so the run exercises the paymaster rather than session caps.
        require(handleOk(ownerOp(enableCall(agent, _bigSession(), oneRecipient(merchant), noCalls()))), "re-enable");
        h = new PaymasterDrainHandler(
            ep, account, usdc, pm, address(sessions), merchant, pmOwner, AGENT_KEY, SPONSOR_KEY
        );
        usdcTotal = usdc.balanceOf(address(account)) + usdc.balanceOf(merchant) + usdc.balanceOf(address(pm));
        targetContract(address(h));
    }

    function _bigSession() private view returns (SessionKeyValidator.SessionConfig memory c) {
        c = defaultConfig();
        c.validUntil = uint48(T0 + 365 days);
        c.dailyLimit = 1000 * uint128(USDC_1);
        c.maxTxPerDay = 256;
    }

    /// @dev Non-vacuity: honest ops do get included across the campaign (reported, see docs/security).
    function afterInvariant() external view {
        console.log("honest ops included", h.honestOps(), "token charged", h.tokenCharged());
    }

    function invariant_unsignedOpsNeverSpendTheDeposit() public view {
        assertEq(h.depositSpentUnauthorized(), 0);
        assertEq(h.forgedOps(), 0);
    }

    function invariant_tokenOpsCoverTheirDepositCost() public view {
        assertGe(h.tokenCharged(), h.tokenValueOfDepositSpent());
    }

    function invariant_usdcConserved_paymasterHoldsCharges() public view {
        assertEq(usdc.balanceOf(address(account)) + usdc.balanceOf(merchant) + usdc.balanceOf(address(pm)), usdcTotal);
        assertEq(usdc.balanceOf(address(pm)), h.tokenCharged());
        assertEq(pm.totalOwed(), 0);
    }
}
