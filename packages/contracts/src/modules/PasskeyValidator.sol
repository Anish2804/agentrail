// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {IOwnerValidator} from "../interfaces/IAgentAccount.sol";
import {IERC1271} from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import {PackedUserOperation} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {IERC7579Validator, MODULE_TYPE_VALIDATOR} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {P256} from "@openzeppelin/contracts/utils/cryptography/P256.sol";
import {WebAuthn} from "@openzeppelin/contracts/utils/cryptography/WebAuthn.sol";

/// @title PasskeyValidator
/// @notice ERC-7579 validator (type 1) that authorizes an AgentAccount with a WebAuthn passkey (P-256).
///
/// Verification (OpenZeppelin WebAuthn v5.7, audited in the v5.4-v5.6 reviews), per WebAuthn L2 7.2:
///   clientDataJSON.type == "webauthn.get"; clientDataJSON.challenge == base64url(challenge);
///   authenticatorData UP flag set; UV flag set when the account requires it; BE/BS flags consistent;
///   P-256 signature over sha256(authenticatorData || sha256(clientDataJSON)) with low-s enforced.
/// P-256 uses the RIP-7212 / EIP-7951 precompile at 0x100 when present, else the Solidity fallback.
///
/// Challenges:
///   UserOps:  challenge = userOpHash (32 bytes; userOpHash already binds chainId and EntryPoint).
///   ERC-1271: challenge = replaySafeHash(account, hash), an EIP-712 digest whose domain binds this validator,
///             the chain and the account, so one passkey owning several accounts cannot have a signature
///             replayed from one account to another.
///
/// Signature encoding (after the account strips the 20-byte validator prefix):
///   abi.encode(bytes32 r, bytes32 s, uint256 challengeIndex, uint256 typeIndex, bytes authenticatorData,
///              string clientDataJSON)   (flat tuple, as decoded by OZ WebAuthn.tryDecodeAuth)
///
/// Storage is `mapping(account => Passkey)`, i.e. ERC-7562 "associated storage" of the account.
contract PasskeyValidator is IERC7579Validator, IOwnerValidator {
    struct Passkey {
        bytes32 x;
        bytes32 y;
        bool requireUV;
    }

    /// @notice Emitted when an account's passkey is set or rotated. `credentialId` lets clients find the credential.
    event PasskeySet(address indexed account, bytes32 x, bytes32 y, bool requireUV, bytes credentialId);
    event PasskeyRemoved(address indexed account);

    error AlreadyInitialized(address account);
    error NotInitialized(address account);
    error InvalidPublicKey(bytes32 x, bytes32 y);

    uint256 private constant SIG_VALIDATION_SUCCESS = 0;
    uint256 private constant SIG_VALIDATION_FAILED = 1;

    bytes32 private constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract,bytes32 salt)");
    bytes32 private constant NAME_HASH = keccak256("AgentRail PasskeyValidator");
    bytes32 private constant VERSION_HASH = keccak256("1");
    /// @dev ERC-1271 message wrapper type.
    bytes32 private constant MESSAGE_TYPEHASH = keccak256("AgentRailMessage(bytes32 hash)");

    mapping(address account => Passkey) private _passkeys;

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 module
    // ------------------------------------------------------------------------------------------------

    /// @param data abi.encode(bytes32 x, bytes32 y, bool requireUV, bytes credentialId)
    function onInstall(bytes calldata data) external {
        if (isInitialized(msg.sender)) revert AlreadyInitialized(msg.sender);
        _setPasskey(msg.sender, data);
    }

    function onUninstall(bytes calldata) external {
        if (!isInitialized(msg.sender)) revert NotInitialized(msg.sender);
        delete _passkeys[msg.sender];
        emit PasskeyRemoved(msg.sender);
    }

    function isModuleType(uint256 moduleTypeId) external pure returns (bool) {
        return moduleTypeId == MODULE_TYPE_VALIDATOR;
    }

    /// @notice Rotate the calling account's passkey. Reachable only through the account's owner-validated
    ///         `configureModule` (or a recovery executor in Phase 9).
    /// @param data abi.encode(bytes32 x, bytes32 y, bool requireUV, bytes credentialId)
    function rotatePasskey(bytes calldata data) external {
        if (!isInitialized(msg.sender)) revert NotInitialized(msg.sender);
        _setPasskey(msg.sender, data);
    }

    /// @inheritdoc IOwnerValidator
    function isValidInitData(bytes calldata initData) external pure returns (bool) {
        if (initData.length < 160) return false;
        (bytes32 x, bytes32 y,,) = abi.decode(initData, (bytes32, bytes32, bool, bytes));
        return P256.isValidPublicKey(x, y);
    }

    // ------------------------------------------------------------------------------------------------
    // Validation
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579Validator
    function validateUserOp(PackedUserOperation calldata userOp, bytes32 userOpHash) external view returns (uint256) {
        Passkey memory pk = _passkeys[msg.sender];
        if (pk.x == 0 && pk.y == 0) return SIG_VALIDATION_FAILED;
        return
            _verify(abi.encodePacked(userOpHash), userOp.signature, pk) ? SIG_VALIDATION_SUCCESS : SIG_VALIDATION_FAILED;
    }

    /// @inheritdoc IERC7579Validator
    /// @dev `msg.sender` is the account forwarding an ERC-1271 check; `sender` (the original caller) is unused.
    function isValidSignatureWithSender(address, bytes32 hash, bytes calldata signature)
        external
        view
        returns (bytes4)
    {
        Passkey memory pk = _passkeys[msg.sender];
        if (pk.x == 0 && pk.y == 0) return 0xffffffff;
        bytes32 challenge = replaySafeHash(msg.sender, hash);
        return
            _verify(abi.encodePacked(challenge), signature, pk)
                ? IERC1271.isValidSignature.selector
                : bytes4(0xffffffff);
    }

    /// @notice Verify a WebAuthn assertion for an arbitrary 32-byte challenge and key. Same code path as
    ///         validation; exposed for tooling and for testing against recorded browser vectors.
    function verifyAssertion(bytes32 challenge, bytes calldata signature, bytes32 x, bytes32 y, bool requireUV)
        external
        view
        returns (bool)
    {
        return _verify(abi.encodePacked(challenge), signature, Passkey(x, y, requireUV));
    }

    /// @notice EIP-712 digest a passkey signs for ERC-1271 on behalf of `account`.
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
        return keccak256(abi.encodePacked("\x19\x01", domainSeparator, keccak256(abi.encode(MESSAGE_TYPEHASH, hash))));
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    function isInitialized(address account) public view returns (bool) {
        Passkey storage pk = _passkeys[account];
        return pk.x != 0 || pk.y != 0;
    }

    function passkeyOf(address account) external view returns (Passkey memory) {
        return _passkeys[account];
    }

    // ------------------------------------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------------------------------------

    function _verify(bytes memory challenge, bytes calldata signature, Passkey memory pk) private view returns (bool) {
        (bool decoded, WebAuthn.WebAuthnAuth calldata auth) = WebAuthn.tryDecodeAuth(signature);
        if (!decoded) return false;
        return WebAuthn.verify(challenge, auth, pk.x, pk.y, pk.requireUV);
    }

    function _setPasskey(address account, bytes calldata data) private {
        (bytes32 x, bytes32 y, bool requireUV, bytes memory credentialId) =
            abi.decode(data, (bytes32, bytes32, bool, bytes));
        if (!P256.isValidPublicKey(x, y)) revert InvalidPublicKey(x, y);
        _passkeys[account] = Passkey(x, y, requireUV);
        emit PasskeySet(account, x, y, requireUV, credentialId);
    }
}
