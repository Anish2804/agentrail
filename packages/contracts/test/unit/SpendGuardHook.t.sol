// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {RollingWindow} from "../../src/libraries/RollingWindow.sol";
import {SpendGuardHook} from "../../src/modules/SpendGuardHook.sol";
import {MockExecutor} from "../mocks/MockModules.sol";
import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

contract Token is ERC20("T", "T") {
    function mint(address to, uint256 a) external {
        _mint(to, a);
    }
}

/// @notice Account-wide rolling cap through the real EntryPoint. The hook applies to every signer, including the
///         owner passkey: it is a key-independent safety net (ADR-028).
contract SpendGuardHookTest is GuardrailsTest {
    function _ownerPay(address to, uint256 amount) internal returns (bool) {
        return handleOk(ownerOp(usdcTransferCall(to, amount)));
    }

    function _setCap(address asset, uint128 cap) internal returns (bool) {
        return handleOk(
            ownerOp(
                abi.encodeCall(account.configureModule, (address(guard), abi.encodeCall(guard.setCap, (asset, cap))))
            )
        );
    }

    function test_installed_withCap() public view {
        assertTrue(guard.isInstalled(address(account)));
        assertEq(guard.capOf(address(account), address(usdc)), HOOK_CAP);
        assertEq(guard.assetsOf(address(account)).length, 1);
        assertTrue(guard.isModuleType(4));
        assertFalse(guard.isModuleType(1));
    }

    function test_ownerOutflow_withinCap_thenBlocked_thenRolls() public {
        assertTrue(_ownerPay(stranger, 15_000_000));
        assertTrue(_ownerPay(stranger, 5_000_000)); // = cap
        assertFalse(_ownerPay(stranger, 1), "outflow over the account-wide cap succeeded");
        assertEq(usdc.balanceOf(stranger), 20_000_000);
        vm.warp(T0 + 1 days);
        assertTrue(_ownerPay(stranger, 20_000_000));
    }

    function test_sessionAndOwner_shareTheAccountCap() public {
        assertTrue(_ownerPay(stranger, 16_000_000));
        assertTrue(handleOk(pay(merchant, 4_000_000))); // 20 = cap
        assertFalse(handleOk(pay(merchant, 1)), "session outflow over account cap succeeded");
    }

    function test_inflowInSameExecution_offsetsOutflow() public {
        // net zero: the account pays 10 and receives 10 back in one batch (owner op)
        Token t = new Token();
        t.mint(address(account), 100);
        address[] memory assets = new address[](1);
        assets[0] = address(t);
        assertTrue(_setCap(address(t), 10));
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(t), 0, abi.encodeCall(t.transfer, (stranger, 10)));
        b[1] = Execution(address(usdc), 0, abi.encodeCall(usdc.transfer, (stranger, 1)));
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.execute, (MODE_BATCH, abi.encode(b))))));
        (uint256 sum,) = guard.spentInWindow(address(account), address(t));
        assertEq(sum, 10);
        assertFalse(handleOk(ownerOp(singleExec(address(t), 0, abi.encodeCall(t.transfer, (stranger, 1))))));
    }

    function test_nativeCoinCap() public {
        assertTrue(_setCap(address(0), 1 ether));
        assertTrue(handleOk(ownerOp(singleExec(stranger, 0.6 ether, ""))));
        assertFalse(handleOk(ownerOp(singleExec(stranger, 0.5 ether, ""))));
        assertEq(stranger.balance, 0.6 ether);
    }

    function test_setCap_zero_stopsGuarding_andRemovesAsset() public {
        assertTrue(_setCap(address(usdc), 0));
        assertEq(guard.assetsOf(address(account)).length, 0);
        assertTrue(_ownerPay(stranger, 50_000_000));
    }

    function test_raiseCap() public {
        assertTrue(_ownerPay(stranger, 20_000_000));
        assertFalse(_ownerPay(stranger, 1));
        assertTrue(_setCap(address(usdc), 30_000_000));
        assertTrue(_ownerPay(stranger, 10_000_000));
    }

    function test_maxAssets() public {
        for (uint160 i = 1; i < 8; ++i) {
            vm.prank(address(account));
            guard.setCap(address(i), 1);
        }
        vm.prank(address(account));
        vm.expectRevert(SpendGuardHook.TooManyAssets.selector);
        guard.setCap(address(9), 1);
        // updating an existing asset is fine
        vm.prank(address(account));
        guard.setCap(address(1), 2);
        assertEq(guard.capOf(address(account), address(1)), 2);
    }

    function test_removeAsset_inMiddle() public {
        vm.startPrank(address(account));
        guard.setCap(address(1), 1);
        guard.setCap(address(2), 1);
        guard.setCap(address(1), 0);
        guard.setCap(address(77), 0); // unknown asset, cap 0: no-op
        vm.stopPrank();
        address[] memory a = guard.assetsOf(address(account));
        assertEq(a.length, 2);
        assertEq(a[0], address(usdc));
        assertEq(a[1], address(2));
    }

    function test_executorPath_isGuarded() public {
        MockExecutor ex = new MockExecutor();
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.installModule, (2, address(ex), "")))));
        vm.expectRevert(abi.encodeWithSelector(RollingWindow.WindowLimitExceeded.selector, 21_000_000, HOOK_CAP));
        ex.exec(
            address(account),
            MODE_SINGLE,
            abi.encodePacked(address(usdc), uint256(0), abi.encodeCall(usdc.transfer, (stranger, 21_000_000)))
        );
    }

    function test_uninstall_bypassesHook_andClears_reinstallFresh() public {
        assertTrue(_ownerPay(stranger, 20_000_000));
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.uninstallModule, (4, address(guard), "")))));
        assertFalse(guard.isInstalled(address(account)));
        assertEq(guard.assetsOf(address(account)).length, 0);
        assertEq(guard.capOf(address(account), address(usdc)), 0);
        assertTrue(handleOk(ownerOp(abi.encodeCall(account.installModule, (4, address(guard), hookInit(HOOK_CAP))))));
        (uint256 sum,) = guard.spentInWindow(address(account), address(usdc));
        assertEq(sum, 0, "old window leaked into new install");
    }

    function test_lifecycle_errors() public {
        vm.startPrank(address(account));
        vm.expectRevert(abi.encodeWithSelector(SpendGuardHook.AlreadyInstalled.selector, address(account)));
        guard.onInstall("");
        vm.stopPrank();
        vm.expectRevert(abi.encodeWithSelector(SpendGuardHook.NotInstalled.selector, address(this)));
        guard.onUninstall("");
        vm.expectRevert(abi.encodeWithSelector(SpendGuardHook.NotInstalled.selector, address(this)));
        guard.setCap(address(usdc), 1);
        address[] memory assets = new address[](2);
        uint128[] memory caps = new uint128[](1);
        vm.expectRevert(SpendGuardHook.LengthMismatch.selector);
        guard.onInstall(abi.encode(assets, caps));
        guard.onInstall(""); // empty init is allowed
        assertTrue(guard.isInstalled(address(this)));
    }

    function test_removeLastAsset_andView() public {
        vm.startPrank(address(account));
        guard.setCap(address(5), 1);
        guard.setCap(address(5), 0);
        vm.stopPrank();
        assertEq(guard.assetsOf(address(account)).length, 1);
        (uint256 sum, uint256 count) = guard.spentInWindow(address(account), address(5));
        assertEq(sum + count, 0);
    }

    function test_maxOutflowsPerWindow() public {
        vm.prank(address(account));
        guard.setCap(address(usdc), type(uint128).max);
        for (uint256 i; i < guard.MAX_OUTFLOWS_PER_WINDOW(); ++i) {
            vm.prank(address(account));
            bytes memory d = guard.preCheck(address(0), 0, "");
            vm.prank(address(account));
            usdc.transfer(stranger, 1);
            vm.prank(address(account));
            guard.postCheck(d);
        }
        vm.prank(address(account));
        bytes memory last = guard.preCheck(address(0), 0, "");
        vm.prank(address(account));
        usdc.transfer(stranger, 1);
        vm.prank(address(account));
        vm.expectRevert(abi.encodeWithSelector(RollingWindow.WindowCountExceeded.selector, 257, 256));
        guard.postCheck(last);
    }

    /// The indexer rebuilds caps and outflows from these events.
    function test_events_carryTheRecordedState() public {
        vm.startPrank(address(account));
        vm.expectEmit(address(guard));
        emit SpendGuardHook.CapSet(address(account), address(usdc), 500);
        guard.setCap(address(usdc), 500);
        for (uint256 i = 1; i <= 2; ++i) {
            bytes memory d = guard.preCheck(address(0), 0, "");
            usdc.transfer(stranger, 200);
            vm.expectEmit(address(guard));
            emit SpendGuardHook.Outflow(address(account), address(usdc), 200, 200 * i);
            guard.postCheck(d);
        }
        vm.stopPrank();
    }

    function test_capRemovedInsideHookedCall_isNotEnforcedForThatCall() public {
        vm.prank(address(account));
        bytes memory d = guard.preCheck(address(0), 0, "");
        vm.startPrank(address(account));
        guard.setCap(address(usdc), 0);
        usdc.transfer(stranger, 50_000_000);
        guard.postCheck(d);
        vm.stopPrank();
    }
}
