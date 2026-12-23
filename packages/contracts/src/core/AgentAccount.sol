// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {IAgentAccount, IExecutionGuard, IOwnerValidator, IRecoverableAccount} from "../interfaces/IAgentAccount.sol";
import {ExecuteCallLib} from "../libraries/ExecuteCallLib.sol";
import {
    CallType,
    ERC7579Utils,
    ExecType,
    Execution,
    Mode,
    ModePayload,
    ModeSelector
} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {IERC1271} from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import {
    IAccount,
    IAccountExecute,
    IEntryPoint,
    PackedUserOperation
} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {
    IERC7579AccountConfig,
    IERC7579Execution,
    IERC7579Hook,
    IERC7579Module,
    IERC7579ModuleConfig,
    IERC7579Validator,
    MODULE_TYPE_EXECUTOR,
    MODULE_TYPE_HOOK,
    MODULE_TYPE_VALIDATOR
} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {Initializable} from "@openzeppelin/contracts/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts/proxy/utils/UUPSUpgradeable.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {EnumerableSet} from "@openzeppelin/contracts/utils/structs/EnumerableSet.sol";

/// @title AgentAccount
/// @notice ERC-4337 v0.7 / ERC-7579 / ERC-1271 modular smart account for AI agents.
///
/// Security model (see docs/DECISIONS.md ADR-018):
///  * The first 20 bytes of every signature select an installed validator. The rest is passed to it.
///  * `ownerValidator` (the passkey) is the only validator whose UserOps may call admin functions
///    (install/uninstall modules, configure modules, pause/unpause, upgrade). The account enforces this
///    itself during validation, independent of what any validator checks.
///  * `execute` / `executeFromExecutor` may never target the account itself, address(0) (which OZ
///    ERC7579Utils maps to the account) or any installed module, so neither an agent session key nor an
///    executor can reach admin functions or module configuration through an execution.
///  * Kill switch: while paused nothing executes, ERC-1271 returns 0xffffffff for every signature, and
///    only owner-validated admin UserOps validate. Pausing never passes through the hook, so a faulty hook
///    cannot block the kill switch.
///  * Every execution and module install passes through the global hook (preCheck/postCheck).
///    Uninstalling modules bypasses the hook so the owner can always remove a faulty hook.
///  * Non-owner validators (session keys) may only authorize `executeUserOp(execute(...))`. In the execution
///    phase the account calls the validator's `onExecuteUserOp` guard first, so the validator re-checks the live
///    session and enforces rolling 24h limits where TIMESTAMP is allowed (ADR-008, ADR-026).
///  * Recovery: one module, fixed in the implementation, may replace the owner credential, and only while the owner
///    has it installed. Every other executor stays without any admin power (ADR-055).
///  * Supported modes: call type single (0x00) / batch (0x01); exec type default (0x00) / try (0x01);
///    mode selector and payload must be zero. Delegatecall and staticcall are not supported.
contract AgentAccount is
    IAccount,
    IAccountExecute,
    IERC7579Execution,
    IERC7579AccountConfig,
    IERC7579ModuleConfig,
    IERC1271,
    IERC165,
    IAgentAccount,
    IRecoverableAccount,
    Initializable,
    UUPSUpgradeable
{
    using EnumerableSet for EnumerableSet.AddressSet;

    /// @custom:storage-location erc7201:agentrail.storage.AgentAccount
    struct AccountStorage {
        EnumerableSet.AddressSet validators;
        EnumerableSet.AddressSet executors;
        address hook;
        address ownerValidator;
        bool paused;
    }

    /// @dev keccak256(abi.encode(uint256(keccak256("agentrail.storage.AgentAccount")) - 1)) & ~bytes32(uint256(0xff))
    bytes32 private constant STORAGE_LOCATION = 0x81046e205f22533316e0e2a76d0b65e55655619e7d0268fb3bfe5e5216d3fe00;

    string private constant ACCOUNT_ID = "agentrail.agentaccount.0.3.0";
    uint256 private constant SIG_VALIDATION_FAILED = 1;
    bytes4 private constant ERC1271_MAGIC = IERC1271.isValidSignature.selector;
    bytes4 private constant ERC1271_INVALID = 0xffffffff;

    /// @notice The canonical ERC-4337 v0.7 EntryPoint this account trusts.
    IEntryPoint public immutable entryPoint;

    /// @notice The only module that may call {recoverOwner}, once the owner has installed it.
    address public immutable recoveryModule;

    modifier onlyEntryPoint() {
        if (msg.sender != address(entryPoint)) revert NotEntryPoint();
        _;
    }

    /// @dev Authorization runs before the hook so unauthorized callers can never trigger hook side effects.
    modifier onlyInstalledExecutor() {
        if (!_s().executors.contains(msg.sender)) revert NotInstalledExecutor(msg.sender);
        _;
    }

    modifier whenNotPaused() {
        if (_s().paused) revert AccountPaused();
        _;
    }

    /// @dev Calls the global hook around the function body (payable entrypoints). The hook address is cached
    ///      so installing a hook inside the body does not trigger a postCheck without a matching preCheck.
    modifier withHookPayable() {
        (address h, bytes memory hookData) = _preCheck(msg.value);
        _;
        _postCheck(h, hookData);
    }

    /// @dev Same as {withHookPayable} for non-payable functions (msg.value is always zero there).
    modifier withHook() {
        (address h, bytes memory hookData) = _preCheck(0);
        _;
        _postCheck(h, hookData);
    }

    constructor(IEntryPoint entryPoint_, address recoveryModule_) {
        entryPoint = entryPoint_;
        recoveryModule = recoveryModule_;
        _disableInitializers();
    }

    /// @notice Initializes a proxy: installs the owner validator. Called atomically by the factory.
    function initialize(address ownerValidator_, bytes calldata ownerInitData) external initializer {
        if (ownerValidator_.code.length == 0) revert InvalidOwnerValidator(ownerValidator_);
        AccountStorage storage $ = _s();
        $.ownerValidator = ownerValidator_;
        _installModule(MODULE_TYPE_VALIDATOR, ownerValidator_, ownerInitData);
    }

    receive() external payable {}

    // ------------------------------------------------------------------------------------------------
    // ERC-4337
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IAccount
    function validateUserOp(PackedUserOperation calldata userOp, bytes32 userOpHash, uint256 missingAccountFunds)
        external
        onlyEntryPoint
        returns (uint256 validationData)
    {
        validationData = _validateUserOp(userOp, userOpHash);
        if (missingAccountFunds != 0) {
            // Result intentionally ignored: the EntryPoint verifies the deposit itself (standard 4337 pattern).
            assembly ("memory-safe") {
                pop(call(gas(), caller(), missingAccountFunds, 0, 0, 0, 0))
            }
        }
    }

    function _validateUserOp(PackedUserOperation calldata userOp, bytes32 userOpHash) private returns (uint256) {
        if (userOp.signature.length < 20) return SIG_VALIDATION_FAILED;
        address validator = address(bytes20(userOp.signature[:20]));
        AccountStorage storage $ = _s();
        if (!$.validators.contains(validator)) return SIG_VALIDATION_FAILED;
        if (!_isCallAllowed(userOp.callData, validator == $.ownerValidator, $.paused)) return SIG_VALIDATION_FAILED;

        // ERC-7579: sanitize the validator-selection prefix before handing the op to the validator.
        PackedUserOperation memory op = userOp;
        op.signature = userOp.signature[20:];
        return IERC7579Validator(validator).validateUserOp(op, userOpHash);
    }

    /// @dev Account-level authorization of the UserOp's top-level call, independent of the validator.
    ///      Owner: admin selectors, `execute`, `executeUserOp(execute(...))`. Others: only `executeUserOp(execute(...))`,
    ///      so their execution always passes through the validator's execution guard. Nothing but admin while paused.
    function _isCallAllowed(bytes calldata callData, bool isOwner, bool paused) private pure returns (bool) {
        if (callData.length < 4) return false;
        bytes4 selector = bytes4(callData[:4]);
        if (_isAdminSelector(selector)) return isOwner;
        if (paused) return false;
        if (selector == IERC7579Execution.execute.selector) return isOwner;
        if (selector == IAccountExecute.executeUserOp.selector) {
            // Only well-formedness matters here; the validator and executeUserOp decode the same bytes themselves.
            // slither-disable-next-line unused-return
            (bool ok,,) = ExecuteCallLib.tryDecode(callData[4:]);
            return ok;
        }
        return false;
    }

    function _isAdminSelector(bytes4 selector) private pure returns (bool) {
        return selector == IERC7579ModuleConfig.installModule.selector
            || selector == IERC7579ModuleConfig.uninstallModule.selector || selector == IAgentAccount.setPaused.selector
            || selector == IAgentAccount.configureModule.selector
            || selector == UUPSUpgradeable.upgradeToAndCall.selector;
    }

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 execution
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579Execution
    function execute(bytes32 mode, bytes calldata executionCalldata)
        external
        payable
        onlyEntryPoint
        whenNotPaused
        withHookPayable
    {
        _execute(mode, executionCalldata);
    }

    // Hook and guard run before execution by design. onlyEntryPoint + EntryPoint.handleOps nonReentrant: no re-entry
    // into any account entrypoint is possible from them. Triage: docs/security/slither-phase2.md (S2-1).
    /// @inheritdoc IAccountExecute
    /// @dev Called by EntryPoint v0.7 when the UserOp's callData starts with this selector; the rest of callData is an
    ///      `execute(mode, executionCalldata)` call. For a non-owner validator, its execution guard runs first.
    // slither-disable-next-line reentrancy-no-eth
    function executeUserOp(PackedUserOperation calldata userOp, bytes32)
        external
        onlyEntryPoint
        whenNotPaused
        withHook
    {
        bytes calldata executeCall = userOp.callData[4:];
        (bool ok, bytes32 mode, bytes calldata executionCalldata) = ExecuteCallLib.tryDecode(executeCall);
        if (!ok) revert InvalidExecuteCall();
        AccountStorage storage $ = _s();
        address validator = address(bytes20(userOp.signature[:20]));
        // The owner may uninstall a validator in an earlier op of the same bundle (validation runs first).
        if (!$.validators.contains(validator)) revert ValidatorNotInstalled(validator);
        if (validator != $.ownerValidator) {
            IExecutionGuard(validator).onExecuteUserOp(userOp.signature[20:], executeCall);
        }
        _execute(mode, executionCalldata);
    }

    /// @inheritdoc IERC7579Execution
    function executeFromExecutor(bytes32 mode, bytes calldata executionCalldata)
        external
        payable
        onlyInstalledExecutor
        whenNotPaused
        withHookPayable
        returns (bytes[] memory returnData)
    {
        return _execute(mode, executionCalldata);
    }

    function _execute(bytes32 mode, bytes calldata executionCalldata) private returns (bytes[] memory) {
        if (!supportsExecutionMode(mode)) revert UnsupportedExecutionMode(mode);
        // Selector/payload were already validated by supportsExecutionMode.
        // slither-disable-next-line unused-return
        (CallType callType, ExecType execType,,) = ERC7579Utils.decodeMode(Mode.wrap(mode));
        if (callType == ERC7579Utils.CALLTYPE_SINGLE) {
            // Only the target is needed for the admin-isolation check.
            // slither-disable-next-line unused-return
            (address target,,) = ERC7579Utils.decodeSingle(executionCalldata);
            _checkTarget(target);
            return ERC7579Utils.execSingle(executionCalldata, execType);
        }
        Execution[] calldata batch = ERC7579Utils.decodeBatch(executionCalldata);
        for (uint256 i; i < batch.length; ++i) {
            _checkTarget(batch[i].target);
        }
        return ERC7579Utils.execBatch(executionCalldata, execType);
    }

    /// @dev Executions may not reach the account itself or any installed module (admin isolation).
    function _checkTarget(address target) private view {
        AccountStorage storage $ = _s();
        if (
            target == address(this) || target == address(0) || $.validators.contains(target)
                || $.executors.contains(target) || target == $.hook
        ) revert ForbiddenExecutionTarget(target);
    }

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 account config
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579AccountConfig
    function accountId() external pure returns (string memory) {
        return ACCOUNT_ID;
    }

    /// @inheritdoc IERC7579AccountConfig
    function supportsExecutionMode(bytes32 encodedMode) public pure returns (bool) {
        (CallType callType, ExecType execType, ModeSelector selector, ModePayload payload) =
            ERC7579Utils.decodeMode(Mode.wrap(encodedMode));
        bool callOk = callType == ERC7579Utils.CALLTYPE_SINGLE || callType == ERC7579Utils.CALLTYPE_BATCH;
        bool execOk = execType == ERC7579Utils.EXECTYPE_DEFAULT || execType == ERC7579Utils.EXECTYPE_TRY;
        // The 4 "unused" bytes (2..5) are reserved by ERC-7579: require them to be zero too.
        bool unusedZero = (encodedMode & bytes32(uint256(0xffffffff) << 208)) == 0;
        return callOk && execOk && unusedZero && ModeSelector.unwrap(selector) == bytes4(0)
            && ModePayload.unwrap(payload) == bytes22(0);
    }

    /// @inheritdoc IERC7579AccountConfig
    function supportsModule(uint256 moduleTypeId) public pure returns (bool) {
        return moduleTypeId == MODULE_TYPE_VALIDATOR || moduleTypeId == MODULE_TYPE_EXECUTOR
            || moduleTypeId == MODULE_TYPE_HOOK;
    }

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 module config (admin)
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579ModuleConfig
    // Hook runs before effects by design (ERC-7579 preCheck). Re-entry is not possible: every mutating entrypoint is
    // onlyEntryPoint (EntryPoint.handleOps is nonReentrant) except executeFromExecutor, reachable only by owner-installed
    // executors. Triage: docs/security/slither-phase1.md (S1-1).
    // slither-disable-next-line reentrancy-no-eth
    function installModule(uint256 moduleTypeId, address module, bytes calldata initData)
        external
        onlyEntryPoint
        withHook
    {
        _installModule(moduleTypeId, module, initData);
    }

    /// @inheritdoc IERC7579ModuleConfig
    /// @dev Deliberately bypasses the hook so the owner can always remove a faulty or malicious hook.
    function uninstallModule(uint256 moduleTypeId, address module, bytes calldata deInitData) external onlyEntryPoint {
        AccountStorage storage $ = _s();
        if (moduleTypeId == MODULE_TYPE_VALIDATOR) {
            if (module == $.ownerValidator) revert CannotUninstallOwnerValidator();
            if (!$.validators.remove(module)) revert ERC7579Utils.ERC7579UninstalledModule(moduleTypeId, module);
        } else if (moduleTypeId == MODULE_TYPE_EXECUTOR) {
            if (!$.executors.remove(module)) revert ERC7579Utils.ERC7579UninstalledModule(moduleTypeId, module);
        } else if (moduleTypeId == MODULE_TYPE_HOOK) {
            if (module != $.hook || module == address(0)) {
                revert ERC7579Utils.ERC7579UninstalledModule(moduleTypeId, module);
            }
            $.hook = address(0);
        } else {
            revert ERC7579Utils.ERC7579UnsupportedModuleType(moduleTypeId);
        }
        IERC7579Module(module).onUninstall(deInitData);
        emit ModuleUninstalled(moduleTypeId, module);
    }

    /// @inheritdoc IERC7579ModuleConfig
    function isModuleInstalled(uint256 moduleTypeId, address module, bytes calldata) external view returns (bool) {
        AccountStorage storage $ = _s();
        if (moduleTypeId == MODULE_TYPE_VALIDATOR) return $.validators.contains(module);
        if (moduleTypeId == MODULE_TYPE_EXECUTOR) return $.executors.contains(module);
        if (moduleTypeId == MODULE_TYPE_HOOK) return module != address(0) && module == $.hook;
        return false;
    }

    function _installModule(uint256 moduleTypeId, address module, bytes calldata initData) private {
        if (!supportsModule(moduleTypeId)) revert ERC7579Utils.ERC7579UnsupportedModuleType(moduleTypeId);
        if (!IERC7579Module(module).isModuleType(moduleTypeId)) {
            revert ERC7579Utils.ERC7579MismatchedModuleTypeId(moduleTypeId, module);
        }
        AccountStorage storage $ = _s();
        if (moduleTypeId == MODULE_TYPE_VALIDATOR) {
            if (!$.validators.add(module)) revert ERC7579Utils.ERC7579AlreadyInstalledModule(moduleTypeId, module);
        } else if (moduleTypeId == MODULE_TYPE_EXECUTOR) {
            if (!$.executors.add(module)) revert ERC7579Utils.ERC7579AlreadyInstalledModule(moduleTypeId, module);
        } else {
            if ($.hook != address(0)) revert HookAlreadyInstalled($.hook);
            $.hook = module;
        }
        IERC7579Module(module).onInstall(initData);
        emit ModuleInstalled(moduleTypeId, module);
    }

    // ------------------------------------------------------------------------------------------------
    // AgentRail admin
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IAgentAccount
    /// @dev Never passes through the hook: the kill switch must not be blockable.
    function setPaused(bool paused_) external onlyEntryPoint {
        _s().paused = paused_;
        emit PausedSet(paused_);
    }

    /// @inheritdoc IAgentAccount
    // Hook runs before effects by design (ERC-7579 preCheck). Re-entry is not possible: every mutating entrypoint is
    // onlyEntryPoint (EntryPoint.handleOps is nonReentrant) except executeFromExecutor, reachable only by owner-installed
    // executors. Triage: docs/security/slither-phase1.md (S1-1).
    // slither-disable-next-line reentrancy-no-eth
    function configureModule(address module, bytes calldata data)
        external
        onlyEntryPoint
        withHook
        returns (bytes memory result)
    {
        AccountStorage storage $ = _s();
        if (
            module == address(0)
                || (!$.validators.contains(module) && !$.executors.contains(module) && module != $.hook)
        ) revert ERC7579Utils.ERC7579UninstalledModule(0, module);
        bool ok;
        (ok, result) = module.call(data);
        if (!ok) {
            assembly ("memory-safe") {
                revert(add(result, 0x20), mload(result))
            }
        }
        emit ModuleConfigured(module, data.length >= 4 ? bytes4(data[:4]) : bytes4(0));
    }

    /// @inheritdoc IRecoverableAccount
    /// @dev Bypasses the hook like {setPaused}: a faulty hook must not lock out the new owner. Pauses because the lost
    ///      device may have left agent keys behind that the new owner has not reviewed.
    function recoverOwner(bytes calldata ownerInitData) external {
        AccountStorage storage $ = _s();
        if (msg.sender != recoveryModule || !$.executors.contains(msg.sender)) revert NotRecoveryModule(msg.sender);
        $.paused = true;
        emit PausedSet(true);
        emit OwnerRecovered(msg.sender);
        IOwnerValidator($.ownerValidator).rotatePasskey(ownerInitData);
    }

    /// @inheritdoc IRecoverableAccount
    function isValidOwnerInitData(bytes calldata ownerInitData) external view returns (bool) {
        return IOwnerValidator(_s().ownerValidator).isValidInitData(ownerInitData);
    }

    /// @dev UUPS: upgrades are admin operations (owner-validated UserOps only, see `_isAdminSelector`).
    function _authorizeUpgrade(address) internal view override onlyEntryPoint {}

    // ------------------------------------------------------------------------------------------------
    // ERC-1271
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC1271
    /// @dev Returns 0xffffffff while paused, for unknown validators, and when the validator call fails.
    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4) {
        AccountStorage storage $ = _s();
        if ($.paused || signature.length < 20) return ERC1271_INVALID;
        address validator = address(bytes20(signature[:20]));
        if (!$.validators.contains(validator)) return ERC1271_INVALID;
        try IERC7579Validator(validator).isValidSignatureWithSender(msg.sender, hash, signature[20:]) returns (
            bytes4 result
        ) {
            return result == ERC1271_MAGIC ? ERC1271_MAGIC : ERC1271_INVALID;
        } catch {
            return ERC1271_INVALID;
        }
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IAgentAccount
    function isPaused() external view returns (bool) {
        return _s().paused;
    }

    /// @inheritdoc IAgentAccount
    function ownerValidator() external view returns (address) {
        return _s().ownerValidator;
    }

    /// @inheritdoc IAgentAccount
    function hook() external view returns (address) {
        return _s().hook;
    }

    /// @notice All installed validators.
    function validators() external view returns (address[] memory) {
        return _s().validators.values();
    }

    /// @notice All installed executors.
    function executors() external view returns (address[] memory) {
        return _s().executors.values();
    }

    /// @inheritdoc IERC165
    function supportsInterface(bytes4 interfaceId) external pure returns (bool) {
        return interfaceId == type(IERC165).interfaceId || interfaceId == type(IERC1271).interfaceId
            || interfaceId == type(IAccount).interfaceId || interfaceId == type(IAccountExecute).interfaceId
            || interfaceId == type(IERC7579Execution).interfaceId
            || interfaceId == type(IERC7579AccountConfig).interfaceId
            || interfaceId == type(IERC7579ModuleConfig).interfaceId;
    }

    function _preCheck(uint256 value) private returns (address h, bytes memory hookData) {
        h = _s().hook;
        if (h != address(0)) hookData = IERC7579Hook(h).preCheck(msg.sender, value, msg.data);
    }

    function _postCheck(address h, bytes memory hookData) private {
        if (h != address(0)) IERC7579Hook(h).postCheck(hookData);
    }

    function _s() private pure returns (AccountStorage storage $) {
        assembly ("memory-safe") {
            $.slot := STORAGE_LOCATION
        }
    }
}
