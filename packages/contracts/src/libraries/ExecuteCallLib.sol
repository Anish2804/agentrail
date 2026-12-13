// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

/// @title ExecuteCallLib
/// @notice Strict, canonical decoder for an ABI-encoded `execute(bytes32 mode, bytes executionCalldata)` call.
/// @dev The account (when executing) and the session-key validator (when validating) MUST read the same bytes the
///      same way, otherwise a policy could approve one execution while the account performs another. Both use this
///      library. Only the canonical encoding produced by `abi.encodeCall` is accepted: the `bytes` offset must be
///      exactly 0x40 and the call must have no trailing bytes beyond the 32-byte-padded payload.
library ExecuteCallLib {
    /// @dev `execute(bytes32,bytes)`, the ERC-7579 execution entrypoint.
    bytes4 internal constant EXECUTE_SELECTOR = 0xe9ae5c53;

    /// @notice Decodes `call` (selector included). Returns ok=false instead of reverting on any malformed input.
    function tryDecode(bytes calldata call)
        internal
        pure
        returns (bool ok, bytes32 mode, bytes calldata executionCalldata)
    {
        // selector(4) + mode(32) + offset(32) + length(32)
        if (call.length < 100 || bytes4(call[:4]) != EXECUTE_SELECTOR) return (false, bytes32(0), call[0:0]);
        mode = bytes32(call[4:36]);
        if (uint256(bytes32(call[36:68])) != 0x40) return (false, bytes32(0), call[0:0]);
        uint256 len = uint256(bytes32(call[68:100]));
        // Bound len before arithmetic so the padded length cannot overflow.
        if (len > call.length) return (false, bytes32(0), call[0:0]);
        uint256 padded = (len + 31) & ~uint256(31);
        if (call.length != 100 + padded) return (false, bytes32(0), call[0:0]);
        return (true, mode, call[100:100 + len]);
    }
}
