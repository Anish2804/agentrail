// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {PasskeyValidator} from "../../src/modules/PasskeyValidator.sol";
import {RecoveryExecutor} from "../../src/modules/RecoveryExecutor.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {Base64} from "@openzeppelin/contracts/utils/Base64.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {IEntryPoint as IEntryPointV07} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {Test, Vm} from "forge-std/Test.sol";

/// @notice Shared fixture: real EntryPoint v0.7 (compiled from the pinned eth-infinitism source), the
///         factory, the passkey validator, MockUSDC, and one passkey-owned AgentAccount.
abstract contract AgentRailTest is Test {
    uint256 internal constant P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551;
    bytes1 internal constant FLAGS_UP_UV = 0x05;
    bytes1 internal constant FLAGS_UP = 0x01;

    bytes32 internal constant MODE_SINGLE = bytes32(0);
    bytes32 internal constant MODE_BATCH = bytes32(uint256(0x01) << 248);
    bytes32 internal constant MODE_TRY_SINGLE = bytes32(uint256(0x01) << 240);
    bytes32 internal constant MODE_TRY_BATCH = bytes32((uint256(0x01) << 248) | (uint256(0x01) << 240));
    bytes32 internal constant MODE_DELEGATECALL = bytes32(uint256(0xff) << 248);

    uint256 internal constant OWNER_KEY = 0xA11CE0FA9E5;
    uint256 internal constant USDC_1 = 1e6;

    EntryPoint internal ep;
    PasskeyValidator internal passkey;
    RecoveryExecutor internal recovery;
    AgentAccountFactory internal factory;
    MockUSDC internal usdc;
    AgentAccount internal account;

    bytes32 internal ownerX;
    bytes32 internal ownerY;
    address payable internal bundler;

    function setUp() public virtual {
        ep = new EntryPoint();
        passkey = new PasskeyValidator();
        recovery = new RecoveryExecutor();
        factory = new AgentAccountFactory(IEntryPoint(address(ep)), address(passkey), address(recovery), address(this));
        usdc = new MockUSDC(address(this));
        bundler = payable(makeAddr("bundler"));
        (uint256 x, uint256 y) = vm.publicKeyP256(OWNER_KEY);
        (ownerX, ownerY) = (bytes32(x), bytes32(y));
        account = factory.createAccount(ownerInitData(), 0);
        vm.deal(address(account), 10 ether);
        vm.label(address(account), "AgentAccount");
        vm.label(address(ep), "EntryPoint");
        vm.label(address(passkey), "PasskeyValidator");
    }

    // ------------------------------------------------------------------ passkey helpers

    function ownerInitData() internal view returns (bytes memory) {
        return abi.encode(ownerX, ownerY, true, bytes("credential-1"));
    }

    function initDataFor(uint256 key, bool requireUV) internal view returns (bytes memory) {
        (uint256 x, uint256 y) = vm.publicKeyP256(key);
        return abi.encode(bytes32(x), bytes32(y), requireUV, bytes("cred"));
    }

    /// @dev Build a WebAuthn assertion exactly as a browser would for `challenge` (32 bytes), signed with `key`.
    function webauthnSign(uint256 key, bytes32 challenge, bytes1 flags) internal pure returns (bytes memory) {
        string memory clientDataJSON = string.concat(
            '{"type":"webauthn.get","challenge":"',
            Base64.encodeURL(abi.encodePacked(challenge)),
            '","origin":"https://console.agentrail.dev","crossOrigin":false}'
        );
        bytes memory authData = abi.encodePacked(sha256("console.agentrail.dev"), flags, uint32(7));
        bytes32 digest = sha256(abi.encodePacked(authData, sha256(bytes(clientDataJSON))));
        (bytes32 r, bytes32 s) = vm.signP256(key, digest);
        if (uint256(s) > P256_N / 2) s = bytes32(P256_N - uint256(s));
        // Flat tuple layout expected by OZ WebAuthn.tryDecodeAuth (not abi.encode(struct)).
        return abi.encode(r, s, uint256(23), uint256(1), authData, clientDataJSON);
    }

    // ------------------------------------------------------------------ UserOp helpers

    function buildOp(address sender, bytes memory callData) internal view returns (PackedUserOperation memory op) {
        op.sender = sender;
        op.nonce = ep.getNonce(sender, 0);
        op.callData = callData;
        op.accountGasLimits = bytes32((uint256(2_000_000) << 128) | uint256(1_000_000));
        op.preVerificationGas = 100_000;
        op.gasFees = bytes32((uint256(1 gwei) << 128) | uint256(1 gwei));
    }

    function signWithPasskey(PackedUserOperation memory op, uint256 key)
        internal
        view
        returns (PackedUserOperation memory)
    {
        op.signature = abi.encodePacked(address(passkey), webauthnSign(key, ep.getUserOpHash(op), FLAGS_UP_UV));
        return op;
    }

    function ownerOp(bytes memory callData) internal view returns (PackedUserOperation memory) {
        return signWithPasskey(buildOp(address(account), callData), OWNER_KEY);
    }

    function handle(PackedUserOperation memory op) internal {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.prank(bundler, bundler);
        ep.handleOps(ops, bundler);
    }

    /// @dev Expect handleOps to revert with EntryPoint FailedOp(0, reason).
    function expectFailedOp(string memory reason) internal {
        vm.expectRevert(abi.encodeWithSelector(IEntryPointV07.FailedOp.selector, 0, reason));
    }

    /// @dev Returns `success` of the last UserOperationEvent in recorded logs.
    function lastOpSucceeded(Vm.Log[] memory logs) internal pure returns (bool found, bool success) {
        bytes32 topic = keccak256("UserOperationEvent(bytes32,address,address,uint256,bool,uint256,uint256)");
        for (uint256 i = logs.length; i > 0; --i) {
            if (logs[i - 1].topics[0] == topic) {
                (, success,,) = abi.decode(logs[i - 1].data, (uint256, bool, uint256, uint256));
                return (true, success);
            }
        }
    }

    /// @dev Submits one op and returns the `success` flag of its UserOperationEvent (fails if none was emitted).
    function handleOk(PackedUserOperation memory op) internal returns (bool success) {
        vm.recordLogs();
        handle(op);
        bool found;
        (found, success) = lastOpSucceeded(vm.getRecordedLogs());
        require(found, "no UserOperationEvent");
    }

    function singleExec(address target, uint256 value, bytes memory data) internal pure returns (bytes memory) {
        return abi.encodeCall(AgentAccount.execute, (MODE_SINGLE, abi.encodePacked(target, value, data)));
    }

    /// @dev Wraps an `execute(...)` call for EntryPoint v0.7's executeUserOp path (required for non-owner validators).
    function viaUserOp(bytes memory executeCall) internal pure returns (bytes memory) {
        return abi.encodePacked(AgentAccount.executeUserOp.selector, executeCall);
    }

    function usdcTransferCall(address to, uint256 amount) internal view returns (bytes memory) {
        return singleExec(address(usdc), 0, abi.encodeCall(usdc.transfer, (to, amount)));
    }
}
