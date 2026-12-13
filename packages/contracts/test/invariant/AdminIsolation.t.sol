// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {MockTarget, MockValidator} from "../mocks/MockModules.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Test} from "forge-std/Test.sol";

/// @dev Drives the account through the real EntryPoint with UserOps validated by a NON-owner validator
///      (a stand-in for a compromised agent key that always "signs" successfully). It tries every admin
///      path: direct admin selectors, executions targeting the account / address(0) / modules, batches.
contract AttackerHandler is Test {
    EntryPoint internal immutable ep;
    AgentAccount internal immutable account;
    address internal immutable attackerValidator;
    address internal immutable passkey;
    MockTarget internal immutable target;
    address payable internal immutable bundler;

    uint256 public attempts;
    uint256 public included;

    constructor(EntryPoint ep_, AgentAccount account_, address mv_, address passkey_, MockTarget target_) {
        ep = ep_;
        account = account_;
        attackerValidator = mv_;
        passkey = passkey_;
        target = target_;
        bundler = payable(address(0xB0B0));
    }

    function _send(bytes memory callData) internal {
        PackedUserOperation memory op;
        op.sender = address(account);
        op.nonce = ep.getNonce(address(account), 0);
        op.callData = callData;
        op.accountGasLimits = bytes32((uint256(500_000) << 128) | uint256(500_000));
        op.preVerificationGas = 50_000;
        op.gasFees = bytes32((uint256(1) << 128) | uint256(1));
        op.signature = abi.encodePacked(attackerValidator);
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        attempts++;
        vm.prank(bundler, bundler);
        try ep.handleOps(ops, bundler) {
            included++;
        } catch {}
    }

    function _adminCall(uint8 which, address module) internal view returns (bytes memory) {
        which = which % 6;
        if (which == 0) return abi.encodeCall(account.installModule, (1, module, ""));
        if (which == 1) return abi.encodeCall(account.uninstallModule, (1, passkey, ""));
        if (which == 2) return abi.encodeCall(account.setPaused, (true));
        if (which == 3) {
            return
                abi.encodeCall(account.configureModule, (passkey, abi.encodeWithSignature("rotatePasskey(bytes)", "")));
        }
        if (which == 4) return abi.encodeCall(account.upgradeToAndCall, (address(target), ""));
        return abi.encodeCall(account.uninstallModule, (1, attackerValidator, ""));
    }

    /// @dev Non-owner validators may only use the executeUserOp path (ADR-026).
    function _wrap(bytes memory executeCall) internal view returns (bytes memory) {
        return abi.encodePacked(account.executeUserOp.selector, executeCall);
    }

    function directAdmin(uint8 which, address module) external {
        _send(_adminCall(which, module));
    }

    function adminViaExecute(uint8 which, uint8 targetSel, address module) external {
        address[4] memory targets = [address(account), address(0), passkey, attackerValidator];
        bytes memory inner = _adminCall(which, module);
        _send(
            _wrap(
                abi.encodeCall(
                    account.execute, (bytes32(0), abi.encodePacked(targets[targetSel % 4], uint256(0), inner))
                )
            )
        );
    }

    function adminViaBatch(uint8 which, address module) external {
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(target), 0, abi.encodeCall(target.setValue, (1)));
        b[1] = Execution(address(account), 0, _adminCall(which, module));
        _send(_wrap(abi.encodeCall(account.execute, (bytes32(uint256(0x01) << 248), abi.encode(b)))));
    }

    function legitimateCall(uint256 v) external {
        _send(
            _wrap(
                abi.encodeCall(
                    account.execute,
                    (bytes32(0), abi.encodePacked(address(target), uint256(0), abi.encodeCall(target.setValue, (v))))
                )
            )
        );
    }
}

/// Invariant: only the owner validator can install/uninstall modules, change pause state, configure modules
/// or upgrade. A non-owner validator (e.g. a compromised session key) can never change any of them.
contract AdminIsolationInvariant is AgentRailTest {
    AttackerHandler internal handler;
    MockValidator internal mv;
    MockTarget internal target;
    bytes32 internal constant IMPL_SLOT = 0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;
    bytes32 internal implBefore;
    bytes32 internal passkeyXBefore;

    function setUp() public override {
        super.setUp();
        mv = new MockValidator();
        target = new MockTarget();
        vm.prank(address(ep));
        account.installModule(1, address(mv), "");
        handler = new AttackerHandler(ep, account, address(mv), address(passkey), target);
        implBefore = vm.load(address(account), IMPL_SLOT);
        passkeyXBefore = passkey.passkeyOf(address(account)).x;
        targetContract(address(handler));
    }

    /// Guards against a vacuous pass: attacks were attempted and legitimate ops were actually included.
    function afterInvariant() external view {
        assertGt(handler.attempts(), 0, "no attempts");
        assertGt(handler.included(), 0, "no op ever included: handler is not exercising the EntryPoint");
    }

    function invariant_modulesUnchanged() public view {
        address[] memory vals = account.validators();
        assertEq(vals.length, 2);
        assertTrue(account.isModuleInstalled(1, address(passkey), ""));
        assertTrue(account.isModuleInstalled(1, address(mv), ""));
        assertEq(account.executors().length, 0);
        assertEq(account.hook(), address(0));
    }

    function invariant_notPaused_noUpgrade_ownerKeyIntact() public view {
        assertFalse(account.isPaused());
        assertEq(vm.load(address(account), IMPL_SLOT), implBefore);
        assertEq(account.ownerValidator(), address(passkey));
        assertEq(passkey.passkeyOf(address(account)).x, passkeyXBefore);
    }
}
