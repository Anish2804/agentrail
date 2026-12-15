// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {IExecutionGuard} from "../interfaces/IAgentAccount.sol";
import {ExecuteCallLib} from "../libraries/ExecuteCallLib.sol";
import {RollingWindow} from "../libraries/RollingWindow.sol";
import {ERC7579Utils, Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {IERC1271} from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import {IAccountExecute, PackedUserOperation} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {IERC7579Validator, MODULE_TYPE_VALIDATOR} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";

/// @notice EIP-712 domain separator getter exposed by USDC (FiatToken) and MockUSDC.
interface IDomainSeparator {
    function DOMAIN_SEPARATOR() external view returns (bytes32);
}

/// @title SessionKeyValidator
/// @notice Scoped, revocable secp256k1 session keys for AI agents (ERC-7579 validator, never the owner validator).
///
/// A session lets one agent key do exactly this, and nothing else:
///   * pay `token` with `transfer(to, amount)` to allowlisted recipients, at most `maxPerTx` per UserOp;
///   * call allowlisted (target, selector) pairs with zero value;
///   * at most `dailyLimit` token outflow and `maxTxPerDay` operations in any rolling 24 hours;
///   * only between `validAfter` and `validUntil`; never after `revokeSession`, uninstall, or while the account is paused.
///
/// Where each rule is enforced (ERC-7562, ADR-008 / ADR-026):
///   validation (`validateUserOp`): signature, session active, call shape, allowlists, per-tx cap; time bounds go into
///     validationData. Only account-associated storage is read (every mapping is keyed by the account last) and
///     TIMESTAMP is never used.
///   execution (`onExecuteUserOp`, called by the account before executing): session still active and inside its
///     window, the same policy re-checked on the same bytes, then rolling 24h amount and count recorded.
///   ERC-1271 (`isValidSignatureWithSender`, x402 / ERC-3009): only if the session has `allow1271`; the signature
///     carries the TransferWithAuthorization preimage so token, payer, recipient, amount and validity can be checked
///     (ADR-009). A static call cannot record spend, so the daily budget is enforced through the ERC-3009 nonce
///     (ADR-036): it must be `x402Nonce(account, signer, day, slot)` for the current UTC day and a slot below
///     `maxTxPerDay`, and each payment is at most `x402PerPaymentCap` = min(maxPerTx, dailyLimit / maxTxPerDay).
///     The token's own used-nonce map then caps 1271 payments at maxTxPerDay and dailyLimit per day. This budget is
///     separate from the UserOp rolling window (a session can spend up to dailyLimit on each path).
///
/// Signatures (after the account strips its 20-byte validator prefix):
///   UserOp:  signer (20) || ECDSA signature over toEthSignedMessageHash(userOpHash) (65)
///   1271:    signer (20) || ECDSA signature over replaySafeHash(account, hash) (65)
///            || abi.encode(from, to, value, validAfter, validBefore, nonce) (192) || abi.encode(slot) (32)
contract SessionKeyValidator is IERC7579Validator, IExecutionGuard {
    using RollingWindow for RollingWindow.Window;

    struct SessionConfig {
        uint48 validAfter;
        uint48 validUntil;
        /// @dev Token the session may pay with (`transfer` only). address(0): no token payments.
        address token;
        uint128 maxPerTx;
        uint128 dailyLimit;
        uint32 maxTxPerDay;
        bool allow1271;
    }

    struct CallPermission {
        address target;
        bytes4 selector;
    }

    struct Session {
        // slot 0
        uint48 validAfter;
        uint48 validUntil;
        address token;
        // slot 1
        uint128 maxPerTx;
        uint128 dailyLimit;
        // slot 2
        uint32 maxTxPerDay;
        bool allow1271;
        bool enabled;
        uint64 nonce;
        uint64 accountEpoch;
    }

    event SessionEnabled(
        address indexed account, address indexed signer, bytes32 indexed sessionId, SessionConfig config
    );
    event SessionRevoked(address indexed account, address indexed signer, bytes32 indexed sessionId);
    event SessionSpend(
        address indexed account, address indexed signer, uint256 amount, uint256 windowSum, uint256 windowCount
    );

    error InvalidSessionConfig();
    error InvalidPermission(address target);
    error SessionNotActive(address signer);
    error SessionPolicyViolation();
    error TooManyEntries();

    uint256 private constant SIG_VALIDATION_FAILED = 1;
    uint256 public constant MAX_TX_PER_DAY_LIMIT = 256;
    uint256 private constant MAX_LIST = 64;
    uint256 private constant USEROP_SIG_LENGTH = 85;
    uint256 private constant ERC1271_SIG_LENGTH = 85 + 192 + 32;

    bytes32 private constant KIND_RECIPIENT = keccak256("agentrail.session.recipient");
    bytes32 private constant KIND_CALL = keccak256("agentrail.session.call");

    /// @dev EIP-3009 TransferWithAuthorization type hash (Circle FiatToken EIP3009.sol).
    bytes32 public constant TRANSFER_WITH_AUTHORIZATION_TYPEHASH = keccak256(
        "TransferWithAuthorization(address from,address to,uint256 value,uint256 validAfter,uint256 validBefore,bytes32 nonce)"
    );

    /// @dev Domain tag of the ERC-3009 nonces a session key may use for ERC-1271 payments (ADR-036).
    bytes32 public constant X402_NONCE_TAG = keccak256("agentrail.x402.nonce.v1");

    bytes32 private constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract,bytes32 salt)");
    bytes32 private constant NAME_HASH = keccak256("AgentRail SessionKeyValidator");
    bytes32 private constant VERSION_HASH = keccak256("1");
    bytes32 private constant MESSAGE_TYPEHASH = keccak256("AgentRailMessage(bytes32 hash)");

    // Every mapping is keyed by the account LAST, so its slots are keccak(account || x) + n: storage associated with
    // the account under ERC-7562 (STO-021), readable during validation.
    mapping(address signer => mapping(address account => Session)) private _sessions;
    mapping(address account => uint64) private _accountEpoch;
    mapping(address account => uint64) private _sessionNonce;
    mapping(bytes32 key => mapping(address account => bool)) private _allowed;
    mapping(bytes32 sessionId => mapping(address account => RollingWindow.Window)) private _windows;

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 module
    // ------------------------------------------------------------------------------------------------

    /// @notice Optional initial session: abi.encode(signer, SessionConfig, address[] recipients, CallPermission[] calls).
    function onInstall(bytes calldata data) external {
        if (data.length == 0) return;
        (address signer, SessionConfig memory cfg, address[] memory recipients, CallPermission[] memory calls) =
            abi.decode(data, (address, SessionConfig, address[], CallPermission[]));
        _enable(msg.sender, signer, cfg, recipients, calls);
    }

    /// @notice Invalidates every session of the caller (account) at once.
    function onUninstall(bytes calldata) external {
        _accountEpoch[msg.sender] += 1;
    }

    function isModuleType(uint256 moduleTypeId) external pure returns (bool) {
        return moduleTypeId == MODULE_TYPE_VALIDATOR;
    }

    // ------------------------------------------------------------------------------------------------
    // Owner configuration (reachable only through AgentAccount.configureModule, i.e. the owner passkey)
    // ------------------------------------------------------------------------------------------------

    /// @notice Grants (or replaces) the session of `signer` for the calling account. Replacing starts a new session:
    ///         new id, empty allowlists except those given here, empty rolling window.
    function enableSession(
        address signer,
        SessionConfig calldata cfg,
        address[] calldata recipients,
        CallPermission[] calldata calls
    ) external returns (bytes32 sid) {
        return _enable(msg.sender, signer, cfg, recipients, calls);
    }

    /// @notice Revokes the session of `signer` for the calling account, effective immediately for validation,
    ///         execution (even for ops already validated in the same bundle) and ERC-1271.
    function revokeSession(address signer) external {
        Session storage s = _sessions[signer][msg.sender];
        if (!_isActive(s, msg.sender)) revert SessionNotActive(signer);
        s.enabled = false;
        emit SessionRevoked(msg.sender, signer, _sessionId(signer, s.nonce));
    }

    // ------------------------------------------------------------------------------------------------
    // ERC-4337 validation (ERC-7562 compliant: no TIMESTAMP, account-associated storage only)
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579Validator
    function validateUserOp(PackedUserOperation calldata userOp, bytes32 userOpHash) external view returns (uint256) {
        address account = msg.sender;
        bytes calldata sig = userOp.signature;
        if (userOp.sender != account || sig.length != USEROP_SIG_LENGTH) return SIG_VALIDATION_FAILED;
        address signer = address(bytes20(sig[:20]));
        Session storage s = _sessions[signer][account];
        if (!_isActive(s, account)) return SIG_VALIDATION_FAILED;
        // The third value (error argument) is only diagnostic; err and recovered decide.
        // slither-disable-next-line unused-return
        (address recovered, ECDSA.RecoverError err,) =
            ECDSA.tryRecoverCalldata(MessageHashUtils.toEthSignedMessageHash(userOpHash), sig[20:]);
        if (err != ECDSA.RecoverError.NoError || recovered != signer) return SIG_VALIDATION_FAILED;
        (bool ok,) = _checkPolicy(account, signer, s, userOp.callData);
        if (!ok) return SIG_VALIDATION_FAILED;
        // validationData: authorizer 0 (success) | validUntil << 160 | validAfter << 208
        return (uint256(s.validUntil) << 160) | (uint256(s.validAfter) << 208);
    }

    // ------------------------------------------------------------------------------------------------
    // Execution guard (execution phase: TIMESTAMP allowed)
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IExecutionGuard
    function onExecuteUserOp(bytes calldata validatorSignature, bytes calldata executeCall) external {
        address account = msg.sender;
        if (validatorSignature.length < 20) revert SessionPolicyViolation();
        address signer = address(bytes20(validatorSignature[:20]));
        Session storage s = _sessions[signer][account];
        if (!_isActive(s, account) || block.timestamp < s.validAfter || block.timestamp > s.validUntil) {
            revert SessionNotActive(signer);
        }
        // Same bytes, same decoder as the account will execute: re-check against the policy as it is now.
        (bool ok, uint256 spend) = _checkPolicyExecuteCall(account, signer, s, executeCall);
        if (!ok) revert SessionPolicyViolation();
        RollingWindow.Window storage w = _windows[_sessionId(signer, s.nonce)][account];
        uint256 windowSum = w.record(spend, s.dailyLimit, s.maxTxPerDay, block.timestamp);
        emit SessionSpend(account, signer, spend, windowSum, uint256(w.tail - w.head));
    }

    // ------------------------------------------------------------------------------------------------
    // ERC-1271 (x402 / ERC-3009 TransferWithAuthorization)
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579Validator
    /// @dev `sender` is the contract that asked the account (the token running transferWithAuthorization).
    function isValidSignatureWithSender(address sender, bytes32 hash, bytes calldata signature)
        external
        view
        returns (bytes4)
    {
        address account = msg.sender;
        if (signature.length != ERC1271_SIG_LENGTH) return 0xffffffff;
        address signer = address(bytes20(signature[:20]));
        Session storage s = _sessions[signer][account];
        if (!_isActive(s, account) || !s.allow1271 || sender != s.token || s.token == address(0)) return 0xffffffff;
        if (block.timestamp < s.validAfter || block.timestamp > s.validUntil) return 0xffffffff;

        // The session window itself is checked live above, at settlement time; an authorization may not outlive it.
        (address from, address to, uint256 value, uint256 validAfter, uint256 validBefore, bytes32 nonce) =
            abi.decode(signature[85:], (address, address, uint256, uint256, uint256, bytes32));
        if (from != account || value > _perPaymentCap(s) || validBefore > s.validUntil) {
            return 0xffffffff;
        }
        // Daily budget (ADR-036): one of maxTxPerDay nonces of the current UTC day, each usable once by the token.
        uint256 slot = uint256(bytes32(signature[277:309]));
        if (
            slot >= s.maxTxPerDay
                || nonce != _x402Nonce(account, _sessionId(signer, s.nonce), block.timestamp / 1 days, slot)
        ) {
            return 0xffffffff;
        }
        if (!_allowed[_key(_sessionId(signer, s.nonce), KIND_RECIPIENT, to, bytes4(0))][account]) return 0xffffffff;

        bytes32 structHash = keccak256(
            abi.encode(TRANSFER_WITH_AUTHORIZATION_TYPEHASH, from, to, value, validAfter, validBefore, nonce)
        );
        bytes32 digest = MessageHashUtils.toTypedDataHash(IDomainSeparator(sender).DOMAIN_SEPARATOR(), structHash);
        if (digest != hash) return 0xffffffff;

        // The third value (error argument) is only diagnostic; err and recovered decide.
        // slither-disable-next-line unused-return
        (address recovered, ECDSA.RecoverError err,) =
            ECDSA.tryRecoverCalldata(replaySafeHash(account, hash), signature[20:85]);
        if (err != ECDSA.RecoverError.NoError || recovered != signer) return 0xffffffff;
        return IERC1271.isValidSignature.selector;
    }

    /// @notice ERC-3009 nonce for the `slot`-th ERC-1271 payment of `signer`'s current session on `day`
    ///         (= unix time / 86400, UTC) (ADR-036). Changes when the session is re-enabled.
    function x402Nonce(address account, address signer, uint256 day, uint256 slot) external view returns (bytes32) {
        return _x402Nonce(account, _sessionId(signer, _sessions[signer][account].nonce), day, slot);
    }

    /// @notice Largest single ERC-1271 payment the session allows: min(maxPerTx, dailyLimit / maxTxPerDay).
    function x402PerPaymentCap(address account, address signer) external view returns (uint256) {
        Session storage s = _sessions[signer][account];
        return s.maxTxPerDay == 0 ? 0 : _perPaymentCap(s);
    }

    /// @notice EIP-712 digest a session key signs for ERC-1271 on behalf of `account` (binds chain, validator, account).
    function replaySafeHash(address account, bytes32 hash) public view returns (bytes32) {
        bytes32 domainSeparator = keccak256(
            abi.encode(
                DOMAIN_TYPEHASH,
                NAME_HASH,
                VERSION_HASH,
                block.chainid,
                address(this),
                bytes32(uint256(uint160(account)))
            )
        );
        return MessageHashUtils.toTypedDataHash(domainSeparator, keccak256(abi.encode(MESSAGE_TYPEHASH, hash)));
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    function sessionOf(address account, address signer) external view returns (Session memory) {
        return _sessions[signer][account];
    }

    function isSessionActive(address account, address signer) external view returns (bool) {
        return _isActive(_sessions[signer][account], account);
    }

    function sessionId(address account, address signer) external view returns (bytes32) {
        return _sessionId(signer, _sessions[signer][account].nonce);
    }

    function isRecipientAllowed(address account, address signer, address recipient) external view returns (bool) {
        Session storage s = _sessions[signer][account];
        return _allowed[_key(_sessionId(signer, s.nonce), KIND_RECIPIENT, recipient, bytes4(0))][account];
    }

    function isCallAllowed(address account, address signer, address target, bytes4 selector)
        external
        view
        returns (bool)
    {
        Session storage s = _sessions[signer][account];
        return _allowed[_key(_sessionId(signer, s.nonce), KIND_CALL, target, selector)][account];
    }

    /// @notice Token outflow and operation count of the session in the trailing 24 hours.
    function spentInWindow(address account, address signer) external view returns (uint256 sum, uint256 count) {
        Session storage s = _sessions[signer][account];
        return _windows[_sessionId(signer, s.nonce)][account].current(block.timestamp);
    }

    // ------------------------------------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------------------------------------

    function _enable(
        address account,
        address signer,
        SessionConfig memory cfg,
        address[] memory recipients,
        CallPermission[] memory calls
    ) private returns (bytes32 sid) {
        if (
            signer == address(0) || cfg.validUntil <= cfg.validAfter || cfg.dailyLimit < cfg.maxPerTx
                || cfg.maxTxPerDay == 0 || cfg.maxTxPerDay > MAX_TX_PER_DAY_LIMIT
                || (cfg.token == address(0) && (cfg.maxPerTx != 0 || cfg.allow1271 || recipients.length != 0))
        ) revert InvalidSessionConfig();
        if (recipients.length > MAX_LIST || calls.length > MAX_LIST) revert TooManyEntries();

        uint64 nonce = ++_sessionNonce[account];
        _sessions[signer][account] = Session({
            validAfter: cfg.validAfter,
            validUntil: cfg.validUntil,
            token: cfg.token,
            maxPerTx: cfg.maxPerTx,
            dailyLimit: cfg.dailyLimit,
            maxTxPerDay: cfg.maxTxPerDay,
            allow1271: cfg.allow1271,
            enabled: true,
            nonce: nonce,
            accountEpoch: _accountEpoch[account]
        });
        sid = _sessionId(signer, nonce);
        for (uint256 i; i < recipients.length; ++i) {
            if (recipients[i] == address(0) || recipients[i] == account) revert InvalidPermission(recipients[i]);
            _allowed[_key(sid, KIND_RECIPIENT, recipients[i], bytes4(0))][account] = true;
        }
        for (uint256 i; i < calls.length; ++i) {
            address t = calls[i].target;
            // The token is only reachable through the payment rule (transfer + recipient allowlist + caps).
            if (t == address(0) || t == account || t == cfg.token || t == address(this)) revert InvalidPermission(t);
            _allowed[_key(sid, KIND_CALL, t, calls[i].selector)][account] = true;
        }
        emit SessionEnabled(account, signer, sid, cfg);
    }

    function _isActive(Session storage s, address account) private view returns (bool) {
        return s.enabled && s.accountEpoch == _accountEpoch[account];
    }

    /// @dev `userOpCallData` must be `executeUserOp.selector || execute(mode, executionCalldata)`.
    function _checkPolicy(address account, address signer, Session storage s, bytes calldata userOpCallData)
        private
        view
        returns (bool ok, uint256 spend)
    {
        if (userOpCallData.length < 4 || bytes4(userOpCallData[:4]) != IAccountExecute.executeUserOp.selector) {
            return (false, 0);
        }
        return _checkPolicyExecuteCall(account, signer, s, userOpCallData[4:]);
    }

    /// @dev Policy over an `execute(mode, executionCalldata)` call. Never reverts on malformed input.
    function _checkPolicyExecuteCall(address account, address signer, Session storage s, bytes calldata executeCall)
        private
        view
        returns (bool ok, uint256 spend)
    {
        (bool decoded, bytes32 mode, bytes calldata executionCalldata) = ExecuteCallLib.tryDecode(executeCall);
        if (!decoded) return (false, 0);
        // Only default exec type (a failing payment must fail the op) and single or batch, no selector/payload.
        bytes32 single = bytes32(0);
        bytes32 batch = bytes32(uint256(0x01) << 248);
        bytes32 sid = _sessionId(signer, s.nonce);
        if (mode == single) {
            if (executionCalldata.length < 52) return (false, 0);
            (address target, uint256 value, bytes calldata data) = ERC7579Utils.decodeSingle(executionCalldata);
            return _checkOne(account, sid, s, target, value, data, 0);
        }
        if (mode != batch || !_isWellFormedBatch(executionCalldata)) return (false, 0);
        Execution[] calldata execs = ERC7579Utils.decodeBatch(executionCalldata);
        if (execs.length == 0) return (false, 0);
        for (uint256 i; i < execs.length; ++i) {
            (ok, spend) = _checkOne(account, sid, s, execs[i].target, execs[i].value, execs[i].callData, spend);
            if (!ok) return (false, 0);
        }
        return (true, spend);
    }

    function _checkOne(
        address account,
        bytes32 sid,
        Session storage s,
        address target,
        uint256 value,
        bytes calldata data,
        uint256 spentSoFar
    ) private view returns (bool, uint256) {
        if (value != 0 || data.length < 4) return (false, 0);
        bytes4 selector = bytes4(data[:4]);
        address token = s.token;
        if (target == token && token != address(0)) {
            // Payments: exactly transfer(address,uint256), canonical encoding, allowlisted recipient.
            if (selector != IERC20.transfer.selector || data.length != 68) return (false, 0);
            uint256 rawTo = uint256(bytes32(data[4:36]));
            if (rawTo >> 160 != 0) return (false, 0);
            if (!_allowed[_key(sid, KIND_RECIPIENT, address(uint160(rawTo)), bytes4(0))][account]) return (false, 0);
            uint256 amount = uint256(bytes32(data[36:68]));
            if (amount > s.maxPerTx) return (false, 0);
            uint256 total = spentSoFar + amount; // both <= uint128.max: no overflow
            if (total > s.maxPerTx) return (false, 0);
            return (true, total);
        }
        if (!_allowed[_key(sid, KIND_CALL, target, selector)][account]) return (false, 0);
        return (true, spentSoFar);
    }

    /// @dev Pre-validates every element of an ERC-7579 batch so that decoding can never revert in validation.
    ///      Mirrors the bounds checks Solidity performs when accessing `Execution[] calldata` elements.
    function _isWellFormedBatch(bytes calldata buf) private pure returns (bool) {
        uint256 len = buf.length;
        if (len < 0x20) return false;
        uint256 arrOff = uint256(bytes32(buf[0:0x20]));
        if (arrOff > len - 0x20) return false;
        uint256 n = uint256(bytes32(buf[arrOff:arrOff + 0x20]));
        uint256 base = arrOff + 0x20;
        if (n > 32 || len - base < n * 0x20) return false;
        for (uint256 i; i < n; ++i) {
            uint256 elemOff = uint256(bytes32(buf[base + i * 0x20:base + i * 0x20 + 0x20]));
            if (elemOff > len - base || len - base - elemOff < 0x60) return false;
            uint256 elem = base + elemOff;
            if (uint256(bytes32(buf[elem:elem + 0x20])) >> 160 != 0) return false;
            uint256 dataOff = uint256(bytes32(buf[elem + 0x40:elem + 0x60]));
            if (dataOff > len - elem || len - elem - dataOff < 0x20) return false;
            uint256 dataStart = elem + dataOff;
            uint256 dataLen = uint256(bytes32(buf[dataStart:dataStart + 0x20]));
            if (dataLen > len - dataStart - 0x20) return false;
        }
        return true;
    }

    function _x402Nonce(address account, bytes32 sid, uint256 day, uint256 slot) private pure returns (bytes32) {
        return keccak256(abi.encode(X402_NONCE_TAG, account, sid, day, slot));
    }

    /// @dev Callers guarantee maxTxPerDay != 0 (enforced in _enable; disabled sessions are inactive).
    function _perPaymentCap(Session storage s) private view returns (uint256) {
        uint256 share = s.dailyLimit / s.maxTxPerDay;
        return share < s.maxPerTx ? share : s.maxPerTx;
    }

    function _sessionId(address signer, uint64 nonce) private pure returns (bytes32) {
        return keccak256(abi.encode(signer, nonce));
    }

    function _key(bytes32 sid, bytes32 kind, address target, bytes4 selector) private pure returns (bytes32) {
        return keccak256(abi.encode(sid, kind, target, selector));
    }
}
