// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {IRecoverableAccount} from "../interfaces/IAgentAccount.sol";
import {IERC7579Module, MODULE_TYPE_EXECUTOR} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {SignatureChecker} from "@openzeppelin/contracts/utils/cryptography/SignatureChecker.sol";

/// @title RecoveryExecutor
/// @notice Replaces the lost owner passkey of an AgentAccount: M of N guardians sign the new owner data, everyone can
///         see it for the account's delay, the owner can cancel it, and only then it takes effect. See ADR-055.
///
/// What guardians can and cannot do:
///  * The only effect on the account is `recoverOwner(newOwnerInitData)`: no execution, no module change, no spending.
///  * Every approval is bound to chain, module, account, the exact new owner data and the account's nonce, and expires.
///  * The owner cancels or reconfigures through `configureModule`, which works while the account is paused.
///  * This recovers a LOST passkey. Whoever holds a STOLEN one can cancel, or remove this module.
///
/// Installing it is the owner's opt-in. Configuration and requests are keyed by the calling account.
contract RecoveryExecutor is IERC7579Module, EIP712 {
    struct Config {
        address[] guardians; // strictly ascending
        uint8 threshold;
        uint32 delay;
    }

    struct Recovery {
        bytes32 ownerDataHash;
        uint64 readyAt;
        uint64 expiresAt;
    }

    event GuardiansSet(address indexed account, address[] guardians, uint8 threshold, uint32 delay);
    event GuardiansRemoved(address indexed account);
    /// @notice `ownerInitData` is public on purpose: the owner and the guardians can check what is about to happen.
    event RecoveryStarted(address indexed account, uint256 indexed nonce, bytes ownerInitData, uint64 readyAt);
    event RecoveryCancelled(address indexed account);
    event RecoveryExecuted(address indexed account, bytes32 ownerDataHash);

    error AlreadyInitialized(address account);
    error NotInitialized(address account);
    error InvalidGuardians();
    error InvalidThreshold(uint256 threshold);
    error InvalidDelay(uint256 delay);
    error SignatureExpired(uint256 deadline);
    error InvalidSignatures();
    error RecoveryPending(uint64 expiresAt);
    error NoRecovery(address account);
    error RecoveryNotReady(uint64 readyAt);
    error RecoveryExpired(uint64 expiresAt);
    error WrongOwnerData();

    uint256 public constant MAX_GUARDIANS = 16;
    uint256 public constant MIN_DELAY = 1 days;
    uint256 public constant MAX_DELAY = 60 days;
    /// @notice How long a recovery can be executed once its delay is over.
    uint256 public constant EXECUTION_WINDOW = 14 days;

    bytes32 public constant RECOVER_TYPEHASH =
        keccak256("Recover(address account,bytes32 ownerDataHash,uint256 nonce,uint256 deadline)");
    bytes32 public constant CANCEL_TYPEHASH =
        keccak256("CancelRecovery(address account,uint256 nonce,uint256 deadline)");

    mapping(address account => Config) private _configs;
    mapping(address account => Recovery) private _recoveries;
    /// @notice Part of every guardian signature. Never reset, not even by uninstalling, so no signature works twice.
    mapping(address account => uint256) public nonceOf;

    constructor() EIP712("AgentRail RecoveryExecutor", "1") {}

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 module and owner configuration (msg.sender = account)
    // ------------------------------------------------------------------------------------------------

    /// @param data abi.encode(address[] guardians, uint8 threshold, uint32 delay)
    function onInstall(bytes calldata data) external {
        if (isInitialized(msg.sender)) revert AlreadyInitialized(msg.sender);
        _configure(msg.sender, data);
    }

    function onUninstall(bytes calldata) external {
        if (!isInitialized(msg.sender)) revert NotInitialized(msg.sender);
        _invalidate(msg.sender);
        delete _configs[msg.sender];
        emit GuardiansRemoved(msg.sender);
    }

    function isModuleType(uint256 moduleTypeId) external pure returns (bool) {
        return moduleTypeId == MODULE_TYPE_EXECUTOR;
    }

    /// @notice Replace guardians, threshold and delay. Cancels a pending recovery and voids collected signatures.
    function setGuardians(bytes calldata data) external {
        if (!isInitialized(msg.sender)) revert NotInitialized(msg.sender);
        _invalidate(msg.sender);
        _configure(msg.sender, data);
    }

    /// @notice The owner is still there: stop the recovery and void collected signatures.
    function cancelRecovery() external {
        if (!isInitialized(msg.sender)) revert NotInitialized(msg.sender);
        _invalidate(msg.sender);
    }

    // ------------------------------------------------------------------------------------------------
    // Guardians
    // ------------------------------------------------------------------------------------------------

    /// @notice Start the delay for a new owner. Anyone may submit the guardians' signatures.
    /// @param signers Guardians that signed, strictly ascending.
    function startRecovery(
        address account,
        bytes calldata ownerInitData,
        uint256 deadline,
        address[] calldata signers,
        bytes[] calldata signatures
    ) external {
        Recovery memory pending = _recoveries[account];
        if (block.timestamp <= pending.expiresAt) revert RecoveryPending(pending.expiresAt);
        uint256 nonce = nonceOf[account]++;
        bytes32 ownerDataHash = keccak256(ownerInitData);
        _checkQuorum(
            account,
            keccak256(abi.encode(RECOVER_TYPEHASH, account, ownerDataHash, nonce, deadline)),
            deadline,
            signers,
            signatures
        );
        // checked now, so that a typo does not cost the whole delay
        if (!IRecoverableAccount(account).isValidOwnerInitData(ownerInitData)) revert WrongOwnerData();
        uint64 readyAt = uint64(block.timestamp + _configs[account].delay);
        _recoveries[account] = Recovery(ownerDataHash, readyAt, uint64(readyAt + EXECUTION_WINDOW));
        emit RecoveryStarted(account, nonce, ownerInitData, readyAt);
    }

    /// @notice Guardians withdraw a recovery they started, e.g. for the wrong key.
    function cancelByGuardians(
        address account,
        uint256 deadline,
        address[] calldata signers,
        bytes[] calldata signatures
    ) external {
        if (!_hasRecovery(account)) revert NoRecovery(account);
        _checkQuorum(
            account,
            keccak256(abi.encode(CANCEL_TYPEHASH, account, nonceOf[account], deadline)),
            deadline,
            signers,
            signatures
        );
        _invalidate(account);
    }

    /// @notice After the delay, anyone may finish the recovery. The account ends up paused with the new owner.
    function executeRecovery(address account, bytes calldata ownerInitData) external {
        if (!_hasRecovery(account)) revert NoRecovery(account);
        Recovery memory r = _recoveries[account];
        if (block.timestamp < r.readyAt) revert RecoveryNotReady(r.readyAt);
        if (block.timestamp > r.expiresAt) revert RecoveryExpired(r.expiresAt);
        if (keccak256(ownerInitData) != r.ownerDataHash) revert WrongOwnerData();
        delete _recoveries[account];
        emit RecoveryExecuted(account, r.ownerDataHash);
        IRecoverableAccount(account).recoverOwner(ownerInitData);
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    function isInitialized(address account) public view returns (bool) {
        return _configs[account].threshold != 0;
    }

    function configOf(address account) external view returns (Config memory) {
        return _configs[account];
    }

    /// @notice The pending recovery; all zero if there is none.
    function recoveryOf(address account) external view returns (Recovery memory) {
        return _recoveries[account];
    }

    function recoverDigest(address account, bytes32 ownerDataHash, uint256 deadline) external view returns (bytes32) {
        return
            _hashTypedDataV4(
                keccak256(abi.encode(RECOVER_TYPEHASH, account, ownerDataHash, nonceOf[account], deadline))
            );
    }

    function cancelDigest(address account, uint256 deadline) external view returns (bytes32) {
        return _hashTypedDataV4(keccak256(abi.encode(CANCEL_TYPEHASH, account, nonceOf[account], deadline)));
    }

    // ------------------------------------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------------------------------------

    function _configure(address account, bytes calldata data) private {
        (address[] memory guardians, uint8 threshold, uint32 delay) = abi.decode(data, (address[], uint8, uint32));
        if (guardians.length == 0 || guardians.length > MAX_GUARDIANS) revert InvalidGuardians();
        if (threshold == 0 || threshold > guardians.length) revert InvalidThreshold(threshold);
        if (delay < MIN_DELAY || delay > MAX_DELAY) revert InvalidDelay(delay);
        address last = address(0);
        for (uint256 i; i < guardians.length; ++i) {
            // ascending from address(0): no zero address, no guardian counted twice; the lost owner can't be one
            if (guardians[i] <= last || guardians[i] == account) revert InvalidGuardians();
            last = guardians[i];
        }
        _configs[account] = Config(guardians, threshold, delay);
        emit GuardiansSet(account, guardians, threshold, delay);
    }

    function _hasRecovery(address account) private view returns (bool) {
        return _recoveries[account].expiresAt != 0;
    }

    function _invalidate(address account) private {
        ++nonceOf[account];
        if (!_hasRecovery(account)) return;
        delete _recoveries[account];
        emit RecoveryCancelled(account);
    }

    function _checkQuorum(
        address account,
        bytes32 structHash,
        uint256 deadline,
        address[] calldata signers,
        bytes[] calldata signatures
    ) private view {
        Config storage c = _configs[account];
        if (c.threshold == 0) revert NotInitialized(account);
        if (block.timestamp > deadline) revert SignatureExpired(deadline);
        if (signers.length != signatures.length || signers.length < c.threshold) revert InvalidSignatures();
        bytes32 digest = _hashTypedDataV4(structHash);
        address[] memory guardians = c.guardians;
        uint256 g = 0;
        for (uint256 i; i < signers.length; ++i) {
            // both lists ascend, so one pass finds every signer and rejects repeats and strangers
            while (g < guardians.length && guardians[g] != signers[i]) ++g;
            if (g == guardians.length) revert InvalidSignatures();
            ++g;
            if (!SignatureChecker.isValidSignatureNow(signers[i], digest, signatures[i])) revert InvalidSignatures();
        }
    }
}
