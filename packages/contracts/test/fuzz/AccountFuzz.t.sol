// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {MockValidator} from "../mocks/MockModules.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {PackedUserOperation as OzOp} from "@openzeppelin/contracts/interfaces/IERC4337.sol";

contract AccountFuzzTest is AgentRailTest {
    MockValidator internal mv;

    function setUp() public override {
        super.setUp();
        mv = new MockValidator();
        vm.prank(address(ep));
        account.installModule(1, address(mv), "");
    }

    function _validate(bytes memory callData, bytes memory sig, bytes32 h) internal returns (uint256) {
        OzOp memory op;
        op.sender = address(account);
        op.callData = callData;
        op.signature = sig;
        vm.prank(address(ep));
        return account.validateUserOp(op, h, 0);
    }

    /// Arbitrary bytes after the passkey prefix never validate and never revert.
    function testFuzz_garbagePasskeySignature_neverValidates(bytes calldata garbage, bytes32 h) public {
        uint256 vd = _validate(usdcTransferCall(address(1), 1), abi.encodePacked(address(passkey), garbage), h);
        assertEq(vd, 1);
    }

    /// Arbitrary ERC-1271 signatures never produce the magic value.
    function testFuzz_garbage1271_neverMagic(bytes calldata garbage, bytes32 h) public view {
        assertEq(account.isValidSignature(h, abi.encodePacked(address(passkey), garbage)), bytes4(0xffffffff));
        assertEq(
            account.isValidSignature(h, garbage),
            garbage.length >= 20 && address(bytes20(garbage[:20])) == address(mv)
                ? bytes4(0x1626ba7e)
                : bytes4(0xffffffff)
        );
    }

    /// A correct passkey signature validates; its high-s twin and any other hash do not.
    function testFuzz_passkey_lowSValid_highSRejected(uint256 key, bytes32 h, bytes32 other) public {
        key = bound(key, 1, P256_N - 1);
        vm.assume(h != other);
        (uint256 x, uint256 y) = vm.publicKeyP256(key);
        vm.prank(address(0xA1));
        passkey.onInstall(abi.encode(bytes32(x), bytes32(y), true, bytes("")));

        bytes memory sig = webauthnSign(key, h, FLAGS_UP_UV);
        assertTrue(passkey.verifyAssertion(h, sig, bytes32(x), bytes32(y), true));
        assertFalse(passkey.verifyAssertion(other, sig, bytes32(x), bytes32(y), true));

        (bytes32 r, bytes32 s, uint256 ci, uint256 ti, bytes memory ad, string memory cd) =
            abi.decode(sig, (bytes32, bytes32, uint256, uint256, bytes, string));
        bytes memory high = abi.encode(r, bytes32(P256_N - uint256(s)), ci, ti, ad, cd);
        assertFalse(passkey.verifyAssertion(h, high, bytes32(x), bytes32(y), true));
    }

    /// Exactly four execution modes are supported.
    function testFuzz_supportsExecutionMode_exactlyFour(bytes32 mode) public view {
        bool expected = mode == MODE_SINGLE || mode == MODE_BATCH || mode == MODE_TRY_SINGLE || mode == MODE_TRY_BATCH;
        assertEq(account.supportsExecutionMode(mode), expected);
    }

    /// A non-owner validator can only ever authorize `executeUserOp(execute(...))`: never admin, plain execute or
    /// unknown selectors.
    function testFuzz_nonOwner_onlyExecuteUserOp(bytes4 selector, bytes calldata args) public {
        mv.setValidationData(0);
        uint256 vd = _validate(abi.encodePacked(selector, args), abi.encodePacked(address(mv)), bytes32(0));
        if (vd == 0) assertEq(selector, account.executeUserOp.selector);
        // the canonical wrapped form is accepted
        assertEq(_validate(viaUserOp(singleExec(address(1), 0, args)), abi.encodePacked(address(mv)), bytes32(0)), 0);
    }

    /// While paused, a non-owner validator authorizes nothing at all.
    function testFuzz_paused_nonOwnerNothing(bytes4 selector, bytes calldata args) public {
        vm.prank(address(ep));
        account.setPaused(true);
        mv.setValidationData(0);
        assertEq(_validate(abi.encodePacked(selector, args), abi.encodePacked(address(mv)), bytes32(0)), 1);
    }
}
