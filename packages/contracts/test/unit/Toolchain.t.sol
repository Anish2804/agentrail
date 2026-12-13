// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {Test} from "forge-std/Test.sol";

/// @notice Phase 0 toolchain sanity: pinned solc 0.8.28 + via_ir compiles the
///         pinned EntryPoint v0.7 and OpenZeppelin v5.7, and the local EVM runs them.
///         This is NOT a product test; real coverage starts in Phase 1.
contract ToolchainTest is Test {
    function test_entryPointV07_deploysAndAcceptsDeposits() public {
        EntryPoint ep = new EntryPoint();
        address beneficiary = makeAddr("beneficiary");
        vm.deal(address(this), 1 ether);

        ep.depositTo{value: 0.5 ether}(beneficiary);

        assertEq(ep.balanceOf(beneficiary), 0.5 ether, "deposit not credited");
        assertTrue(ep.supportsInterface(type(IEntryPoint).interfaceId), "IEntryPoint not advertised");
    }

    function test_openZeppelinV57_compiles() public {
        ERC20Fixture token = new ERC20Fixture();
        assertEq(token.decimals(), 18);
    }
}

contract ERC20Fixture is ERC20("Fixture", "FIX") {}
