// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {PasskeyValidator} from "../../src/modules/PasskeyValidator.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {PackedUserOperation} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {Base64} from "@openzeppelin/contracts/utils/Base64.sol";
import {WebAuthn} from "@openzeppelin/contracts/utils/cryptography/WebAuthn.sol";
import {stdJson} from "forge-std/StdJson.sol";

contract PasskeyValidatorTest is AgentRailTest {
    using stdJson for string;

    PasskeyValidator internal v;
    WebAuthnHarness internal harness;

    function setUp() public override {
        super.setUp();
        v = new PasskeyValidator();
        harness = new WebAuthnHarness();
    }

    // ------------------------------------------------------------------ real browser vectors

    function _browser(string memory name)
        internal
        view
        returns (bytes32 challenge, bytes memory sig, bytes32 x, bytes32 y)
    {
        string memory json = vm.readFile(string.concat(vm.projectRoot(), "/test/vectors/webauthn_browser.json"));
        challenge = json.readBytes32(".challenge");
        x = bytes32(vm.parseUint(json.readString(".x")));
        y = bytes32(vm.parseUint(json.readString(".y")));
        string memory p = string.concat(".", name);
        string memory clientDataJSON = string.concat(
            '{"type":"webauthn.get","challenge":"',
            Base64.encodeURL(abi.encodePacked(challenge)),
            '","origin":"',
            json.readString(string.concat(p, ".origin")),
            '"',
            json.readString(string.concat(p, ".clientDataJSONSuffix")),
            "}"
        );
        sig = abi.encode(
            bytes32(vm.parseUint(json.readString(string.concat(p, ".r")))),
            bytes32(vm.parseUint(json.readString(string.concat(p, ".s")))),
            uint256(23),
            uint256(1),
            json.readBytes(string.concat(p, ".authenticatorData")),
            clientDataJSON
        );
    }

    function test_realSafariAssertion_verifies() public view {
        (bytes32 c, bytes memory sig, bytes32 x, bytes32 y) = _browser("safari");
        assertTrue(v.verifyAssertion(c, sig, x, y, true));
    }

    function test_realChromeAssertion_verifies() public view {
        (bytes32 c, bytes memory sig, bytes32 x, bytes32 y) = _browser("chrome");
        assertTrue(v.verifyAssertion(c, sig, x, y, true));
    }

    function test_realAssertion_wrongChallenge_rejected() public view {
        (bytes32 c, bytes memory sig, bytes32 x, bytes32 y) = _browser("safari");
        assertFalse(v.verifyAssertion(bytes32(uint256(c) ^ 1), sig, x, y, true));
    }

    function test_realAssertion_wrongKey_rejected() public view {
        (bytes32 c, bytes memory sig,, bytes32 y) = _browser("chrome");
        (uint256 ox,) = vm.publicKeyP256(OWNER_KEY);
        assertFalse(v.verifyAssertion(c, sig, bytes32(ox), y, true));
    }

    function test_realAssertion_highS_rejected() public view {
        (bytes32 c, bytes memory sig, bytes32 x, bytes32 y) = _browser("safari");
        (bytes32 r, bytes32 s, uint256 ci, uint256 ti, bytes memory ad, string memory cd) =
            abi.decode(sig, (bytes32, bytes32, uint256, uint256, bytes, string));
        bytes memory malleated = abi.encode(r, bytes32(P256_N - uint256(s)), ci, ti, ad, cd);
        assertFalse(v.verifyAssertion(c, malleated, x, y, true), "malleable high-s accepted");
    }

    // ------------------------------------------------------------------ 100-case fixture (lib path)

    function test_fixture_allCasesVerify_andHighSRejected() public view {
        string memory json = vm.readFile(string.concat(vm.projectRoot(), "/test/vectors/webauthn_fixture_cases.json"));
        uint256 count = json.readUint(".count");
        assertEq(count, 100);
        uint256 highS;
        for (uint256 i; i < count; ++i) {
            string memory p = string.concat(".cases[", vm.toString(i), "]");
            bytes memory challenge = json.readBytes(string.concat(p, ".challenge"));
            bool uv = json.readBool(string.concat(p, ".uv"));
            bytes32 s = json.readBytes32(string.concat(p, ".s"));
            bytes32 lowS = uint256(s) > P256_N / 2 ? bytes32(P256_N - uint256(s)) : s;
            if (lowS != s) highS++;
            bytes memory sig = abi.encode(
                json.readBytes32(string.concat(p, ".r")),
                lowS,
                json.readUint(string.concat(p, ".challengeIndex")),
                json.readUint(string.concat(p, ".typeIndex")),
                json.readBytes(string.concat(p, ".authenticatorData")),
                string(json.readBytes(string.concat(p, ".clientDataJSON")))
            );
            bytes32 x = json.readBytes32(string.concat(p, ".x"));
            bytes32 y = json.readBytes32(string.concat(p, ".y"));
            assertTrue(_libVerify(challenge, sig, x, y, uv), string.concat("case failed: ", vm.toString(i)));
            bytes memory high = abi.encode(
                json.readBytes32(string.concat(p, ".r")),
                bytes32(P256_N - uint256(lowS)),
                json.readUint(string.concat(p, ".challengeIndex")),
                json.readUint(string.concat(p, ".typeIndex")),
                json.readBytes(string.concat(p, ".authenticatorData")),
                string(json.readBytes(string.concat(p, ".clientDataJSON")))
            );
            assertFalse(_libVerify(challenge, high, x, y, uv), "high-s accepted");
        }
        assertEq(highS, 48, "fixture high-s count changed");
    }

    function _libVerify(bytes memory challenge, bytes memory sig, bytes32 x, bytes32 y, bool uv)
        internal
        view
        returns (bool)
    {
        return harness.verify(challenge, sig, x, y, uv);
    }

    // ------------------------------------------------------------------ generated assertions: flags & structure

    function test_flags_UPmissing_rejected() public view {
        bytes32 c = keccak256("c");
        assertFalse(v.verifyAssertion(c, webauthnSign(OWNER_KEY, c, 0x04), ownerX, ownerY, false));
    }

    function test_flags_UVrequired_butMissing_rejected() public view {
        bytes32 c = keccak256("c");
        bytes memory sig = webauthnSign(OWNER_KEY, c, FLAGS_UP);
        assertFalse(v.verifyAssertion(c, sig, ownerX, ownerY, true));
        assertTrue(v.verifyAssertion(c, sig, ownerX, ownerY, false), "UP-only should pass when UV not required");
    }

    function test_flags_BSwithoutBE_rejected() public view {
        bytes32 c = keccak256("c");
        assertFalse(v.verifyAssertion(c, webauthnSign(OWNER_KEY, c, 0x15), ownerX, ownerY, true));
    }

    function test_malformedSignature_returnsFalse_noRevert() public view {
        bytes32 c = keccak256("c");
        assertFalse(v.verifyAssertion(c, hex"", ownerX, ownerY, true));
        assertFalse(v.verifyAssertion(c, new bytes(0xbf), ownerX, ownerY, true));
        bytes memory bad = abi.encode(bytes32(0), bytes32(0), uint256(0), uint256(0), uint256(1e9), uint256(1e9));
        assertFalse(v.verifyAssertion(c, bad, ownerX, ownerY, true));
    }

    function test_wrongClientDataType_rejected() public view {
        bytes32 c = keccak256("c");
        (bytes32 r, bytes32 s, uint256 ci,, bytes memory ad, string memory cd) =
            abi.decode(webauthnSign(OWNER_KEY, c, FLAGS_UP_UV), (bytes32, bytes32, uint256, uint256, bytes, string));
        // point typeIndex at the origin field instead
        assertFalse(v.verifyAssertion(c, abi.encode(r, s, ci, uint256(0), ad, cd), ownerX, ownerY, true));
    }

    // ------------------------------------------------------------------ module lifecycle

    function test_onInstall_storesKey_andEmits() public {
        vm.expectEmit(true, false, false, true, address(v));
        emit PasskeyValidator.PasskeySet(address(this), ownerX, ownerY, true, bytes("credential-1"));
        v.onInstall(ownerInitData());
        PasskeyValidator.Passkey memory pk = v.passkeyOf(address(this));
        assertEq(pk.x, ownerX);
        assertEq(pk.y, ownerY);
        assertTrue(pk.requireUV);
        assertTrue(v.isInitialized(address(this)));
    }

    function test_onInstall_twice_reverts() public {
        v.onInstall(ownerInitData());
        vm.expectRevert(abi.encodeWithSelector(PasskeyValidator.AlreadyInitialized.selector, address(this)));
        v.onInstall(ownerInitData());
    }

    function test_onInstall_invalidPoint_reverts() public {
        bytes memory bad = abi.encode(bytes32(uint256(1)), bytes32(uint256(2)), true, bytes(""));
        vm.expectRevert(
            abi.encodeWithSelector(PasskeyValidator.InvalidPublicKey.selector, bytes32(uint256(1)), bytes32(uint256(2)))
        );
        v.onInstall(bad);
    }

    function test_onUninstall_clears_andRequiresInit() public {
        vm.expectRevert(abi.encodeWithSelector(PasskeyValidator.NotInitialized.selector, address(this)));
        v.onUninstall("");
        v.onInstall(ownerInitData());
        v.onUninstall("");
        assertFalse(v.isInitialized(address(this)));
    }

    function test_rotatePasskey() public {
        vm.expectRevert(abi.encodeWithSelector(PasskeyValidator.NotInitialized.selector, address(this)));
        v.rotatePasskey(initDataFor(0xB0B, false));
        v.onInstall(ownerInitData());
        v.rotatePasskey(initDataFor(0xB0B, false));
        (uint256 nx,) = vm.publicKeyP256(0xB0B);
        assertEq(v.passkeyOf(address(this)).x, bytes32(nx));
        assertFalse(v.passkeyOf(address(this)).requireUV);
    }

    function test_isModuleType() public view {
        assertTrue(v.isModuleType(1));
        for (uint256 t; t < 8; ++t) {
            if (t != 1) assertFalse(v.isModuleType(t));
        }
    }

    function test_isValidInitData() public view {
        assertTrue(v.isValidInitData(ownerInitData()));
        assertFalse(v.isValidInitData(hex"1234"));
        assertFalse(v.isValidInitData(abi.encode(bytes32(uint256(1)), bytes32(uint256(2)), true, bytes(""))));
    }

    // ------------------------------------------------------------------ validateUserOp / 1271 via the validator directly

    function test_validateUserOp_uninitializedAccount_fails() public {
        PackedUserOperation memory op;
        op.signature = webauthnSign(OWNER_KEY, bytes32(0), FLAGS_UP_UV);
        assertEq(v.validateUserOp(op, bytes32(0)), 1);
    }

    function test_validateUserOp_successAndFailure() public {
        v.onInstall(ownerInitData());
        bytes32 h = keccak256("userOpHash");
        PackedUserOperation memory op;
        op.signature = webauthnSign(OWNER_KEY, h, FLAGS_UP_UV);
        assertEq(v.validateUserOp(op, h), 0);
        assertEq(v.validateUserOp(op, keccak256("other")), 1);
    }

    function test_isValidSignatureWithSender_bindsAccountAndChain() public {
        v.onInstall(ownerInitData());
        bytes32 h = keccak256("message");
        bytes memory sig = webauthnSign(OWNER_KEY, v.replaySafeHash(address(this), h), FLAGS_UP_UV);
        assertEq(v.isValidSignatureWithSender(address(0xdead), h, sig), bytes4(0x1626ba7e));

        // Signing the raw hash (not replay-safe) must fail.
        assertEq(
            v.isValidSignatureWithSender(address(0), h, webauthnSign(OWNER_KEY, h, FLAGS_UP_UV)), bytes4(0xffffffff)
        );

        // Another account owned by the same passkey cannot reuse the signature.
        address other = makeAddr("other");
        vm.startPrank(other);
        v.onInstall(ownerInitData());
        assertEq(v.isValidSignatureWithSender(address(0), h, sig), bytes4(0xffffffff));
        vm.stopPrank();

        // Different chain -> different digest.
        bytes32 before = v.replaySafeHash(address(this), h);
        vm.chainId(84_532);
        assertTrue(v.replaySafeHash(address(this), h) != before);
    }

    function test_isValidSignatureWithSender_uninitialized_fails() public view {
        assertEq(v.isValidSignatureWithSender(address(0), bytes32(0), hex""), bytes4(0xffffffff));
    }
}

/// @dev Exposes the pinned OZ WebAuthn library for arbitrary-length challenges (fixture cases use non-32-byte
///      challenges, so they exercise the library the validator delegates to rather than the validator itself).
contract WebAuthnHarness {
    function verify(bytes memory challenge, bytes calldata sig, bytes32 x, bytes32 y, bool requireUV)
        external
        view
        returns (bool)
    {
        (bool ok, WebAuthn.WebAuthnAuth calldata auth) = WebAuthn.tryDecodeAuth(sig);
        return ok && WebAuthn.verify(challenge, auth, x, y, requireUV);
    }
}
