// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {IAgentAccount} from "../../src/interfaces/IAgentAccount.sol";
import {MockExecutor, MockHook, MockTarget, MockValidator, MockWrongTypeModule} from "../mocks/MockModules.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {ERC7579Utils, Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {IERC1271} from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import {IAccount, IEntryPoint, PackedUserOperation as OzOp} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {
    IERC7579AccountConfig,
    IERC7579Execution,
    IERC7579ModuleConfig
} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {Initializable} from "@openzeppelin/contracts/proxy/utils/Initializable.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

contract AgentAccountTest is AgentRailTest {
    MockValidator internal mv;
    MockExecutor internal mx;
    MockHook internal mh;
    MockTarget internal target;

    function setUp() public override {
        super.setUp();
        mv = new MockValidator();
        mx = new MockExecutor();
        mh = new MockHook();
        target = new MockTarget();
    }

    // ------------------------------------------------------------------ helpers

    function _asEP() internal {
        vm.prank(address(ep));
    }

    function _install(uint256 t, address m) internal {
        _asEP();
        account.installModule(t, m, "");
    }

    function _ozOp(bytes memory callData, bytes memory signature) internal view returns (OzOp memory op) {
        op.sender = address(account);
        op.callData = callData;
        op.signature = signature;
    }

    function _validate(bytes memory callData, bytes memory signature) internal returns (uint256) {
        _asEP();
        return account.validateUserOp(_ozOp(callData, signature), keccak256("h"), 0);
    }

    function _exec(address t, uint256 value, bytes memory data) internal returns (bytes memory) {
        return abi.encodePacked(t, value, data);
    }

    // ------------------------------------------------------------------ initialization

    function test_initialize_installsOwnerValidator() public view {
        assertEq(account.ownerValidator(), address(passkey));
        assertTrue(account.isModuleInstalled(1, address(passkey), ""));
        assertEq(account.validators().length, 1);
        assertEq(address(account.entryPoint()), address(ep));
    }

    function test_initialize_cannotRunTwice() public {
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        account.initialize(address(passkey), ownerInitData());
    }

    function test_implementation_isLocked() public {
        AgentAccount impl = factory.accountImplementation();
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        impl.initialize(address(passkey), ownerInitData());
    }

    function test_initialize_rejectsCodelessOwnerValidator() public {
        AgentAccount fresh = AgentAccount(payable(address(new ProxyHarness(address(factory.accountImplementation())))));
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.InvalidOwnerValidator.selector, address(0xbeef)));
        fresh.initialize(address(0xbeef), "");
    }

    function test_storageSlot_matchesErc7201Formula() public view {
        bytes32 expected =
            keccak256(abi.encode(uint256(keccak256("agentrail.storage.AgentAccount")) - 1)) & ~bytes32(uint256(0xff));
        // ownerValidator lives at slot offset 5 (two EnumerableSets take 2 slots each, then hook, then ownerValidator)
        bytes32 raw = vm.load(address(account), bytes32(uint256(expected) + 5));
        assertEq(address(uint160(uint256(raw))), address(passkey));
    }

    // ------------------------------------------------------------------ validateUserOp

    function test_validateUserOp_onlyEntryPoint() public {
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.validateUserOp(_ozOp("", ""), bytes32(0), 0);
    }

    function test_validateUserOp_shortSignature_fails() public {
        assertEq(_validate(singleExec(address(target), 0, ""), hex"1234"), 1);
    }

    function test_validateUserOp_unknownValidator_fails() public {
        assertEq(_validate(singleExec(address(target), 0, ""), abi.encodePacked(address(mv))), 1);
    }

    function test_validateUserOp_routesToValidator_andStripsPrefix() public {
        _install(1, address(mv));
        mv.setValidationData(0);
        assertEq(
            _validate(viaUserOp(singleExec(address(target), 0, "")), abi.encodePacked(address(mv), hex"c0ffee")), 0
        );
        assertEq(mv.lastSignature(), hex"c0ffee", "validator prefix not stripped");
        mv.setValidationData(1);
        assertEq(_validate(viaUserOp(singleExec(address(target), 0, "")), abi.encodePacked(address(mv))), 1);
    }

    function test_validateUserOp_passesThroughTimeBounds() public {
        _install(1, address(mv));
        uint256 vd = (uint256(1000) << 208) | (uint256(5000) << 160); // validAfter=1000, validUntil=5000
        mv.setValidationData(vd);
        assertEq(_validate(viaUserOp(singleExec(address(target), 0, "")), abi.encodePacked(address(mv))), vd);
    }

    function test_validateUserOp_nonOwnerValidator_mustUseExecuteUserOp() public {
        _install(1, address(mv));
        mv.setValidationData(0);
        bytes memory sig = abi.encodePacked(address(mv));
        // plain execute would skip the validator's execution guard: refused for non-owner validators
        assertEq(_validate(singleExec(address(target), 0, ""), sig), 1);
        // executeUserOp must wrap a canonical execute call
        assertEq(_validate(viaUserOp(hex"deadbeef"), sig), 1);
        assertEq(_validate(viaUserOp(abi.encodePacked(singleExec(address(target), 0, ""), hex"00")), sig), 1);
        assertEq(_validate(viaUserOp(singleExec(address(target), 0, "")), sig), 0);
    }

    function test_owner_mayUseExecuteOrExecuteUserOp_endToEnd() public {
        assertTrue(handleOk(ownerOp(singleExec(address(target), 0, abi.encodeCall(target.setValue, (3))))));
        assertEq(target.value(), 3);
        assertTrue(handleOk(ownerOp(viaUserOp(singleExec(address(target), 0, abi.encodeCall(target.setValue, (4)))))));
        assertEq(target.value(), 4);
    }

    function test_executeUserOp_nonOwner_runsGuardThenExecutes() public {
        _install(1, address(mv));
        bytes memory executeCall = singleExec(address(target), 0, abi.encodeCall(target.setValue, (9)));
        PackedUserOperation memory op = buildOp(address(account), viaUserOp(executeCall));
        op.signature = abi.encodePacked(address(mv), hex"beef");
        assertTrue(handleOk(op));
        assertEq(target.value(), 9);
        assertEq(mv.guardCalls(), 1);
        assertEq(mv.lastGuardSignature(), hex"beef", "prefix not stripped for guard");
        assertEq(mv.lastGuardCall(), executeCall);
    }

    function test_executeUserOp_guardRevert_failsOp() public {
        _install(1, address(mv));
        mv.setRevertGuard(true);
        PackedUserOperation memory op =
            buildOp(address(account), viaUserOp(singleExec(address(target), 0, abi.encodeCall(target.setValue, (9)))));
        op.signature = abi.encodePacked(address(mv));
        assertFalse(handleOk(op));
        assertEq(target.value(), 0);
    }

    function test_executeUserOp_validatorUninstalledBeforeExecution_reverts() public {
        _install(1, address(mv));
        PackedUserOperation memory op =
            buildOp(address(account), viaUserOp(singleExec(address(target), 0, abi.encodeCall(target.setValue, (9)))));
        op.signature = abi.encodePacked(address(mv));
        PackedUserOperation memory uninstall = ownerOp(abi.encodeCall(account.uninstallModule, (1, address(mv), "")));
        // Owner uninstall validated first (nonce 0), then session op (nonce 1): both validate, uninstall executes first.
        op.nonce = 1;
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        ops[0] = uninstall;
        ops[1] = op;
        vm.prank(bundler, bundler);
        ep.handleOps(ops, bundler);
        assertEq(target.value(), 0, "op ran with an uninstalled validator");
    }

    function test_executeUserOp_onlyEntryPoint_andPaused_andMalformed() public {
        OzOp memory op;
        op.callData = viaUserOp(singleExec(address(target), 0, ""));
        op.signature = abi.encodePacked(address(passkey));
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.executeUserOp(op, bytes32(0));
        op.callData = viaUserOp(hex"deadbeef");
        _asEP();
        vm.expectRevert(IAgentAccount.InvalidExecuteCall.selector);
        account.executeUserOp(op, bytes32(0));
        _asEP();
        account.setPaused(true);
        _asEP();
        vm.expectRevert(IAgentAccount.AccountPaused.selector);
        account.executeUserOp(op, bytes32(0));
    }

    function test_executeUserOp_unknownValidator_reverts() public {
        OzOp memory op;
        op.callData = viaUserOp(singleExec(address(target), 0, ""));
        op.signature = abi.encodePacked(address(mv));
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.ValidatorNotInstalled.selector, address(mv)));
        account.executeUserOp(op, bytes32(0));
    }

    function test_validateUserOp_nonOwnerValidator_cannotCallAdmin() public {
        _install(1, address(mv));
        bytes memory sig = abi.encodePacked(address(mv));
        bytes[] memory adminCalls = new bytes[](5);
        adminCalls[0] = abi.encodeCall(account.installModule, (1, address(0x1), ""));
        adminCalls[1] = abi.encodeCall(account.uninstallModule, (1, address(passkey), ""));
        adminCalls[2] = abi.encodeCall(account.setPaused, (false));
        adminCalls[3] = abi.encodeCall(account.configureModule, (address(passkey), ""));
        adminCalls[4] = abi.encodeCall(account.upgradeToAndCall, (address(0x1), ""));
        for (uint256 i; i < adminCalls.length; ++i) {
            assertEq(_validate(adminCalls[i], sig), 1, "admin call allowed for non-owner validator");
        }
    }

    function test_validateUserOp_unknownSelector_orShortCallData_fails() public {
        _install(1, address(mv));
        bytes memory sig = abi.encodePacked(address(mv));
        assertEq(_validate(hex"deadbeef", sig), 1);
        assertEq(_validate(hex"00", sig), 1);
        assertEq(_validate(abi.encodeCall(account.executeFromExecutor, (MODE_SINGLE, "")), sig), 1);
    }

    function test_validateUserOp_paysPrefund() public {
        uint256 before = address(ep).balance;
        _asEP();
        account.validateUserOp(_ozOp(singleExec(address(target), 0, ""), hex""), bytes32(0), 0.1 ether);
        assertEq(address(ep).balance, before + 0.1 ether);
    }

    function test_validateUserOp_whilePaused() public {
        _install(1, address(mv));
        _asEP();
        account.setPaused(true);
        // non-owner: nothing validates, not even execute
        assertEq(_validate(singleExec(address(target), 0, ""), abi.encodePacked(address(mv))), 1);
        // owner: execute is blocked while paused ...
        uint256 key = OWNER_KEY;
        bytes32 h = keccak256("h");
        bytes memory ownerSig = abi.encodePacked(address(passkey), webauthnSign(key, h, FLAGS_UP_UV));
        assertEq(_validate(singleExec(address(target), 0, ""), ownerSig), 1);
        // ... but admin (unpause) validates
        assertEq(_validate(abi.encodeCall(account.setPaused, (false)), ownerSig), 0);
    }

    // ------------------------------------------------------------------ execute

    function test_execute_single() public {
        _asEP();
        account.execute(MODE_SINGLE, _exec(address(target), 1 ether, abi.encodeCall(target.setValue, (7))));
        assertEq(target.value(), 7);
        assertEq(target.lastCaller(), address(account));
        assertEq(address(target).balance, 1 ether);
    }

    function test_execute_batch() public {
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(target), 0, abi.encodeCall(target.setValue, (1)));
        b[1] = Execution(address(usdc), 0, abi.encodeCall(usdc.approve, (address(target), 5)));
        _asEP();
        account.execute(MODE_BATCH, abi.encode(b));
        assertEq(target.value(), 1);
        assertEq(usdc.allowance(address(account), address(target)), 5);
    }

    function test_execute_defaultMode_bubblesRevert() public {
        _asEP();
        vm.expectRevert(MockTarget.Boom.selector);
        account.execute(MODE_SINGLE, _exec(address(target), 0, abi.encodeCall(target.boom, ())));
    }

    function test_execute_tryMode_emitsAndContinues() public {
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(target), 0, abi.encodeCall(target.boom, ()));
        b[1] = Execution(address(target), 0, abi.encodeCall(target.setValue, (9)));
        vm.expectEmit(false, false, false, true, address(account));
        emit ERC7579Utils.ERC7579TryExecuteFail(0, abi.encodeWithSelector(MockTarget.Boom.selector));
        _asEP();
        account.execute(MODE_TRY_BATCH, abi.encode(b));
        assertEq(target.value(), 9);
    }

    function test_execute_onlyEntryPoint() public {
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.execute(MODE_SINGLE, _exec(address(target), 0, ""));
    }

    function test_execute_unsupportedModes_revert() public {
        bytes32[4] memory bad = [
            MODE_DELEGATECALL,
            bytes32(uint256(0xfe) << 248), // staticcall
            bytes32(uint256(0x02) << 240), // unknown exec type
            bytes32(uint256(0xdeadbeef) << 176) // non-zero mode selector
        ];
        for (uint256 i; i < bad.length; ++i) {
            _asEP();
            vm.expectRevert(abi.encodeWithSelector(IAgentAccount.UnsupportedExecutionMode.selector, bad[i]));
            account.execute(bad[i], _exec(address(target), 0, ""));
        }
    }

    function test_execute_forbiddenTargets_revert() public {
        _install(1, address(mv));
        _install(2, address(mx));
        _install(4, address(mh));
        address[6] memory forbidden =
            [address(account), address(0), address(passkey), address(mv), address(mx), address(mh)];
        for (uint256 i; i < forbidden.length; ++i) {
            _asEP();
            vm.expectRevert(abi.encodeWithSelector(IAgentAccount.ForbiddenExecutionTarget.selector, forbidden[i]));
            account.execute(MODE_SINGLE, _exec(forbidden[i], 0, abi.encodeCall(account.setPaused, (false))));
        }
        // also inside a batch
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(target), 0, abi.encodeCall(target.setValue, (1)));
        b[1] = Execution(address(account), 0, abi.encodeCall(account.setPaused, (false)));
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.ForbiddenExecutionTarget.selector, address(account)));
        account.execute(MODE_BATCH, abi.encode(b));
    }

    function test_execute_whilePaused_reverts() public {
        _asEP();
        account.setPaused(true);
        _asEP();
        vm.expectRevert(IAgentAccount.AccountPaused.selector);
        account.execute(MODE_SINGLE, _exec(address(target), 0, ""));
    }

    function test_execute_malformedBatch_reverts() public {
        _asEP();
        vm.expectRevert(ERC7579Utils.ERC7579DecodingError.selector);
        account.execute(MODE_BATCH, hex"00");
    }

    // ------------------------------------------------------------------ executeFromExecutor

    function test_executeFromExecutor_onlyInstalled() public {
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.NotInstalledExecutor.selector, address(mx)));
        mx.exec(address(account), MODE_SINGLE, _exec(address(target), 0, ""));
    }

    function test_executeFromExecutor_unauthorizedCaller_neverTouchesHook() public {
        _install(4, address(mh));
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.NotInstalledExecutor.selector, address(this)));
        account.executeFromExecutor(MODE_SINGLE, _exec(address(target), 0, ""));
        assertEq(mh.preCount(), 0, "hook preCheck ran for an unauthorized caller");
    }

    function test_executeFromExecutor_returnsData() public {
        _install(2, address(mx));
        bytes[] memory ret =
            mx.exec(address(account), MODE_SINGLE, _exec(address(target), 0, abi.encodeCall(target.setValue, (21))));
        assertEq(abi.decode(ret[0], (uint256)), 42);
    }

    function test_executeFromExecutor_cannotReachAdmin_orWhilePaused() public {
        _install(2, address(mx));
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.ForbiddenExecutionTarget.selector, address(account)));
        mx.exec(address(account), MODE_SINGLE, _exec(address(account), 0, abi.encodeCall(account.setPaused, (false))));
        _asEP();
        account.setPaused(true);
        vm.expectRevert(IAgentAccount.AccountPaused.selector);
        mx.exec(address(account), MODE_SINGLE, _exec(address(target), 0, ""));
    }

    // ------------------------------------------------------------------ module management

    function test_installModule_allTypes_andEvents() public {
        vm.expectEmit(false, false, false, true, address(account));
        emit IERC7579ModuleConfig.ModuleInstalled(1, address(mv));
        _install(1, address(mv));
        _install(2, address(mx));
        _install(4, address(mh));
        assertTrue(account.isModuleInstalled(1, address(mv), ""));
        assertTrue(account.isModuleInstalled(2, address(mx), ""));
        assertTrue(account.isModuleInstalled(4, address(mh), ""));
        assertEq(account.hook(), address(mh));
        assertEq(account.executors().length, 1);
        assertTrue(mv.installed(address(account)));
        assertFalse(account.isModuleInstalled(3, address(mv), ""));
        assertFalse(account.isModuleInstalled(4, address(0), ""));
    }

    function test_installModule_errors() public {
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579UnsupportedModuleType.selector, 3));
        account.installModule(3, address(mv), "");

        MockWrongTypeModule wrong = new MockWrongTypeModule();
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579MismatchedModuleTypeId.selector, 1, address(wrong)));
        account.installModule(1, address(wrong), "");

        _install(1, address(mv));
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579AlreadyInstalledModule.selector, 1, address(mv)));
        account.installModule(1, address(mv), "");

        _install(2, address(mx));
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579AlreadyInstalledModule.selector, 2, address(mx)));
        account.installModule(2, address(mx), "");

        _install(4, address(mh));
        MockHook second = new MockHook();
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(IAgentAccount.HookAlreadyInstalled.selector, address(mh)));
        account.installModule(4, address(second), "");

        MockValidator another = new MockValidator();
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.installModule(1, address(another), "");
    }

    function test_uninstallModule_allTypes() public {
        _install(1, address(mv));
        _install(2, address(mx));
        _install(4, address(mh));
        vm.expectEmit(false, false, false, true, address(account));
        emit IERC7579ModuleConfig.ModuleUninstalled(1, address(mv));
        _asEP();
        account.uninstallModule(1, address(mv), "");
        _asEP();
        account.uninstallModule(2, address(mx), "");
        _asEP();
        account.uninstallModule(4, address(mh), "");
        assertFalse(account.isModuleInstalled(1, address(mv), ""));
        assertFalse(account.isModuleInstalled(2, address(mx), ""));
        assertEq(account.hook(), address(0));
        assertFalse(mv.installed(address(account)));
    }

    function test_uninstallModule_errors() public {
        _asEP();
        vm.expectRevert(IAgentAccount.CannotUninstallOwnerValidator.selector);
        account.uninstallModule(1, address(passkey), "");

        uint256[3] memory types = [uint256(1), 2, 4];
        for (uint256 i; i < 3; ++i) {
            _asEP();
            vm.expectRevert(
                abi.encodeWithSelector(ERC7579Utils.ERC7579UninstalledModule.selector, types[i], address(mv))
            );
            account.uninstallModule(types[i], address(mv), "");
        }
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579UninstalledModule.selector, 4, address(0)));
        account.uninstallModule(4, address(0), "");
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579UnsupportedModuleType.selector, 3));
        account.uninstallModule(3, address(mv), "");

        // ERC-7579: MUST revert if deinit fails
        _install(1, address(mv));
        mv.setRevertOnUninstall(true);
        _asEP();
        vm.expectRevert("MockValidator: uninstall blocked");
        account.uninstallModule(1, address(mv), "");

        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.uninstallModule(1, address(mv), "");
    }

    // ------------------------------------------------------------------ hook

    function test_hook_wrapsExecute_withCallerAndValue() public {
        _install(4, address(mh));
        vm.deal(address(ep), 1 ether);
        vm.prank(address(ep));
        account.execute{value: 0.5 ether}(MODE_SINGLE, _exec(address(target), 0, abi.encodeCall(target.setValue, (3))));
        (address sender, uint256 value, bytes4 sel) = mh.pres(0);
        assertEq(sender, address(ep));
        assertEq(value, 0.5 ether);
        assertEq(sel, IERC7579Execution.execute.selector);
        assertEq(mh.posts(), 1);
    }

    function test_hook_wrapsExecutorInstallAndConfigure() public {
        _install(4, address(mh));
        _install(2, address(mx)); // pre/post #1
        mx.exec(address(account), MODE_SINGLE, _exec(address(target), 0, abi.encodeCall(target.setValue, (1)))); // #2
        _asEP();
        account.configureModule(address(mx), abi.encodeCall(mx.isModuleType, (2))); // #3
        assertEq(mh.preCount(), 3);
        assertEq(mh.posts(), 3);
        (address sender,, bytes4 sel) = mh.pres(1);
        assertEq(sender, address(mx));
        assertEq(sel, IERC7579Execution.executeFromExecutor.selector);
    }

    function test_revertingHook_blocksExecution_butNotKillSwitchOrRemoval() public {
        _install(4, address(mh));
        mh.setRevert(true);
        _asEP();
        vm.expectRevert("MockHook: blocked");
        account.execute(MODE_SINGLE, _exec(address(target), 0, ""));
        // kill switch still works
        _asEP();
        account.setPaused(true);
        assertTrue(account.isPaused());
        // owner can still remove the faulty hook
        _asEP();
        account.uninstallModule(4, address(mh), "");
        assertEq(account.hook(), address(0));
    }

    function test_installingHook_doesNotPostCheckWithoutPreCheck() public {
        _install(4, address(mh)); // would revert in postCheck (hookData mismatch) if called
        assertEq(mh.posts(), 0);
    }

    // ------------------------------------------------------------------ admin: pause / configureModule / upgrade

    function test_setPaused_emits_andOnlyEntryPoint() public {
        vm.expectEmit(false, false, false, true, address(account));
        emit IAgentAccount.PausedSet(true);
        _asEP();
        account.setPaused(true);
        assertTrue(account.isPaused());
        _asEP();
        account.setPaused(false);
        assertFalse(account.isPaused());
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.setPaused(true);
    }

    function test_configureModule() public {
        (uint256 nx,) = vm.publicKeyP256(0xB0B);
        _asEP();
        vm.expectEmit(true, true, false, false, address(account));
        emit IAgentAccount.ModuleConfigured(address(passkey), passkey.rotatePasskey.selector);
        account.configureModule(address(passkey), abi.encodeCall(passkey.rotatePasskey, (initDataFor(0xB0B, true))));
        assertEq(passkey.passkeyOf(address(account)).x, bytes32(nx));
    }

    function test_configureModule_worksWhilePaused() public {
        _asEP();
        account.setPaused(true);
        _asEP();
        account.configureModule(address(passkey), abi.encodeCall(passkey.rotatePasskey, (initDataFor(0xB0B, true))));
    }

    function test_configureModule_errors() public {
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579UninstalledModule.selector, 0, address(target)));
        account.configureModule(address(target), "");
        _asEP();
        vm.expectRevert(abi.encodeWithSelector(ERC7579Utils.ERC7579UninstalledModule.selector, 0, address(0)));
        account.configureModule(address(0), "");
        _install(1, address(mv));
        mv.setRevertOnUninstall(true);
        _asEP();
        vm.expectRevert("MockValidator: uninstall blocked");
        account.configureModule(address(mv), abi.encodeCall(mv.onUninstall, ("")));
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.configureModule(address(mv), "");
    }

    function test_upgrade_onlyEntryPoint() public {
        AgentAccount newImpl = new AgentAccount(IEntryPoint(address(ep)), address(recovery));
        vm.expectRevert(IAgentAccount.NotEntryPoint.selector);
        account.upgradeToAndCall(address(newImpl), "");
        _asEP();
        account.upgradeToAndCall(address(newImpl), "");
        bytes32 implSlot = 0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;
        assertEq(address(uint160(uint256(vm.load(address(account), implSlot)))), address(newImpl));
        assertEq(account.ownerValidator(), address(passkey), "storage lost on upgrade");
    }

    // ------------------------------------------------------------------ ERC-1271

    function test_isValidSignature_passkey_replaySafe() public view {
        bytes32 h = keccak256("x402 authorization digest");
        bytes memory sig = abi.encodePacked(
            address(passkey), webauthnSign(OWNER_KEY, passkey.replaySafeHash(address(account), h), FLAGS_UP_UV)
        );
        assertEq(account.isValidSignature(h, sig), IERC1271.isValidSignature.selector);
        assertEq(account.isValidSignature(keccak256("other"), sig), bytes4(0xffffffff));
    }

    function test_isValidSignature_invalidCases() public {
        assertEq(account.isValidSignature(bytes32(0), hex"01"), bytes4(0xffffffff));
        assertEq(account.isValidSignature(bytes32(0), abi.encodePacked(address(mv))), bytes4(0xffffffff));
        _install(1, address(mv));
        assertEq(
            account.isValidSignature(bytes32(0), abi.encodePacked(address(mv))), IERC1271.isValidSignature.selector
        );
        mv.set1271(0x12345678, false);
        assertEq(account.isValidSignature(bytes32(0), abi.encodePacked(address(mv))), bytes4(0xffffffff));
        mv.set1271(0x1626ba7e, true);
        assertEq(account.isValidSignature(bytes32(0), abi.encodePacked(address(mv))), bytes4(0xffffffff));
    }

    function test_isValidSignature_failsWhilePaused() public {
        _install(1, address(mv));
        assertEq(
            account.isValidSignature(bytes32(0), abi.encodePacked(address(mv))), IERC1271.isValidSignature.selector
        );
        _asEP();
        account.setPaused(true);
        assertEq(account.isValidSignature(bytes32(0), abi.encodePacked(address(mv))), bytes4(0xffffffff));
        bytes32 h = keccak256("m");
        bytes memory ownerSig = abi.encodePacked(
            address(passkey), webauthnSign(OWNER_KEY, passkey.replaySafeHash(address(account), h), FLAGS_UP_UV)
        );
        assertEq(account.isValidSignature(h, ownerSig), bytes4(0xffffffff), "owner 1271 must also fail while paused");
    }

    // ------------------------------------------------------------------ config / introspection

    function test_supportsExecutionMode_exactSet() public view {
        assertTrue(account.supportsExecutionMode(MODE_SINGLE));
        assertTrue(account.supportsExecutionMode(MODE_BATCH));
        assertTrue(account.supportsExecutionMode(MODE_TRY_SINGLE));
        assertTrue(account.supportsExecutionMode(MODE_TRY_BATCH));
        assertFalse(account.supportsExecutionMode(MODE_DELEGATECALL));
        assertFalse(account.supportsExecutionMode(bytes32(uint256(1)))); // non-zero payload
        assertFalse(account.supportsExecutionMode(bytes32(uint256(1) << 216))); // non-zero unused bytes
    }

    function test_supportsModule() public view {
        assertTrue(account.supportsModule(1));
        assertTrue(account.supportsModule(2));
        assertFalse(account.supportsModule(3));
        assertTrue(account.supportsModule(4));
        assertFalse(account.supportsModule(0));
        assertFalse(account.supportsModule(5));
    }

    function test_supportsInterface_andAccountId() public view {
        assertTrue(account.supportsInterface(type(IERC165).interfaceId));
        assertTrue(account.supportsInterface(type(IERC1271).interfaceId));
        assertTrue(account.supportsInterface(type(IAccount).interfaceId));
        assertTrue(account.supportsInterface(type(IERC7579Execution).interfaceId));
        assertTrue(account.supportsInterface(type(IERC7579AccountConfig).interfaceId));
        assertTrue(account.supportsInterface(type(IERC7579ModuleConfig).interfaceId));
        assertFalse(account.supportsInterface(0xffffffff));
        assertEq(account.accountId(), "agentrail.agentaccount.0.3.0");
    }

    function test_receiveEther() public {
        (bool ok,) = address(account).call{value: 1 wei}("");
        assertTrue(ok);
    }
}

/// @dev Minimal ERC-1967 proxy without init call, to test initialize() argument validation.
contract ProxyHarness {
    constructor(address impl) {
        assembly {
            sstore(0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc, impl)
        }
    }

    fallback() external payable {
        assembly {
            let impl := sload(0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc)
            calldatacopy(0, 0, calldatasize())
            let ok := delegatecall(gas(), impl, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            switch ok
            case 0 { revert(0, returndatasize()) }
            default { return(0, returndatasize()) }
        }
    }

    receive() external payable {}
}
