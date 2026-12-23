// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ExecuteCallLib} from "../../src/libraries/ExecuteCallLib.sol";
import {RollingWindow} from "../../src/libraries/RollingWindow.sol";
import {Test} from "forge-std/Test.sol";

contract WindowHarness {
    using RollingWindow for RollingWindow.Window;

    RollingWindow.Window internal w;

    function record(uint256 amount, uint256 limit, uint256 maxCount) external returns (uint256) {
        return w.record(amount, limit, maxCount, block.timestamp);
    }

    function current() external view returns (uint256, uint256) {
        return w.current(block.timestamp);
    }
}

contract DecodeHarness {
    function tryDecode(bytes calldata call) external pure returns (bool ok, bytes32 mode, bytes memory exec) {
        bytes calldata e;
        (ok, mode, e) = ExecuteCallLib.tryDecode(call);
        exec = e;
    }

    /// Solidity's own decoder for the same call, as the reference.
    function execute(bytes32 mode, bytes calldata exec) external pure returns (bytes32, bytes memory) {
        return (mode, exec);
    }
}

contract LibrariesFuzzTest is Test {
    WindowHarness internal h;
    DecodeHarness internal d;

    // reference model
    uint256[] internal ts;
    uint256[] internal amts;

    function setUp() public {
        h = new WindowHarness();
        d = new DecodeHarness();
        vm.warp(1_000_000);
    }

    function _refSum() internal view returns (uint256 sum, uint256 count) {
        for (uint256 i; i < ts.length; ++i) {
            if (ts[i] + 1 days > block.timestamp) {
                sum += amts[i];
                ++count;
            }
        }
    }

    /// RollingWindow accepts exactly when the brute-force model says the trailing-24h sum/count stay within limits,
    /// and its view matches the model at every step.
    function testFuzz_rollingWindow_matchesReferenceModel(uint32[24] memory gaps, uint64[24] memory amounts) public {
        uint256 limit = 1000;
        uint256 maxCount = 5;
        for (uint256 i; i < gaps.length; ++i) {
            vm.warp(block.timestamp + (gaps[i] % 30 hours));
            uint256 amount = amounts[i] % 600;
            (uint256 refSum, uint256 refCount) = _refSum();
            bool shouldAccept = refSum + amount <= limit && refCount + 1 <= maxCount;
            try h.record(amount, limit, maxCount) returns (uint256 newSum) {
                assertTrue(shouldAccept, "accepted over limit");
                assertEq(newSum, refSum + amount);
                ts.push(block.timestamp);
                amts.push(amount);
            } catch {
                assertFalse(shouldAccept, "rejected within limit");
            }
            (uint256 sum, uint256 count) = h.current();
            (refSum, refCount) = _refSum();
            assertEq(sum, refSum);
            assertEq(count, refCount);
        }
    }

    function test_rollingWindow_boundaries() public {
        h.record(600, 1000, 10);
        vm.warp(block.timestamp + 1 days - 1);
        vm.expectRevert(abi.encodeWithSelector(RollingWindow.WindowLimitExceeded.selector, 1001, 1000));
        h.record(401, 1000, 10);
        vm.warp(block.timestamp + 1);
        assertEq(h.record(1000, 1000, 10), 1000);
        vm.expectRevert(abi.encodeWithSelector(RollingWindow.WindowCountExceeded.selector, 2, 1));
        h.record(0, 1000, 1);
        vm.expectRevert(
            abi.encodeWithSelector(
                RollingWindow.WindowLimitExceeded.selector, uint256(type(uint128).max) + 1001, type(uint128).max
            )
        );
        h.record(uint256(type(uint128).max) + 1, type(uint256).max, 10);
    }

    function test_rollingWindow_viewAndAmount_exactLimits() public {
        assertEq(h.record(type(uint128).max, type(uint256).max, 10), type(uint128).max);
        vm.warp(block.timestamp + 1 days - 1);
        (uint256 sum, uint256 count) = h.current();
        assertEq(sum, type(uint128).max);
        assertEq(count, 1);
        vm.warp(block.timestamp + 1); // exactly 24 hours old: out of the window
        (sum, count) = h.current();
        assertEq(sum, 0);
        assertEq(count, 0);
    }

    /// Canonical encodings decode exactly like Solidity's ABI decoder.
    function testFuzz_executeCallLib_canonicalMatchesAbi(bytes32 mode, bytes calldata exec) public view {
        bytes memory call = abi.encodeCall(DecodeHarness.execute, (mode, exec));
        (bool ok, bytes32 m, bytes memory e) = d.tryDecode(call);
        assertTrue(ok);
        assertEq(m, mode);
        assertEq(e, exec);
    }

    /// Only the offset differs from the canonical encoding. Solidity's decoder would read the execution from another
    /// place than this one, so it must be refused (ADR-057).
    function testFuzz_executeCallLib_onlyTheCanonicalOffset(bytes32 mode, bytes calldata exec, uint256 offset)
        public
        view
    {
        bytes memory encoded = abi.encodeCall(DecodeHarness.execute, (mode, exec));
        uint256[5] memory offsets = [offset, 0, 0x20, 0x41, 0x60];
        for (uint256 i; i < offsets.length; ++i) {
            uint256 off = offsets[i];
            assembly ("memory-safe") {
                mstore(add(encoded, 0x44), off) // length word + selector + mode
            }
            (bool ok,,) = d.tryDecode(encoded);
            assertEq(ok, off == 0x40);
        }
    }

    function test_executeCallLib_shortestCall() public view {
        bytes memory encoded = abi.encodeCall(DecodeHarness.execute, (bytes32(uint256(7)), ""));
        assertEq(encoded.length, 100);
        (bool ok, bytes32 m, bytes memory e) = d.tryDecode(encoded);
        assertTrue(ok);
        assertEq(uint256(m), 7);
        assertEq(e.length, 0);
        assembly ("memory-safe") {
            mstore(encoded, 99)
        }
        (ok,,) = d.tryDecode(encoded);
        assertFalse(ok, "99 bytes");
        (ok,,) = d.tryDecode("");
        assertFalse(ok, "empty");
    }

    /// Arbitrary bytes never make the decoder revert, and anything it accepts is the canonical encoding of what it
    /// returns (so the account and the validator cannot be shown different executions).
    function testFuzz_executeCallLib_neverReverts_acceptsOnlyCanonical(bytes calldata junk) public view {
        (bool ok, bytes32 m, bytes memory e) = d.tryDecode(junk);
        if (ok) assertEq(keccak256(junk), keccak256(abi.encodeCall(DecodeHarness.execute, (m, e))));
    }

    function testFuzz_executeCallLib_rejectsTrailingAndBadOffset(bytes32 mode, bytes calldata exec, uint8 extra)
        public
        view
    {
        bytes memory call = abi.encodeCall(DecodeHarness.execute, (mode, exec));
        (bool ok,,) = d.tryDecode(abi.encodePacked(call, new bytes(uint256(extra) + 1)));
        assertFalse(ok, "trailing bytes accepted");
        // offset 0x60 instead of 0x40
        bytes memory bad =
            abi.encodePacked(bytes4(call), mode, uint256(0x60), new bytes(32), uint256(exec.length), exec);
        (ok,,) = d.tryDecode(bad);
        assertFalse(ok, "non-canonical offset accepted");
        (ok,,) = d.tryDecode(abi.encodePacked(bytes4(0xdeadbeef), mode, uint256(0x40), uint256(0)));
        assertFalse(ok, "wrong selector accepted");
        (ok,,) = d.tryDecode(abi.encodePacked(bytes4(call), mode, uint256(0x40), type(uint256).max));
        assertFalse(ok, "huge length accepted");
    }
}
