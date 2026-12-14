// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {AgentPaymaster} from "../../src/paymaster/AgentPaymaster.sol";
import {ToggleToken} from "../mocks/ToggleToken.sol";
import {PaymasterTest} from "../utils/PaymasterTest.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {Paymaster} from "@openzeppelin/contracts/account/paymaster/Paymaster.sol";
import {IEntryPoint as IOzEntryPoint, IPaymaster} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Vm} from "forge-std/Test.sol";

/// @notice AgentPaymaster through the real EntryPoint v0.7. Validation refusals surface as FailedOp "AA34 signature
///         error" (bad sponsorship), "AA32 paymaster expired or not due" (window) or FailedOpWithRevert "AA33 reverted"
///         with the paymaster's custom error (policy).
contract AgentPaymasterTest is PaymasterTest {
    // ================================================================ SPONSORED mode

    function test_sponsored_ownerOp_paidByDeposit_accountPaysNothing() public {
        uint256 accountEth = address(account).balance;
        uint256 accountDeposit = ep.balanceOf(address(account));
        uint256 pmDeposit = pm.getDeposit();
        address to = makeAddr("to");
        assertTrue(handleOk(sponsoredOwnerOp(singleExec(to, 1 ether, ""), sponsored())));
        assertEq(to.balance, 1 ether);
        assertEq(address(account).balance, accountEth - 1 ether, "account paid gas");
        assertEq(ep.balanceOf(address(account)), accountDeposit);
        assertLt(pm.getDeposit(), pmDeposit, "deposit paid");
    }

    function test_sponsored_sessionPayment_gasless() public {
        uint256 accountEth = address(account).balance;
        assertTrue(handleOk(sponsoredPay(merchant, 2_000_000, sponsored())));
        assertEq(usdc.balanceOf(merchant), 2_000_000);
        assertEq(address(account).balance, accountEth);
    }

    /// @notice Gasless deploy: a brand-new counterfactual account with zero ETH is deployed through initCode.
    function test_sponsored_counterfactualDeploy_withZeroEth() public {
        bytes memory initData = initDataFor(0xBEEF, true);
        address predicted = factory.getAddress(initData, 7);
        assertEq(predicted.code.length, 0);
        assertEq(predicted.balance, 0);

        PackedUserOperation memory op = buildOp(predicted, abi.encodeCall(AgentAccount.setPaused, (false)));
        op.initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, 7)));
        op = sponsor_(op, sponsored());
        op.signature = abi.encodePacked(address(passkey), webauthnSign(0xBEEF, ep.getUserOpHash(op), FLAGS_UP_UV));
        assertTrue(handleOk(op));
        assertGt(predicted.code.length, 0);
        assertEq(predicted.balance, 0);
        assertEq(ep.balanceOf(predicted), 0);
    }

    function test_sponsored_wrongSigner_rejected() public {
        Sponsorship memory s = sponsored();
        s.signerKey = 0xBAD;
        PackedUserOperation memory op = sponsoredPay(merchant, 1_000_000, s);
        expectRejectedPm(op, "AA34 signature error");
    }

    function test_sponsored_tamperedCallData_rejected() public {
        PackedUserOperation memory op =
            sponsor_(buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1))), sponsored());
        // The agent swaps the call after sponsorship and re-signs the op with its own key.
        op.callData = viaUserOp(usdcTransferCall(merchant, 5_000_000));
        op = signSession(op, AGENT_KEY);
        expectRejectedPm(op, "AA34 signature error");
    }

    function test_sponsored_tamperedGasFees_rejected() public {
        PackedUserOperation memory op =
            sponsor_(buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1))), sponsored());
        op.gasFees = bytes32((uint256(2 gwei) << 128) | uint256(2 gwei));
        op = signSession(op, AGENT_KEY);
        expectRejectedPm(op, "AA34 signature error");
    }

    function test_sponsored_tamperedValidity_rejected() public {
        Sponsorship memory s = sponsored();
        PackedUserOperation memory op = sponsor_(buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1))), s);
        // Extend validUntil in place (bytes 53..58 of paymasterAndData), keep the signature.
        bytes memory pmd = op.paymasterAndData;
        pmd[58] = bytes1(uint8(pmd[58]) + 1);
        op.paymasterAndData = pmd;
        op = signSession(op, AGENT_KEY);
        expectRejectedPm(op, "AA34 signature error");
    }

    function test_sponsored_replayOnNextNonce_rejected() public {
        PackedUserOperation memory op = sponsoredPay(merchant, 1_000_000, sponsored());
        assertTrue(handleOk(op));
        // Same paymasterAndData on the next op (new nonce): the sponsorship bound the old nonce.
        PackedUserOperation memory next = buildOp(address(account), op.callData);
        next.paymasterAndData = op.paymasterAndData;
        next = signSession(next, AGENT_KEY);
        expectRejectedPm(next, "AA34 signature error");
    }

    function test_sponsored_replayOnOtherPaymaster_rejected() public {
        AgentPaymaster other = deployPaymaster(sponsor);
        vm.prank(pmOwner);
        other.deposit{value: 1 ether}();
        PackedUserOperation memory op = sponsoredPay(merchant, 1_000_000, sponsored());
        // Point the same sponsorship at another paymaster with the same signer: the EIP-712 domain differs.
        bytes memory pmd = op.paymasterAndData;
        bytes20 otherAddr = bytes20(address(other));
        for (uint256 i; i < 20; ++i) {
            pmd[i] = otherAddr[i];
        }
        op.paymasterAndData = pmd;
        op = signSession(op, AGENT_KEY);
        expectRejectedPm(op, "AA34 signature error");
    }

    function test_sponsored_expired_rejected() public {
        Sponsorship memory s = sponsored();
        s.validUntil = uint48(block.timestamp - 1);
        expectRejectedPm(sponsoredPay(merchant, 1, s), "AA32 paymaster expired or not due");
    }

    function test_sponsored_notYetValid_rejected() public {
        Sponsorship memory s = sponsored();
        s.validAfter = uint48(block.timestamp + 60);
        expectRejectedPm(sponsoredPay(merchant, 1, s), "AA32 paymaster expired or not due");
    }

    function test_sponsored_noExpiry_rejected() public {
        Sponsorship memory s = sponsored();
        s.validUntil = 0;
        submitExpectRevert(sponsoredPay(merchant, 1, s), abi.encodeWithSelector(AgentPaymaster.MissingExpiry.selector));
    }

    function test_costAboveCap_rejected() public {
        PackedUserOperation memory op = buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1)));
        op.gasFees = bytes32((uint256(100 gwei) << 128) | uint256(100 gwei));
        op = signSession(sponsor_(op, sponsored()), AGENT_KEY);
        uint256 maxCost = (2_000_000 + 1_000_000 + 100_000 + uint256(PM_VERIFICATION_GAS) + PM_POSTOP_GAS) * 100 gwei;
        submitExpectRevert(op, abi.encodeWithSelector(AgentPaymaster.CostAboveCap.selector, maxCost, MAX_COST_PER_OP));
    }

    function test_paused_rejectsEverything_untilUnpaused() public {
        vm.prank(pmOwner);
        pm.setPaused(true);
        assertTrue(pm.paused());
        submitExpectRevert(
            sponsoredPay(merchant, 1, sponsored()), abi.encodeWithSelector(AgentPaymaster.PaymasterPaused.selector)
        );
        vm.prank(pmOwner);
        pm.setPaused(false);
        assertTrue(handleOk(sponsoredPay(merchant, 1, sponsored())));
    }

    function test_rotatedSigner_oldSponsorshipsRejected() public {
        PackedUserOperation memory op = sponsoredPay(merchant, 1, sponsored());
        vm.prank(pmOwner);
        pm.setSigner(makeAddr("newSigner"));
        expectRejectedPm(op, "AA34 signature error");
    }

    function test_malformedPaymasterData_rejected() public {
        PackedUserOperation memory op = sponsoredPay(merchant, 1, sponsored());
        // Drop the last signature byte.
        bytes memory pmd = op.paymasterAndData;
        assembly {
            mstore(pmd, sub(mload(pmd), 1))
        }
        op.paymasterAndData = pmd;
        op = signSession(op, AGENT_KEY);
        submitExpectRevert(op, abi.encodeWithSelector(AgentPaymaster.InvalidPaymasterData.selector));

        PackedUserOperation memory shortOp = buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1)));
        shortOp.paymasterAndData = abi.encodePacked(address(pm), PM_VERIFICATION_GAS, PM_POSTOP_GAS, uint8(0));
        shortOp = signSession(shortOp, AGENT_KEY);
        submitExpectRevert(shortOp, abi.encodeWithSelector(AgentPaymaster.InvalidPaymasterData.selector));
    }

    function test_tokenMode_wrongLength_rejected() public {
        approvePaymaster(50 * USDC_1);
        PackedUserOperation memory op = sponsoredPay(merchant, 1, inToken());
        op.paymasterAndData = abi.encodePacked(op.paymasterAndData, uint8(0));
        op = signSession(op, AGENT_KEY);
        submitExpectRevert(op, abi.encodeWithSelector(AgentPaymaster.InvalidPaymasterData.selector));
    }

    function test_unknownMode_rejected() public {
        PackedUserOperation memory op = buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1)));
        op.paymasterAndData = abi.encodePacked(
            address(pm),
            PM_VERIFICATION_GAS,
            PM_POSTOP_GAS,
            uint8(2),
            uint48(block.timestamp + 60),
            uint48(0),
            new bytes(65)
        );
        op = signSession(op, AGENT_KEY);
        submitExpectRevert(op, abi.encodeWithSelector(AgentPaymaster.InvalidMode.selector, uint8(2)));
    }

    function test_onlyEntryPoint() public {
        PackedUserOperation memory op = sponsoredPay(merchant, 1, sponsored());
        vm.expectRevert(abi.encodeWithSelector(Paymaster.PaymasterUnauthorized.selector, address(this)));
        pm.validatePaymasterUserOp(toOz(op), bytes32(0), 1);
        vm.expectRevert(abi.encodeWithSelector(Paymaster.PaymasterUnauthorized.selector, address(this)));
        pm.postOp(IPaymaster.PostOpMode.opSucceeded, "", 0, 0);
    }

    /// @notice T10 with sponsorship: an over-cap session op still validates on-chain (the cap needs TIMESTAMP), so it is
    ///         the sponsor service that must refuse to sign it. If it were signed, the deposit would pay for a refused op.
    function test_T10_overCapSessionOp_wouldBePaidByDeposit_ifSigned() public {
        assertTrue(handleOk(sponsoredPay(merchant, 5_000_000, sponsored())));
        uint256 before = pm.getDeposit();
        assertFalse(handleOk(sponsoredPay(merchant, 4_000_000, sponsored())), "over daily cap");
        assertLt(pm.getDeposit(), before, "the deposit paid for the refused op");
        assertEq(usdc.balanceOf(merchant), 5_000_000);
    }

    // ================================================================ TOKEN mode

    function test_token_sessionPayment_chargesUsdc_coversDeposit() public {
        approvePaymaster(50 * USDC_1);
        uint256 accountEth = address(account).balance;
        uint256 usdcBefore = usdc.balanceOf(address(account));
        uint256 depositBefore = pm.getDeposit();

        vm.recordLogs();
        handle(sponsoredPay(merchant, 2_000_000, inToken()));
        (uint256 charged, bool found) = chargedFromLogs(vm.getRecordedLogs());
        assertTrue(found, "GasPaidInToken");

        uint256 spentWei = depositBefore - pm.getDeposit();
        assertEq(usdc.balanceOf(merchant), 2_000_000);
        assertEq(usdc.balanceOf(address(account)), usdcBefore - 2_000_000 - charged, "account paid charge only");
        assertEq(usdc.balanceOf(address(pm)), charged);
        assertEq(address(account).balance, accountEth, "no ETH from the account");
        assertGt(charged, 0);
        // The charge covers everything the EntryPoint billed the deposit, at the signed price.
        assertGe(charged, pm.tokenCost(spentWei, PRICE), "deposit subsidised a token op");
    }

    function test_token_revertedExecution_stillCharged() public {
        approvePaymaster(50 * USDC_1);
        assertTrue(handleOk(sponsoredPay(merchant, 5_000_000, inToken())));
        uint256 pmUsdc = usdc.balanceOf(address(pm));
        // Over the 8 USDC daily cap: validated, refused in execution, gas still paid in USDC.
        assertFalse(handleOk(sponsoredPay(merchant, 4_000_000, inToken())));
        assertGt(usdc.balanceOf(address(pm)), pmUsdc);
        assertEq(usdc.balanceOf(merchant), 5_000_000);
    }

    function test_token_noAllowance_rejected() public {
        PackedUserOperation memory op = sponsoredPay(merchant, 1, inToken());
        uint256 prefund = expectedPrefund(op, PRICE);
        submitExpectRevert(op, abi.encodeWithSelector(AgentPaymaster.PrefundFailed.selector, address(account), prefund));
    }

    function test_token_allowanceIsTheHardCapOnGasSpend() public {
        PackedUserOperation memory probe = sponsoredPay(merchant, 1, inToken());
        uint256 prefund = expectedPrefund(probe, PRICE);
        approvePaymaster(prefund - 1);
        PackedUserOperation memory op = sponsoredPay(merchant, 1, inToken());
        submitExpectRevert(op, abi.encodeWithSelector(AgentPaymaster.PrefundFailed.selector, address(account), prefund));
    }

    function test_token_priceBelowFloor_rejected() public {
        approvePaymaster(50 * USDC_1);
        Sponsorship memory s = inToken();
        s.price = MIN_PRICE - 1;
        submitExpectRevert(
            sponsoredPay(merchant, 1, s),
            abi.encodeWithSelector(AgentPaymaster.PriceBelowFloor.selector, MIN_PRICE - 1, MIN_PRICE)
        );
    }

    function test_token_postOpGasBelowFloor_rejected() public {
        approvePaymaster(50 * USDC_1);
        Sponsorship memory s = inToken();
        s.postOpGas = MIN_POSTOP_GAS - 1;
        submitExpectRevert(
            sponsoredPay(merchant, 1, s),
            abi.encodeWithSelector(AgentPaymaster.PostOpGasBelowFloor.selector, MIN_POSTOP_GAS - 1, MIN_POSTOP_GAS)
        );
    }

    function test_token_badSignature_noPrefundTaken() public {
        approvePaymaster(50 * USDC_1);
        Sponsorship memory s = inToken();
        s.signerKey = 0xBAD;
        uint256 before = usdc.balanceOf(address(account));
        expectRejectedPm(sponsoredPay(merchant, 1, s), "AA34 signature error");
        assertEq(usdc.balanceOf(address(account)), before);
    }

    /// @notice Inflating the (signed) postOp gas limit does not shift the v0.7 unused-gas penalty onto the deposit.
    function test_token_inflatedPostOpLimit_chargeStillCoversDeposit() public {
        approvePaymaster(80 * USDC_1);
        Sponsorship memory s = inToken();
        s.postOpGas = 2_000_000;
        uint256 depositBefore = pm.getDeposit();
        vm.recordLogs();
        handle(sponsoredPay(merchant, 1, s));
        (uint256 charged,) = chargedFromLogs(vm.getRecordedLogs());
        assertGe(charged, pm.tokenCost(depositBefore - pm.getDeposit(), PRICE));
    }

    function test_token_failedRefund_isOwed_thenClaimable() public {
        ToggleToken tt = new ToggleToken();
        AgentPaymaster tpm =
            new AgentPaymaster(IOzEntryPoint(address(ep)), IERC20(address(tt)), pmOwner, sponsor, defaultPmConfig());
        vm.startPrank(pmOwner);
        tpm.deposit{value: 1 ether}();
        vm.stopPrank();
        tt.mint(address(account), 100 * USDC_1);
        require(
            handleOk(ownerOp(singleExec(address(tt), 0, abi.encodeCall(tt.approve, (address(tpm), 100 * USDC_1))))),
            "approve"
        );
        tt.freeze(address(tpm)); // refunds out of the paymaster fail

        PackedUserOperation memory op = signSession(
            sponsorWith(tpm, buildOp(address(account), viaUserOp(usdcTransferCall(merchant, 1_000_000))), inToken()),
            AGENT_KEY
        );
        assertTrue(handleOk(op), "the account's op is not reverted by a failed refund");
        uint256 owed = tpm.owedRefund(address(account));
        assertGt(owed, 0);
        assertEq(tpm.totalOwed(), owed);
        assertEq(usdc.balanceOf(merchant), 1_000_000);

        // Owed refunds cannot be withdrawn by the owner.
        uint256 free = tt.balanceOf(address(tpm)) - owed;
        vm.prank(pmOwner);
        vm.expectRevert(abi.encodeWithSelector(AgentPaymaster.InsufficientFreeTokens.selector, free + 1, free));
        tpm.withdrawTokens(pmOwner, free + 1);

        tt.freeze(address(0));
        uint256 balBefore = tt.balanceOf(address(account));
        vm.prank(address(account));
        tpm.claimRefund(address(account));
        assertEq(tt.balanceOf(address(account)), balBefore + owed);
        assertEq(tpm.owedRefund(address(account)), 0);
        assertEq(tpm.totalOwed(), 0);

        vm.prank(address(account));
        vm.expectRevert(AgentPaymaster.NothingOwed.selector);
        tpm.claimRefund(address(account));
        vm.expectRevert(AgentPaymaster.ZeroAddress.selector);
        tpm.claimRefund(address(0));

        vm.prank(pmOwner);
        tpm.withdrawTokens(pmOwner, free);
        assertEq(tt.balanceOf(pmOwner), free);
    }

    // ================================================================ owner / config

    function test_ownerFunctions_onlyOwner() public {
        bytes memory err = abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(this));
        vm.expectRevert(err);
        pm.setSigner(address(1));
        vm.expectRevert(err);
        pm.setConfig(defaultPmConfig());
        vm.expectRevert(err);
        pm.setPaused(true);
        vm.expectRevert(err);
        pm.withdrawTokens(address(this), 0);
        vm.expectRevert(err);
        pm.withdrawTo(payable(address(this)), 1);
        vm.expectRevert(err);
        pm.addStake(1);
        vm.expectRevert(err);
        pm.unlockStake();
        vm.expectRevert(err);
        pm.withdrawStake(payable(address(this)));
    }

    function test_config_validation() public {
        AgentPaymaster.Config memory c = defaultPmConfig();
        vm.startPrank(pmOwner);
        c.maxCostPerOp = 0;
        vm.expectRevert(AgentPaymaster.InvalidConfig.selector);
        pm.setConfig(c);
        c = defaultPmConfig();
        c.minTokenPerNative = 0;
        vm.expectRevert(AgentPaymaster.InvalidConfig.selector);
        pm.setConfig(c);
        c = defaultPmConfig();
        c.minPostOpGas = 500_001;
        vm.expectRevert(AgentPaymaster.InvalidConfig.selector);
        pm.setConfig(c);
        c = defaultPmConfig();
        c.postOpOverheadGas = 0;
        vm.expectRevert(AgentPaymaster.InvalidConfig.selector);
        pm.setConfig(c);
        c.postOpOverheadGas = 500_001;
        vm.expectRevert(AgentPaymaster.InvalidConfig.selector);
        pm.setConfig(c);
        c = defaultPmConfig();
        c.maxCostPerOp = 1 ether;
        pm.setConfig(c);
        assertEq(pm.config().maxCostPerOp, 1 ether);
        vm.expectRevert(AgentPaymaster.ZeroAddress.selector);
        pm.setSigner(address(0));
        vm.expectRevert(AgentPaymaster.ZeroAddress.selector);
        pm.withdrawTokens(address(0), 0);
        vm.stopPrank();
    }

    function test_constructor_rejectsZeroAddresses() public {
        vm.expectRevert(AgentPaymaster.ZeroAddress.selector);
        new AgentPaymaster(IOzEntryPoint(address(0)), IERC20(address(usdc)), pmOwner, sponsor, defaultPmConfig());
        vm.expectRevert(AgentPaymaster.ZeroAddress.selector);
        new AgentPaymaster(IOzEntryPoint(address(ep)), IERC20(address(0)), pmOwner, sponsor, defaultPmConfig());
        vm.expectRevert(AgentPaymaster.ZeroAddress.selector);
        new AgentPaymaster(IOzEntryPoint(address(ep)), IERC20(address(usdc)), pmOwner, address(0), defaultPmConfig());
    }

    function test_depositAndStakeLifecycle() public {
        assertEq(address(pm.entryPoint()), address(ep));
        assertEq(pm.getDeposit(), 10 ether);
        address payable sink = payable(makeAddr("sink"));
        vm.startPrank(pmOwner);
        pm.withdrawTo(sink, 1 ether);
        assertEq(sink.balance, 1 ether);
        pm.unlockStake();
        vm.warp(block.timestamp + 1 days + 1);
        pm.withdrawStake(sink);
        vm.stopPrank();
        assertEq(sink.balance, 2 ether);
    }

    function test_ownership_isTwoStep() public {
        address next = makeAddr("next");
        vm.prank(pmOwner);
        pm.transferOwnership(next);
        assertEq(pm.owner(), pmOwner);
        vm.prank(next);
        pm.acceptOwnership();
        assertEq(pm.owner(), next);
    }

    // ================================================================ pricing math

    function testFuzz_tokenCost_roundsUp_andSaturates(uint256 nativeCost, uint256 price) public view {
        uint256 c = pm.tokenCost(nativeCost, price);
        (bool okMul, uint256 prod) = tryMul(nativeCost, price);
        if (okMul) {
            uint256 floor = prod / 1e18;
            assertEq(c, prod % 1e18 == 0 ? floor : floor + 1);
        } else {
            // 512-bit product: exact unless the quotient overflows uint256.
            assertTrue(c == type(uint256).max || c >= nativeCost / 1e18);
        }
    }

    function test_tokenCost_examples() public view {
        assertEq(pm.tokenCost(1 ether, PRICE), 3000e6);
        assertEq(pm.tokenCost(1, PRICE), 1); // dust rounds up, never to zero
        assertEq(pm.tokenCost(0, PRICE), 0);
        assertEq(pm.tokenCost(type(uint256).max, type(uint256).max), type(uint256).max);
    }

    // ================================================================ helpers

    function expectRejectedPm(PackedUserOperation memory op, string memory reason) internal {
        expectRejected(op, reason);
    }

    function expectedPrefund(PackedUserOperation memory op, uint256 price) internal view returns (uint256) {
        uint256 verif = uint128(uint256(op.accountGasLimits) >> 128);
        uint256 callGas = uint128(uint256(op.accountGasLimits));
        uint256 maxFee = uint128(uint256(op.gasFees));
        uint256 maxCost = (verif + callGas + op.preVerificationGas + PM_VERIFICATION_GAS + PM_POSTOP_GAS) * maxFee;
        uint256 extra = uint256(POSTOP_OVERHEAD) + (callGas + PM_POSTOP_GAS) / 10;
        return pm.tokenCost(maxCost + extra * maxFee, price);
    }

    function chargedFromLogs(Vm.Log[] memory logs) internal view returns (uint256 charged, bool found) {
        bytes32 topic = AgentPaymaster.GasPaidInToken.selector;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(pm) && logs[i].topics[0] == topic) {
                (charged,) = abi.decode(logs[i].data, (uint256, uint256));
                found = true;
            }
        }
    }

    function tryMul(uint256 a, uint256 b) internal pure returns (bool, uint256) {
        unchecked {
            if (a == 0) return (true, 0);
            uint256 c = a * b;
            if (c / a != b) return (false, 0);
            return (true, c);
        }
    }
}
