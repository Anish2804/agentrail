// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {Paymaster} from "@openzeppelin/contracts/account/paymaster/Paymaster.sol";
import {ERC4337Utils} from "@openzeppelin/contracts/account/utils/ERC4337Utils.sol";
import {IEntryPoint, PackedUserOperation} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

/// @title AgentPaymaster
/// @notice ERC-4337 v0.7 paymaster for AgentRail accounts with two modes, both gated by an off-chain sponsor signer:
///   * SPONSORED (0): AgentRail pays the gas. No context, no postOp.
///   * TOKEN (1): the account pays gas in `token` (USDC). Pre-charge in validation, refund the unused part in postOp.
///
/// The sponsor service (packages/bundler) signs only after its own checks: per-account rate limits, and for session
/// ops the session's rolling-window mirror (an op that would be refused for the daily cap is not sponsored, T10).
///
/// On-chain drain bounds that hold even if the sponsor key leaks (T7):
///   * `maxCostPerOp`: no single op may reserve more than this many wei of the deposit;
///   * every sponsorship expires (`validUntil != 0`) and binds the full op: sender, nonce (single use), initCode,
///     callData, every gas limit and fee, mode, price, chain and this contract (EIP-712);
///   * TOKEN mode: price floor `minTokenPerNative`, postOp gas floor `minPostOpGas` so the refund cannot run out of gas,
///     and the charge covers what the EntryPoint bills the deposit beyond `actualGasCost` (postOp overhead + the v0.7
///     10% penalty on unused callGas and postOp gas), so the deposit does not subsidise token ops;
///   * owner kill switch `setPaused`, key rotation `setSigner`.
///
/// paymasterAndData = paymaster (20) | pmVerificationGasLimit (16) | pmPostOpGasLimit (16) | paymasterData:
///   SPONSORED: mode=0 (1) | validUntil (6) | validAfter (6) | signature (65)                         = 78 bytes
///   TOKEN:     mode=1 (1) | validUntil (6) | validAfter (6) | tokenPerNative (32) | signature (65)    = 110 bytes
/// `tokenPerNative`: token base units per 1e18 wei (USDC: units per ETH), see OZ PaymasterERC20.
///
/// ERC-7562: SPONSORED mode reads only this contract's storage. TOKEN mode writes token storage in validation
/// (transferFrom) and returns a context, so the paymaster must be staked (`addStake`).
contract AgentPaymaster is Paymaster, EIP712, Ownable2Step {
    using ERC4337Utils for PackedUserOperation;
    using SafeERC20 for IERC20;

    enum Mode {
        Sponsored,
        Token
    }

    struct Config {
        /// @dev Max wei of deposit a single op may reserve (EntryPoint `maxCost`).
        uint128 maxCostPerOp;
        /// @dev Lowest accepted price in TOKEN mode (token units per 1e18 wei).
        uint128 minTokenPerNative;
        /// @dev Gas the EntryPoint bills for postOp beyond `actualGasCost` (refund transfer + bookkeeping).
        uint32 postOpOverheadGas;
        /// @dev Minimum `paymasterPostOpGasLimit` accepted in TOKEN mode.
        uint32 minPostOpGas;
    }

    event SignerSet(address indexed signer);
    event ConfigSet(Config config);
    event PausedSet(bool paused);
    event GasPaidInToken(
        bytes32 indexed userOpHash, address indexed sender, uint256 tokenAmount, uint256 tokenPerNative
    );
    event RefundOwed(address indexed sender, uint256 amount);
    event RefundClaimed(address indexed sender, address indexed to, uint256 amount);

    error PaymasterPaused();
    error InvalidPaymasterData();
    error InvalidMode(uint8 mode);
    error MissingExpiry();
    error CostAboveCap(uint256 maxCost, uint256 cap);
    error PriceBelowFloor(uint256 tokenPerNative, uint256 floor);
    error PostOpGasBelowFloor(uint256 postOpGasLimit, uint256 floor);
    error PrefundFailed(address sender, uint256 amount);
    error InvalidConfig();
    error ZeroAddress();
    error NothingOwed();
    error InsufficientFreeTokens(uint256 requested, uint256 available);

    /// @dev mode (1) | validUntil (6) | validAfter (6)
    uint256 private constant FIXED_LENGTH = 13;
    uint256 private constant SIG_LENGTH = 65;
    uint256 private constant SPONSORED_LENGTH = FIXED_LENGTH + SIG_LENGTH; // 78
    uint256 private constant TOKEN_LENGTH = FIXED_LENGTH + 32 + SIG_LENGTH; // 110
    uint256 private constant PRICE_DENOMINATOR = 1e18;
    /// @dev EntryPoint v0.7 `_postExecution`: 10% of unused (callGasLimit + paymasterPostOpGasLimit), no threshold.
    uint256 private constant UNUSED_GAS_PENALTY_DIVISOR = 10;
    /// @dev Upper bounds for owner config (sanity, not policy).
    uint256 private constant MAX_POSTOP_GAS = 500_000;

    bytes32 public constant SPONSORSHIP_TYPEHASH = keccak256(
        "Sponsorship(address sender,uint256 nonce,bytes32 initCodeHash,bytes32 callDataHash,bytes32 accountGasLimits,"
        "uint256 preVerificationGas,bytes32 gasFees,uint256 paymasterVerificationGasLimit,"
        "uint256 paymasterPostOpGasLimit,uint8 mode,uint256 tokenPerNative,uint48 validAfter,uint48 validUntil)"
    );

    IEntryPoint private immutable _entryPoint;
    /// @notice Token accepted in TOKEN mode (USDC).
    IERC20 public immutable token;

    address public signer;
    bool public paused;
    Config private _config;
    /// @notice Refunds that could not be transferred in postOp (e.g. token paused), claimable by the account.
    mapping(address account => uint256) public owedRefund;
    uint256 public totalOwed;

    constructor(IEntryPoint entryPoint_, IERC20 token_, address owner_, address signer_, Config memory config_)
        EIP712("AgentRail Paymaster", "1")
        Ownable(owner_)
    {
        if (address(entryPoint_) == address(0) || address(token_) == address(0) || signer_ == address(0)) {
            revert ZeroAddress();
        }
        _entryPoint = entryPoint_;
        token = token_;
        signer = signer_;
        _setConfig(config_);
        emit SignerSet(signer_);
    }

    // ------------------------------------------------------------------------------------------------
    // Paymaster
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc Paymaster
    function entryPoint() public view override returns (IEntryPoint) {
        return _entryPoint;
    }

    function _validatePaymasterUserOp(PackedUserOperation calldata userOp, bytes32 userOpHash, uint256 maxCost)
        internal
        override
        returns (bytes memory context, uint256 validationData)
    {
        if (paused) revert PaymasterPaused();
        Config memory cfg = _config;
        if (maxCost > cfg.maxCostPerOp) revert CostAboveCap(maxCost, cfg.maxCostPerOp);

        (Mode mode, uint48 validUntil, uint48 validAfter, uint256 tokenPerNative, bytes calldata sig) =
            _decode(userOp.paymasterData());
        if (validUntil == 0) revert MissingExpiry();

        uint256 penaltyGas = 0;
        if (mode == Mode.Token) {
            uint256 postOpGasLimit = userOp.paymasterPostOpGasLimit();
            if (postOpGasLimit < cfg.minPostOpGas) revert PostOpGasBelowFloor(postOpGasLimit, cfg.minPostOpGas);
            if (tokenPerNative < cfg.minTokenPerNative) revert PriceBelowFloor(tokenPerNative, cfg.minTokenPerNative);
            penaltyGas = (userOp.callGasLimit() + postOpGasLimit) / UNUSED_GAS_PENALTY_DIVISOR;
        }

        bytes32 digest = getHash(userOp, mode, tokenPerNative, validAfter, validUntil);
        // The third value (error argument) is only diagnostic; err and recovered decide.
        // slither-disable-next-line unused-return
        (address recovered, ECDSA.RecoverError err,) = ECDSA.tryRecoverCalldata(digest, sig);
        bool sigOk = err == ECDSA.RecoverError.NoError && recovered == signer;
        validationData = ERC4337Utils.packValidationData(sigOk, validAfter, validUntil);
        if (!sigOk || mode == Mode.Sponsored) return ("", validationData);

        // TOKEN: pull the worst case now; postOp refunds the difference.
        uint256 extraGas = uint256(cfg.postOpOverheadGas) + penaltyGas;
        uint256 prefund = _tokenCost(maxCost + extraGas * userOp.maxFeePerGas(), tokenPerNative);
        if (!token.trySafeTransferFrom(userOp.sender, address(this), prefund)) {
            revert PrefundFailed(userOp.sender, prefund);
        }
        context = abi.encode(userOp.sender, userOpHash, prefund, tokenPerNative, extraGas);
    }

    /// @dev TOKEN mode only (SPONSORED returns no context). Called for opSucceeded and opReverted alike: gas is
    ///      charged either way. Never reverts on a failed refund (that would revert the account's execution and
    ///      make the deposit pay): the refund is recorded as owed instead.
    function _postOp(PostOpMode, bytes calldata context, uint256 actualGasCost, uint256 actualUserOpFeePerGas)
        internal
        override
    {
        (address sender, bytes32 userOpHash, uint256 prefund, uint256 tokenPerNative, uint256 extraGas) =
            abi.decode(context, (address, bytes32, uint256, uint256, uint256));
        uint256 charge = Math.min(prefund, _tokenCost(actualGasCost + extraGas * actualUserOpFeePerGas, tokenPerNative));
        uint256 refund = prefund - charge;
        if (refund != 0 && !token.trySafeTransfer(sender, refund)) {
            owedRefund[sender] += refund;
            totalOwed += refund;
            emit RefundOwed(sender, refund);
        }
        emit GasPaidInToken(userOpHash, sender, charge, tokenPerNative);
    }

    // ------------------------------------------------------------------------------------------------
    // Sponsorship hash (what the sponsor signer signs)
    // ------------------------------------------------------------------------------------------------

    /// @notice EIP-712 digest of a sponsorship. Covers every field of the op except the signature and paymasterData
    ///         (which carries this signature), so a sponsorship cannot be reused for another op, chain or paymaster.
    function getHash(
        PackedUserOperation calldata userOp,
        Mode mode,
        uint256 tokenPerNative,
        uint48 validAfter,
        uint48 validUntil
    ) public view returns (bytes32) {
        return _hashTypedDataV4(
            keccak256(
                abi.encode(
                    SPONSORSHIP_TYPEHASH,
                    userOp.sender,
                    userOp.nonce,
                    keccak256(userOp.initCode),
                    keccak256(userOp.callData),
                    userOp.accountGasLimits,
                    userOp.preVerificationGas,
                    userOp.gasFees,
                    userOp.paymasterVerificationGasLimit(),
                    userOp.paymasterPostOpGasLimit(),
                    uint8(mode),
                    tokenPerNative,
                    validAfter,
                    validUntil
                )
            )
        );
    }

    // ------------------------------------------------------------------------------------------------
    // Accounts
    // ------------------------------------------------------------------------------------------------

    /// @notice Claims a refund that postOp could not transfer.
    function claimRefund(address to) external {
        if (to == address(0)) revert ZeroAddress();
        uint256 amount = owedRefund[msg.sender];
        if (amount == 0) revert NothingOwed();
        owedRefund[msg.sender] = 0;
        totalOwed -= amount;
        emit RefundClaimed(msg.sender, to, amount);
        token.safeTransfer(to, amount);
    }

    // ------------------------------------------------------------------------------------------------
    // Owner
    // ------------------------------------------------------------------------------------------------

    function setSigner(address signer_) external onlyOwner {
        if (signer_ == address(0)) revert ZeroAddress();
        signer = signer_;
        emit SignerSet(signer_);
    }

    function setConfig(Config calldata config_) external onlyOwner {
        _setConfig(config_);
    }

    /// @notice Kill switch: while paused, validation reverts for every op.
    function setPaused(bool paused_) external onlyOwner {
        paused = paused_;
        emit PausedSet(paused_);
    }

    /// @notice Withdraws collected tokens; refunds still owed to accounts are not withdrawable.
    function withdrawTokens(address to, uint256 amount) external onlyOwner {
        if (to == address(0)) revert ZeroAddress();
        uint256 free = token.balanceOf(address(this)) - totalOwed;
        if (amount > free) revert InsufficientFreeTokens(amount, free);
        token.safeTransfer(to, amount);
    }

    /// @notice Adds to this paymaster's EntryPoint deposit (anyone may fund it).
    function deposit() external payable {
        _deposit(msg.value);
    }

    function withdrawTo(address payable to, uint256 amount) external onlyOwner {
        _withdraw(to, amount);
    }

    function addStake(uint32 unstakeDelaySec) external payable onlyOwner {
        _addStake(msg.value, unstakeDelaySec);
    }

    function unlockStake() external onlyOwner {
        _unlockStake();
    }

    function withdrawStake(address payable to) external onlyOwner {
        _withdrawStake(to);
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    function config() external view returns (Config memory) {
        return _config;
    }

    function getDeposit() external view returns (uint256) {
        return _entryPoint.balanceOf(address(this));
    }

    /// @notice Token amount for a native cost (wei) at `tokenPerNative`, rounded up.
    function tokenCost(uint256 nativeCost, uint256 tokenPerNative) external pure returns (uint256) {
        return _tokenCost(nativeCost, tokenPerNative);
    }

    // ------------------------------------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------------------------------------

    function _setConfig(Config memory c) private {
        if (c.maxCostPerOp == 0 || c.minTokenPerNative == 0 || c.minPostOpGas > MAX_POSTOP_GAS) {
            revert InvalidConfig();
        }
        if (c.postOpOverheadGas == 0 || c.postOpOverheadGas > MAX_POSTOP_GAS) revert InvalidConfig();
        _config = c;
        emit ConfigSet(c);
    }

    function _decode(bytes calldata data)
        private
        pure
        returns (Mode mode, uint48 validUntil, uint48 validAfter, uint256 tokenPerNative, bytes calldata sig)
    {
        if (data.length < FIXED_LENGTH) revert InvalidPaymasterData();
        uint8 rawMode = uint8(data[0]);
        if (rawMode > uint8(Mode.Token)) revert InvalidMode(rawMode);
        mode = Mode(rawMode);
        validUntil = uint48(bytes6(data[1:7]));
        validAfter = uint48(bytes6(data[7:FIXED_LENGTH]));
        if (mode == Mode.Sponsored) {
            if (data.length != SPONSORED_LENGTH) revert InvalidPaymasterData();
            sig = data[FIXED_LENGTH:];
        } else {
            if (data.length != TOKEN_LENGTH) revert InvalidPaymasterData();
            tokenPerNative = uint256(bytes32(data[FIXED_LENGTH:FIXED_LENGTH + 32]));
            sig = data[FIXED_LENGTH + 32:];
        }
    }

    /// @dev ceil(nativeCost * tokenPerNative / 1e18); saturates to uint256.max on overflow (a prefund that size fails).
    function _tokenCost(uint256 nativeCost, uint256 tokenPerNative) private pure returns (uint256) {
        // Only the high word matters here (overflow check of the 512-bit product); mulDiv recomputes the rest.
        // slither-disable-next-line unused-return
        (uint256 high,) = Math.mul512(nativeCost, tokenPerNative);
        if (high >= PRICE_DENOMINATOR) return type(uint256).max;
        return Math.mulDiv(nativeCost, tokenPerNative, PRICE_DENOMINATOR, Math.Rounding.Ceil);
    }
}
