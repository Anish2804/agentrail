// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

/// @title IAgentAccount
/// @notice AgentRail-specific surface of the AgentAccount on top of ERC-4337 / ERC-7579 / ERC-1271.
interface IAgentAccount {
    /// @notice Emitted when the kill switch changes state.
    event PausedSet(bool paused);

    /// @notice Emitted when the owner sends a configuration call to an installed module.
    event ModuleConfigured(address indexed module, bytes4 indexed selector);

    error NotEntryPoint();
    error NotInstalledExecutor(address caller);
    error AccountPaused();
    error UnsupportedExecutionMode(bytes32 mode);
    error ForbiddenExecutionTarget(address target);
    error CannotUninstallOwnerValidator();
    error HookAlreadyInstalled(address existingHook);
    error InvalidOwnerValidator(address validator);
    error InvalidExecuteCall();
    error ValidatorNotInstalled(address validator);

    /// @notice True while the kill switch is engaged: no execution, no ERC-1271 signature is valid,
    ///         and only owner-validated administrative UserOperations pass validation.
    function isPaused() external view returns (bool);

    /// @notice The privileged validator (passkey owner). Only UserOps it validates may call admin functions.
    function ownerValidator() external view returns (address);

    /// @notice The global ERC-7579 hook (address(0) if none).
    function hook() external view returns (address);

    /// @notice Engage or release the kill switch. Admin: only reachable through an owner-validated UserOp.
    function setPaused(bool paused) external;

    /// @notice Forward a configuration call to an installed module (e.g. grant/revoke a session key).
    ///         Admin: only reachable through an owner-validated UserOp; allowed while paused.
    function configureModule(address module, bytes calldata data) external returns (bytes memory result);
}

/// @notice Implemented by validators that can serve as an AgentAccount owner validator.
interface IOwnerValidator {
    /// @notice Returns true if `initData` would be accepted by `onInstall`.
    function isValidInitData(bytes calldata initData) external view returns (bool);

    /// @notice Replace the calling account's owner credential; `data` as in `onInstall`.
    function rotatePasskey(bytes calldata data) external;
}

/// @notice What the recovery module needs from an account (ADR-055).
interface IRecoverableAccount {
    /// @notice Emitted when guardians replaced the owner. The account is paused at that point.
    event OwnerRecovered(address indexed recoveryModule);

    error NotRecoveryModule(address caller);

    /// @notice Replace the owner credential and engage the kill switch. Only the account's one recovery module, and
    ///         only while the owner has it installed.
    function recoverOwner(bytes calldata ownerInitData) external;

    /// @notice True if `recoverOwner` would accept this data.
    function isValidOwnerInitData(bytes calldata ownerInitData) external view returns (bool);
}

/// @notice Implemented by every non-owner validator (e.g. session keys). The account calls it during
///         `executeUserOp`, in the execution phase where TIMESTAMP and arbitrary storage are allowed, before running
///         the execution. It must revert if the operation is no longer allowed (session revoked or expired between
///         validation and execution, rolling daily limit or daily transaction count exceeded). See ADR-026.
interface IExecutionGuard {
    /// @param validatorSignature The UserOp signature with the 20-byte validator prefix removed.
    /// @param executeCall The inner `execute(mode, executionCalldata)` call (selector included).
    function onExecuteUserOp(bytes calldata validatorSignature, bytes calldata executeCall) external;
}
