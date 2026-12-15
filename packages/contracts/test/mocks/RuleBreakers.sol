// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {PackedUserOperation} from "@openzeppelin/contracts/interfaces/IERC4337.sol";

/// @dev Test-only paymasters that break ERC-7562 validation rules on purpose. The own bundler must reject ops that
///      use them (Phase 3b e2e). They approve every op and never take a fee: never deploy outside local Anvil.
abstract contract RuleBreakerBase {
    address public immutable ENTRY_POINT;

    constructor(address entryPoint) {
        ENTRY_POINT = entryPoint;
    }

    function postOp(uint8, bytes calldata, uint256, uint256) external pure {}

    function deposit() external payable {
        (bool ok,) = ENTRY_POINT.call{value: msg.value}(abi.encodeWithSignature("depositTo(address)", address(this)));
        require(ok, "deposit failed");
    }
}

/// @dev Reads block.timestamp in validation: banned opcode (OP-011).
contract TimestampPaymaster is RuleBreakerBase {
    constructor(address entryPoint) RuleBreakerBase(entryPoint) {}

    function validatePaymasterUserOp(PackedUserOperation calldata, bytes32, uint256)
        external
        view
        returns (bytes memory context, uint256 validationData)
    {
        // forge-lint: disable-next-line(block-timestamp)
        validationData = block.timestamp == 0 ? 1 : 0;
        context = "";
    }
}

/// @dev Writes its own storage in validation while unstaked (STO-031).
contract CountingPaymaster is RuleBreakerBase {
    uint256 public validations;

    constructor(address entryPoint) RuleBreakerBase(entryPoint) {}

    function validatePaymasterUserOp(PackedUserOperation calldata, bytes32, uint256)
        external
        returns (bytes memory context, uint256 validationData)
    {
        validations++;
        return ("", 0);
    }
}
