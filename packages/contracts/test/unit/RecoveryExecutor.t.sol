// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {IAgentAccount, IRecoverableAccount} from "../../src/interfaces/IAgentAccount.sol";
import {RecoveryExecutor} from "../../src/modules/RecoveryExecutor.sol";
import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {IERC7579ModuleConfig} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @dev A guardian that is a contract (ERC-1271): approves only the digest it was told to.
contract ContractGuardian {
    bytes32 public approved;

    function approve(bytes32 digest) external {
        approved = digest;
    }

    function isValidSignature(bytes32 digest, bytes calldata) external view returns (bytes4) {
        return digest == approved ? this.isValidSignature.selector : bytes4(0xffffffff);
    }
}

/// @notice Owner recovery through the real EntryPoint, account, passkey validator, session keys and spending cap.
contract RecoveryExecutorTest is GuardrailsTest {
    uint256 internal constant NEW_OWNER_KEY = 0xB0B;
    uint32 internal constant DELAY = 2 days;

    uint256[] internal keys; // guardian keys, sorted by address
    address[] internal guardians;

    function setUp() public virtual override {
        super.setUp();
        keys = [uint256(0x6A1), 0x6A2, 0x6A3];
        for (uint256 i; i < keys.length; ++i) {
            for (uint256 j = i + 1; j < keys.length; ++j) {
                if (vm.addr(keys[j]) < vm.addr(keys[i])) (keys[i], keys[j]) = (keys[j], keys[i]);
            }
        }
        for (uint256 i; i < keys.length; ++i) {
            guardians.push(vm.addr(keys[i]));
        }
        assertTrue(handleOk(ownerOp(install(guardians, 2, DELAY))));
    }

    // ------------------------------------------------------------------ helpers

    function install(address[] memory who, uint8 threshold, uint32 delay) internal view returns (bytes memory) {
        return
            abi.encodeCall(
                IERC7579ModuleConfig.installModule, (2, address(recovery), abi.encode(who, threshold, delay))
            );
    }

    function configure(bytes memory data) internal view returns (bytes memory) {
        return abi.encodeCall(IAgentAccount.configureModule, (address(recovery), data));
    }

    function newOwner() internal view returns (bytes memory) {
        return initDataFor(NEW_OWNER_KEY, true);
    }

    function pick(uint256 a, uint256 b) internal view returns (uint256[] memory out) {
        out = new uint256[](2);
        (out[0], out[1]) = (keys[a], keys[b]);
    }

    function sign(bytes32 digest, uint256[] memory with)
        internal
        pure
        returns (address[] memory who, bytes[] memory sigs)
    {
        (who, sigs) = (new address[](with.length), new bytes[](with.length));
        for (uint256 i; i < with.length; ++i) {
            who[i] = vm.addr(with[i]);
            (uint8 v, bytes32 r, bytes32 s) = vm.sign(with[i], digest);
            sigs[i] = abi.encodePacked(r, s, v);
        }
    }

    function deadline() internal view returns (uint256) {
        return vm.getBlockTimestamp() + 1 hours;
    }

    function start(bytes memory data) internal {
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(data), deadline()), pick(0, 2));
        recovery.startRecovery(address(account), data, deadline(), who, sigs);
    }

    function owns(uint256 key) internal view returns (bool) {
        (uint256 x, uint256 y) = vm.publicKeyP256(key);
        return
            passkey.passkeyOf(address(account)).x == bytes32(x) && passkey.passkeyOf(address(account)).y == bytes32(y);
    }

    // ------------------------------------------------------------------ the way through

    function test_recovery_replacesOwnerAndPauses() public {
        start(newOwner());
        assertTrue(owns(OWNER_KEY), "nothing changes before the delay");
        vm.warp(vm.getBlockTimestamp() + DELAY);
        vm.expectEmit(address(account));
        emit IRecoverableAccount.OwnerRecovered(address(recovery));
        vm.prank(makeAddr("anyone"));
        recovery.executeRecovery(address(account), newOwner());

        assertTrue(owns(NEW_OWNER_KEY));
        assertTrue(account.isPaused());
        assertEq(account.ownerValidator(), address(passkey));
        assertEq(recovery.recoveryOf(address(account)).expiresAt, 0);

        // the old passkey is worthless, the new one works
        bytes memory unpause = abi.encodeCall(IAgentAccount.setPaused, (false));
        PackedUserOperation memory old = ownerOp(unpause);
        expectFailedOp("AA24 signature error");
        handle(old);
        assertTrue(handleOk(signWithPasskey(buildOp(address(account), unpause), NEW_OWNER_KEY)));
        assertFalse(account.isPaused());
    }

    function test_recovery_worksWhilePaused_andKeepsMoney() public {
        assertTrue(handleOk(ownerOp(abi.encodeCall(IAgentAccount.setPaused, (true)))));
        uint256 before = usdc.balanceOf(address(account));
        start(newOwner());
        vm.warp(vm.getBlockTimestamp() + DELAY);
        recovery.executeRecovery(address(account), newOwner());
        assertTrue(owns(NEW_OWNER_KEY));
        assertEq(usdc.balanceOf(address(account)), before);
    }

    function test_contractGuardian() public {
        ContractGuardian g = new ContractGuardian();
        address[] memory one = new address[](1);
        one[0] = address(g);
        assertTrue(
            handleOk(ownerOp(configure(abi.encodeCall(recovery.setGuardians, (abi.encode(one, uint8(1), DELAY))))))
        );
        bytes[] memory sigs = new bytes[](1);
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), newOwner(), deadline(), one, sigs);
        g.approve(recovery.recoverDigest(address(account), keccak256(newOwner()), deadline()));
        recovery.startRecovery(address(account), newOwner(), deadline(), one, sigs);
        assertGt(recovery.recoveryOf(address(account)).readyAt, 0);
    }

    // ------------------------------------------------------------------ timing

    function test_execute_onlyInsideItsWindow() public {
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NoRecovery.selector, address(account)));
        recovery.executeRecovery(address(account), newOwner());
        start(newOwner());
        RecoveryExecutor.Recovery memory r = recovery.recoveryOf(address(account));
        assertEq(r.readyAt, vm.getBlockTimestamp() + DELAY);
        assertEq(r.expiresAt, r.readyAt + recovery.EXECUTION_WINDOW());

        vm.warp(r.readyAt - 1);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.RecoveryNotReady.selector, r.readyAt));
        recovery.executeRecovery(address(account), newOwner());

        uint256 snap = vm.snapshotState();
        vm.warp(r.expiresAt);
        recovery.executeRecovery(address(account), newOwner());
        assertTrue(owns(NEW_OWNER_KEY));
        assertTrue(vm.revertToState(snap));

        vm.warp(uint256(r.expiresAt) + 1);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.RecoveryExpired.selector, r.expiresAt));
        recovery.executeRecovery(address(account), newOwner());
        start(initDataFor(0xCAFE, true)); // an expired one can be replaced
        assertEq(recovery.recoveryOf(address(account)).ownerDataHash, keccak256(initDataFor(0xCAFE, true)));
    }

    function test_execute_onlyTheAnnouncedOwner_andOnce() public {
        start(newOwner());
        vm.warp(vm.getBlockTimestamp() + DELAY);
        vm.expectRevert(RecoveryExecutor.WrongOwnerData.selector);
        recovery.executeRecovery(address(account), initDataFor(0xBAD, true));
        recovery.executeRecovery(address(account), newOwner());
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NoRecovery.selector, address(account)));
        recovery.executeRecovery(address(account), newOwner());
    }

    function test_start_refusesASecondWhilePending() public {
        start(newOwner());
        bytes memory other = initDataFor(0xCAFE, true);
        uint64 expiresAt = recovery.recoveryOf(address(account)).expiresAt;
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(other), deadline()), pick(0, 1));
        vm.warp(expiresAt);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.RecoveryPending.selector, expiresAt));
        recovery.startRecovery(address(account), other, type(uint256).max, who, sigs);
    }

    // ------------------------------------------------------------------ stopping it

    function test_ownerCancels_evenWhilePaused_andSignaturesDie() public {
        bytes32 digest = recovery.recoverDigest(address(account), keccak256(newOwner()), type(uint256).max);
        (address[] memory who, bytes[] memory sigs) = sign(digest, pick(0, 1));
        recovery.startRecovery(address(account), newOwner(), type(uint256).max, who, sigs);
        assertTrue(handleOk(ownerOp(abi.encodeCall(IAgentAccount.setPaused, (true)))));
        assertTrue(handleOk(ownerOp(configure(abi.encodeCall(recovery.cancelRecovery, ())))));
        assertEq(recovery.recoveryOf(address(account)).expiresAt, 0);
        vm.warp(vm.getBlockTimestamp() + DELAY);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NoRecovery.selector, address(account)));
        recovery.executeRecovery(address(account), newOwner());
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), newOwner(), type(uint256).max, who, sigs);
    }

    function test_ownerCancels_signaturesNotYetSubmitted() public {
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(newOwner()), type(uint256).max), pick(0, 1));
        assertTrue(handleOk(ownerOp(configure(abi.encodeCall(recovery.cancelRecovery, ())))));
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), newOwner(), type(uint256).max, who, sigs);
    }

    function test_guardiansCancelAWrongKey_andStartAgain() public {
        start(initDataFor(0xBAD, true));
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.cancelDigest(address(account), deadline()), pick(1, 2));
        recovery.cancelByGuardians(address(account), deadline(), who, sigs);
        start(newOwner());
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector); // the old cancellation does not work again
        recovery.cancelByGuardians(address(account), deadline(), who, sigs);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NoRecovery.selector, address(this)));
        recovery.cancelByGuardians(address(this), deadline(), who, sigs);
    }

    function test_setGuardians_cancelsAndReplaces() public {
        start(newOwner());
        address[] memory next = new address[](1);
        next[0] = guardians[1];
        assertTrue(
            handleOk(ownerOp(configure(abi.encodeCall(recovery.setGuardians, (abi.encode(next, uint8(1), DELAY))))))
        );
        assertEq(recovery.recoveryOf(address(account)).expiresAt, 0);
        assertEq(recovery.configOf(address(account)).guardians.length, 1);
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(newOwner()), deadline()), pick(0, 2));
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), newOwner(), deadline(), who, sigs);
    }

    function test_uninstall_removesEverything_nonceStays() public {
        start(newOwner());
        uint256 nonce = recovery.nonceOf(address(account));
        assertTrue(handleOk(ownerOp(abi.encodeCall(IERC7579ModuleConfig.uninstallModule, (2, address(recovery), "")))));
        assertFalse(recovery.isInitialized(address(account)));
        assertGt(recovery.nonceOf(address(account)), nonce);
        vm.warp(vm.getBlockTimestamp() + DELAY);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NoRecovery.selector, address(account)));
        recovery.executeRecovery(address(account), newOwner());
        vm.prank(address(recovery));
        vm.expectRevert(abi.encodeWithSelector(IRecoverableAccount.NotRecoveryModule.selector, address(recovery)));
        account.recoverOwner(newOwner());
    }

    // ------------------------------------------------------------------ signatures

    function test_start_refusesAnyWrongQuorum() public {
        bytes32 digest = recovery.recoverDigest(address(account), keccak256(newOwner()), deadline());
        (address[] memory who, bytes[] memory sigs) = sign(digest, pick(0, 1));

        (address[] memory lone, bytes[] memory loneSig) = (new address[](1), new bytes[](1));
        (lone[0], loneSig[0]) = (who[0], sigs[0]);
        _refused(lone, loneSig); // below the threshold
        _refused(who, loneSig); // lengths differ
        (address[] memory twice, bytes[] memory twiceSig) = sign(digest, pick(0, 0));
        _refused(twice, twiceSig); // one guardian counted twice
        (twice, twiceSig) = sign(digest, pick(1, 0));
        _refused(twice, twiceSig); // wrong order
        (twice, twiceSig) = sign(digest, pick(0, 1));
        twice[1] = guardians[2];
        _refused(twice, twiceSig); // someone else's signature
        uint256[] memory stranger = pick(0, 1);
        stranger[1] = 0x57A;
        (twice, twiceSig) = sign(digest, stranger);
        _refused(twice, twiceSig);

        recovery.startRecovery(address(account), newOwner(), deadline(), who, sigs); // the same data, signed properly
    }

    function _refused(address[] memory who, bytes[] memory sigs) private {
        bytes memory data = newOwner();
        uint256 until = deadline();
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), data, until, who, sigs);
    }

    function test_signatures_areBoundToEverything() public {
        uint256 until = deadline();
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(newOwner()), until), pick(0, 1));
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), initDataFor(0xBAD, true), until, who, sigs); // other owner
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), newOwner(), until + 1, who, sigs); // other deadline
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector); // a cancellation is not a recovery
        recovery.startRecovery(address(account), abi.encode(uint256(1)), until, who, sigs);

        AgentAccount second = factory.createAccount(ownerInitData(), 1); // same owner, same guardians
        PackedUserOperation memory op =
            signWithPasskey(buildOp(address(second), install(guardians, 2, DELAY)), OWNER_KEY);
        vm.deal(address(second), 1 ether);
        assertTrue(handleOk(op));
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(second), newOwner(), until, who, sigs);

        uint256 id = block.chainid;
        vm.chainId(id + 1);
        vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), newOwner(), until, who, sigs);
        vm.chainId(id);
        vm.warp(until + 1);
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.SignatureExpired.selector, until));
        recovery.startRecovery(address(account), newOwner(), until, who, sigs);
    }

    function test_start_refusesAnUnusableKeyAtOnce() public {
        bytes memory bad = abi.encode(bytes32(uint256(1)), bytes32(uint256(1)), true, bytes(""));
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(bad), deadline()), pick(0, 1));
        vm.expectRevert(RecoveryExecutor.WrongOwnerData.selector);
        recovery.startRecovery(address(account), bad, deadline(), who, sigs);
    }

    function test_start_needsAnInstalledModule() public {
        AgentAccount other = factory.createAccount(ownerInitData(), 2);
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(other), keccak256(newOwner()), deadline()), pick(0, 1));
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NotInitialized.selector, address(other)));
        recovery.startRecovery(address(other), newOwner(), deadline(), who, sigs);
    }

    // ------------------------------------------------------------------ who may do what

    function test_account_onlyItsRecoveryModule() public {
        vm.expectRevert(abi.encodeWithSelector(IRecoverableAccount.NotRecoveryModule.selector, address(this)));
        account.recoverOwner(newOwner());
        vm.prank(address(ep));
        vm.expectRevert(abi.encodeWithSelector(IRecoverableAccount.NotRecoveryModule.selector, address(ep)));
        account.recoverOwner(newOwner());

        // another copy of the module, installed by the owner and with its own quorum, still can't do it
        RecoveryExecutor other = new RecoveryExecutor();
        assertTrue(
            handleOk(
                ownerOp(
                    abi.encodeCall(
                        IERC7579ModuleConfig.installModule, (2, address(other), abi.encode(guardians, uint8(2), DELAY))
                    )
                )
            )
        );
        vm.prank(address(other));
        vm.expectRevert(abi.encodeWithSelector(IRecoverableAccount.NotRecoveryModule.selector, address(other)));
        account.recoverOwner(newOwner());
    }

    function test_ownerCannotCallRecoverOwnerDirectly() public {
        PackedUserOperation memory op = ownerOp(abi.encodeCall(account.recoverOwner, (newOwner())));
        expectFailedOp("AA24 signature error");
        handle(op);
    }

    function test_agentKey_cannotTouchRecovery() public {
        bytes[3] memory tries = [
            abi.encodeCall(recovery.cancelRecovery, ()),
            abi.encodeCall(recovery.setGuardians, (abi.encode(guardians, uint8(1), DELAY))),
            abi.encodeCall(recovery.executeRecovery, (address(account), newOwner()))
        ];
        for (uint256 i; i < tries.length; ++i) {
            expectRejected(sessionOp(AGENT_KEY, singleExec(address(recovery), 0, tries[i])), "AA24 signature error");
        }
    }

    function test_moduleConfig_isPerCaller() public {
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NotInitialized.selector, address(this)));
        recovery.cancelRecovery();
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NotInitialized.selector, address(this)));
        recovery.setGuardians(abi.encode(guardians, uint8(1), DELAY));
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.NotInitialized.selector, address(this)));
        recovery.onUninstall("");
        vm.prank(address(account));
        vm.expectRevert(abi.encodeWithSelector(RecoveryExecutor.AlreadyInitialized.selector, address(account)));
        recovery.onInstall(abi.encode(guardians, uint8(1), DELAY));
        assertTrue(recovery.isModuleType(2));
        assertFalse(recovery.isModuleType(1));
    }

    // ------------------------------------------------------------------ configuration

    function test_config_refusesUnsafeValues() public {
        address[] memory none = new address[](0);
        address[] memory many = new address[](17);
        for (uint160 i; i < 17; ++i) {
            many[i] = address(i + 1);
        }
        address[] memory zero = new address[](1);
        address[] memory self = new address[](1);
        self[0] = address(this);
        address[] memory twice = new address[](2);
        (twice[0], twice[1]) = (guardians[0], guardians[0]);
        bytes4 bad = RecoveryExecutor.InvalidGuardians.selector;
        _badConfig(none, 1, DELAY, abi.encodeWithSelector(bad));
        _badConfig(many, 1, DELAY, abi.encodeWithSelector(bad));
        _badConfig(zero, 1, DELAY, abi.encodeWithSelector(bad));
        _badConfig(self, 1, DELAY, abi.encodeWithSelector(bad));
        _badConfig(twice, 1, DELAY, abi.encodeWithSelector(bad));
        _badConfig(guardians, 0, DELAY, abi.encodeWithSelector(RecoveryExecutor.InvalidThreshold.selector, 0));
        _badConfig(guardians, 4, DELAY, abi.encodeWithSelector(RecoveryExecutor.InvalidThreshold.selector, 4));
        _badConfig(guardians, 2, 1 days - 1, abi.encodeWithSelector(RecoveryExecutor.InvalidDelay.selector, 1 days - 1));
        _badConfig(
            guardians, 2, 60 days + 1, abi.encodeWithSelector(RecoveryExecutor.InvalidDelay.selector, 60 days + 1)
        );
        recovery.onInstall(abi.encode(guardians, uint8(3), uint32(1 days))); // the limits themselves are fine
        recovery.setGuardians(abi.encode(guardians, uint8(3), uint32(60 days)));
    }

    function _badConfig(address[] memory who, uint8 threshold, uint32 delay, bytes memory why) private {
        vm.expectRevert(why);
        recovery.onInstall(abi.encode(who, threshold, delay));
    }

    /// Whatever subset signs: a recovery starts exactly when at least `threshold` different guardians did.
    function testFuzz_quorum(uint8 mask, uint8 threshold) public {
        threshold = uint8(bound(threshold, 1, 3));
        vm.prank(address(account));
        recovery.setGuardians(abi.encode(guardians, threshold, DELAY));
        uint256 n;
        for (uint256 i; i < 3; ++i) {
            if (mask >> i & 1 == 1) ++n;
        }
        uint256[] memory with = new uint256[](n);
        uint256 at;
        for (uint256 i; i < 3; ++i) {
            if (mask >> i & 1 == 1) with[at++] = keys[i];
        }
        uint256 until = deadline();
        bytes memory data = newOwner();
        (address[] memory who, bytes[] memory sigs) =
            sign(recovery.recoverDigest(address(account), keccak256(data), until), with);
        if (n < threshold) vm.expectRevert(RecoveryExecutor.InvalidSignatures.selector);
        recovery.startRecovery(address(account), data, until, who, sigs);
        assertEq(recovery.recoveryOf(address(account)).expiresAt != 0, n >= threshold);
    }
}
