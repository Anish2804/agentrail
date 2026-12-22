// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {IOwnerValidator} from "../interfaces/IAgentAccount.sol";
import {AgentAccount} from "./AgentAccount.sol";
import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import {Create2} from "@openzeppelin/contracts/utils/Create2.sol";

/// @title AgentAccountFactory
/// @notice Deploys AgentAccount ERC-1967 proxies with CREATE2 so the address is known before deployment
///         (counterfactual) and can be deployed through a UserOperation's initCode.
/// @dev The CREATE2 salt commits to the owner init data, so nobody can deploy "your" counterfactual address
///      with a different owner. Initialization happens inside the proxy constructor (no front-running window).
///      ERC-7562 (STO-022): the owner validator writes account-associated storage during deployment, which
///      bundlers allow only for a staked factory, hence the stake management functions.
contract AgentAccountFactory is Ownable2Step {
    event AccountCreated(address indexed account, bytes32 indexed ownerInitDataHash, uint256 salt);

    error InvalidOwnerInitData();
    error ZeroAddress();

    AgentAccount public immutable accountImplementation;
    address public immutable ownerValidator;
    IEntryPoint public immutable entryPoint;

    constructor(IEntryPoint entryPoint_, address ownerValidator_, address recoveryModule_, address initialOwner)
        Ownable(initialOwner)
    {
        if (address(entryPoint_) == address(0) || ownerValidator_ == address(0) || recoveryModule_ == address(0)) {
            revert ZeroAddress();
        }
        entryPoint = entryPoint_;
        ownerValidator = ownerValidator_;
        accountImplementation = new AgentAccount(entryPoint_, recoveryModule_);
    }

    /// @notice Deploy (or return the already-deployed) account for `ownerInitData` and `salt`.
    function createAccount(bytes calldata ownerInitData, uint256 salt) external returns (AgentAccount account) {
        address predicted = getAddress(ownerInitData, salt);
        if (predicted.code.length != 0) return AgentAccount(payable(predicted));
        if (!IOwnerValidator(ownerValidator).isValidInitData(ownerInitData)) revert InvalidOwnerInitData();
        account = AgentAccount(
            payable(new ERC1967Proxy{salt: _salt(ownerInitData, salt)}(
                    address(accountImplementation), _initCall(ownerInitData)
                ))
        );
        emit AccountCreated(address(account), keccak256(ownerInitData), salt);
    }

    /// @notice Counterfactual address of the account for `ownerInitData` and `salt`.
    function getAddress(bytes calldata ownerInitData, uint256 salt) public view returns (address) {
        bytes32 initCodeHash = keccak256(
            abi.encodePacked(
                type(ERC1967Proxy).creationCode, abi.encode(address(accountImplementation), _initCall(ownerInitData))
            )
        );
        return Create2.computeAddress(_salt(ownerInitData, salt), initCodeHash);
    }

    // --------------------------------------------------------------------- EntryPoint stake (factory owner)

    function addStake(uint32 unstakeDelaySec) external payable onlyOwner {
        entryPoint.addStake{value: msg.value}(unstakeDelaySec);
    }

    function unlockStake() external onlyOwner {
        entryPoint.unlockStake();
    }

    function withdrawStake(address payable to) external onlyOwner {
        entryPoint.withdrawStake(to);
    }

    function _salt(bytes calldata ownerInitData, uint256 salt) private pure returns (bytes32) {
        return keccak256(abi.encode(keccak256(ownerInitData), salt));
    }

    function _initCall(bytes calldata ownerInitData) private view returns (bytes memory) {
        return abi.encodeCall(AgentAccount.initialize, (ownerValidator, ownerInitData));
    }
}
