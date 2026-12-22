// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccount} from "../../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../../src/core/AgentAccountFactory.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";

contract AgentAccountFactoryTest is AgentRailTest {
    function test_getAddress_matchesDeployment() public {
        bytes memory init = initDataFor(0xB0B, true);
        address predicted = factory.getAddress(init, 7);
        vm.expectEmit(true, true, false, true, address(factory));
        emit AgentAccountFactory.AccountCreated(predicted, keccak256(init), 7);
        AgentAccount a = factory.createAccount(init, 7);
        assertEq(address(a), predicted);
        assertEq(a.ownerValidator(), address(passkey));
        assertTrue(passkey.isInitialized(address(a)));
    }

    function test_createAccount_isIdempotent() public {
        bytes memory init = initDataFor(0xB0B, true);
        AgentAccount a = factory.createAccount(init, 1);
        vm.recordLogs();
        AgentAccount b = factory.createAccount(init, 1);
        assertEq(address(a), address(b));
        assertEq(vm.getRecordedLogs().length, 0, "second call must not redeploy");
    }

    function test_address_bindsOwnerAndSalt() public view {
        bytes memory a = initDataFor(0xB0B, true);
        bytes memory b = initDataFor(0xCAFE, true);
        assertTrue(factory.getAddress(a, 0) != factory.getAddress(b, 0), "owner not bound");
        assertTrue(factory.getAddress(a, 0) != factory.getAddress(a, 1), "salt not bound");
        assertTrue(factory.getAddress(a, 0) != factory.getAddress(initDataFor(0xB0B, false), 0), "UV flag not bound");
    }

    function test_createAccount_rejectsInvalidInitData() public {
        vm.expectRevert(AgentAccountFactory.InvalidOwnerInitData.selector);
        factory.createAccount(abi.encode(bytes32(uint256(1)), bytes32(uint256(2)), true, bytes("")), 0);
        vm.expectRevert(AgentAccountFactory.InvalidOwnerInitData.selector);
        factory.createAccount(hex"00", 0);
    }

    function test_constructor_rejectsZeroAddresses() public {
        vm.expectRevert(AgentAccountFactory.ZeroAddress.selector);
        new AgentAccountFactory(IEntryPoint(address(0)), address(passkey), address(recovery), address(this));
        vm.expectRevert(AgentAccountFactory.ZeroAddress.selector);
        new AgentAccountFactory(IEntryPoint(address(ep)), address(0), address(recovery), address(this));
        vm.expectRevert(AgentAccountFactory.ZeroAddress.selector);
        new AgentAccountFactory(IEntryPoint(address(ep)), address(passkey), address(0), address(this));
    }

    function test_immutables() public view {
        assertEq(factory.ownerValidator(), address(passkey));
        assertEq(address(factory.entryPoint()), address(ep));
        assertEq(address(factory.accountImplementation().entryPoint()), address(ep));
    }

    function test_stakeManagement_onlyOwner() public {
        vm.deal(address(this), 2 ether);
        factory.addStake{value: 1 ether}(1 days);
        (uint256 deposit, bool staked, uint112 stake, uint32 delay,) = _depositInfo(address(factory));
        assertEq(deposit, 0);
        assertEq(stake, 1 ether);
        assertEq(delay, 1 days);
        assertTrue(staked);

        address stranger = makeAddr("stranger");
        vm.deal(stranger, 1 ether);
        vm.startPrank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        factory.addStake{value: 1 ether}(1 days);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        factory.unlockStake();
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        factory.withdrawStake(payable(stranger));
        vm.stopPrank();

        factory.unlockStake();
        vm.warp(block.timestamp + 1 days + 1);
        address payable sink = payable(makeAddr("sink"));
        factory.withdrawStake(sink);
        assertEq(sink.balance, 1 ether);
    }

    function _depositInfo(address a) internal view returns (uint256, bool, uint112, uint32, uint48) {
        (uint256 deposit, bool staked, uint112 stake, uint32 delay, uint48 withdrawTime) = ep.deposits(a);
        return (deposit, staked, stake, delay, withdrawTime);
    }
}
