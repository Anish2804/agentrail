// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {SessionKeyValidator} from "../../src/modules/SessionKeyValidator.sol";
import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {PackedUserOperation as OzOp} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";

/// @notice Correctly signed session ops whose call data is at, or one byte past, each limit of the policy decoder.
///         Validation must answer (0 = accepted, 1 = refused) and never revert. Found by mutation testing (ADR-057).
contract SessionCallShapeTest is GuardrailsTest {
    address internal constant TARGET = address(0xCA11);
    bytes4 internal constant SELECTOR = 0x12345678;

    function setUp() public override {
        super.setUp();
        SessionKeyValidator.CallPermission[] memory calls = new SessionKeyValidator.CallPermission[](2);
        calls[0] = SessionKeyValidator.CallPermission(TARGET, SELECTOR);
        calls[1] = SessionKeyValidator.CallPermission(address(0x40), bytes4(0));
        vm.prank(address(account));
        sessions.enableSession(agent, defaultConfig(), oneRecipient(merchant), calls);
    }

    function _accepted(bytes32 mode, bytes memory payload) internal returns (bool) {
        bytes32 h = keccak256("op");
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(AGENT_KEY, MessageHashUtils.toEthSignedMessageHash(h));
        OzOp memory op;
        op.sender = address(account);
        op.callData = viaUserOp(abi.encodeCall(account.execute, (mode, payload)));
        op.signature = abi.encodePacked(agent, r, s, v);
        vm.prank(address(account));
        return uint160(sessions.validateUserOp(op, h)) == 0;
    }

    function _transfer(uint256 to, uint256 amount) internal view returns (bytes memory) {
        return abi.encodeWithSelector(usdc.transfer.selector, to, amount);
    }

    /// One batch element, every offset written by hand: [0x20][1][elemOff] | target | value | dataOff | dataLen | data
    function _batch(uint256 elemOff, uint256 target, uint256 dataOff, uint256 dataLen, bytes memory data)
        internal
        pure
        returns (bytes memory)
    {
        return abi.encodePacked(
            uint256(0x20), uint256(1), elemOff, abi.encode(target, uint256(0), dataOff, dataLen), data
        );
    }

    function test_allowedCall_mayNotCarryNativeValue() public {
        bytes memory data = abi.encodePacked(SELECTOR, uint256(7));
        assertTrue(_accepted(MODE_SINGLE, abi.encodePacked(TARGET, uint256(0), data)));
        assertFalse(_accepted(MODE_SINGLE, abi.encodePacked(TARGET, uint256(1), data)));
        Execution[] memory b = new Execution[](1);
        b[0] = Execution(TARGET, 1, data);
        assertFalse(_accepted(MODE_BATCH, abi.encode(b)));
    }

    function test_single_shortestCallAndTooShort() public {
        assertTrue(_accepted(MODE_SINGLE, abi.encodePacked(TARGET, uint256(0), SELECTOR)), "selector only");
        assertFalse(_accepted(MODE_SINGLE, abi.encodePacked(TARGET, uint256(0), bytes3(SELECTOR))), "3 bytes");
        assertFalse(_accepted(MODE_SINGLE, abi.encodePacked(TARGET, uint256(0))), "no data");
        assertFalse(_accepted(MODE_SINGLE, abi.encodePacked(TARGET, uint248(0))), "51 bytes");
        assertFalse(_accepted(MODE_SINGLE, ""), "empty");
    }

    function test_recipientWithDirtyUpperBits_isRefused() public {
        for (uint256 bit = 160; bit < 256; bit += 5) {
            bytes memory data = _transfer(uint160(merchant) | (uint256(1) << bit), 1);
            assertFalse(_accepted(MODE_SINGLE, abi.encodePacked(address(usdc), uint256(0), data)));
        }
    }

    function test_batch_amountsThatOverflow_areRefused() public {
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(usdc), 0, _transfer(uint160(merchant), 1));
        b[1] = Execution(address(usdc), 0, _transfer(uint160(merchant), type(uint256).max));
        assertFalse(_accepted(MODE_BATCH, abi.encode(b)));
    }

    function test_batch_atMost32Elements() public {
        for (uint256 n = 32; n <= 33; ++n) {
            Execution[] memory b = new Execution[](n);
            for (uint256 i; i < n; ++i) {
                b[i] = Execution(TARGET, 0, abi.encodePacked(SELECTOR));
            }
            assertEq(_accepted(MODE_BATCH, abi.encode(b)), n == 32);
        }
    }

    /// The array says it is longer than the payload.
    function test_batch_missingOffsets_areRefused() public {
        uint256[4] memory counts = [uint256(2), 5, 32, type(uint256).max];
        for (uint256 i; i < counts.length; ++i) {
            assertFalse(_accepted(MODE_BATCH, abi.encodePacked(uint256(0x20), counts[i])));
            assertFalse(_accepted(MODE_BATCH, abi.encodePacked(uint256(0x20), counts[i], uint256(0))));
        }
        assertFalse(_accepted(MODE_BATCH, abi.encodePacked(uint256(0x21), uint256(0))), "array offset past the end");
        assertFalse(_accepted(MODE_BATCH, new bytes(31)));
    }

    /// Data ends exactly where the payload ends (no padding): accepted. One byte more: refused.
    function test_batch_dataLength_exactBound() public {
        bytes memory data = _transfer(uint160(merchant), 1);
        uint256 token = uint160(address(usdc));
        assertTrue(_accepted(MODE_BATCH, _batch(0x20, token, 0x60, 68, data)));
        uint256[4] memory extra = [uint256(1), 32, 64, 100];
        for (uint256 i; i < extra.length; ++i) {
            assertFalse(_accepted(MODE_BATCH, _batch(0x20, token, 0x60, 68 + extra[i], data)));
        }
    }

    /// An allowed call whose data claims to go on after the payload: the bytes there are not part of what was signed
    /// as the execution, so nothing may be read from them.
    function test_batch_allowedCallReadingPastThePayload_isRefused() public {
        bytes memory data = abi.encodePacked(SELECTOR, uint256(7));
        uint256 target = uint160(TARGET);
        assertTrue(_accepted(MODE_BATCH, _batch(0x20, target, 0x60, 36, data)));
        for (uint256 extra = 1; extra <= 100; ++extra) {
            assertFalse(_accepted(MODE_BATCH, _batch(0x20, target, 0x60, 36 + extra, data)));
        }
    }

    function test_batch_offsetsPastTheEnd_areRefused() public {
        bytes memory data = _transfer(uint160(merchant), 1);
        uint256 token = uint160(address(usdc));
        // from the start of the offset table: 0x20 + 0x80 + 68 = 228 bytes; from the element: 196 bytes
        for (uint256 off = 133; off <= 400; ++off) {
            assertFalse(_accepted(MODE_BATCH, _batch(off, token, 0x60, 68, data)));
        }
        for (uint256 off = 165; off <= 400; ++off) {
            assertFalse(_accepted(MODE_BATCH, _batch(0x20, token, off, 68, data)));
        }
        assertFalse(_accepted(MODE_BATCH, _batch(type(uint256).max, token, 0x60, 68, data)));
        assertFalse(_accepted(MODE_BATCH, _batch(0x20, token, type(uint256).max, 68, data)));
    }

    function test_batch_targetWithDirtyUpperBits_isRefused() public {
        bytes memory data = _transfer(uint160(merchant), 1);
        for (uint256 bit = 160; bit < 256; bit += 5) {
            uint256 target = uint160(address(usdc)) | (uint256(1) << bit);
            assertFalse(_accepted(MODE_BATCH, _batch(0x20, target, 0x60, 68, data)));
        }
    }

    /// The smallest element there can be: 0x60 bytes at the very end, its data overlapping its own head.
    function test_batch_smallestElement_isRead() public {
        bytes memory payload = abi.encode(uint256(0x20), uint256(1), uint256(0x20), address(0x40), 0, 0);
        assertTrue(_accepted(MODE_BATCH, payload));
    }
}
