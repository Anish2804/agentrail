// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// @notice Test token whose transfers out of one address can be switched off (models a paused or blacklisting token
///         such as USDC refusing the paymaster's refund in postOp).
contract ToggleToken is ERC20 {
    address public frozen;

    constructor() ERC20("Toggle", "TGL") {}

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }

    function freeze(address who) external {
        frozen = who;
    }

    function _update(address from, address to, uint256 value) internal override {
        require(from == address(0) || from != frozen, "frozen");
        super._update(from, to, value);
    }
}
