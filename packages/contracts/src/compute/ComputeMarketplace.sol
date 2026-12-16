// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {SignatureChecker} from "@openzeppelin/contracts/utils/cryptography/SignatureChecker.sol";

/// @title ComputeMarketplace
/// @notice Staked providers sell inference jobs for `token` (USDC) with escrow and signed receipts (ADR-044).
///
/// Lifecycle:
///   1. A provider registers with a stake and a receipt-signing key (`signer`, the worker's key, not the stake owner).
///   2. The provider's signer quotes a job off-chain (EIP-712 `Quote`: buyer, model, input hash, price, deadline,
///      expiry, nonce). The buyer calls `createJob(quote, signature)`: the price goes into escrow and
///      `price * collateralBps / 10_000` of the provider's free stake is locked as collateral for the job.
///   3. The worker runs the job and anyone relays its EIP-712 `Receipt` (job, model, input hash, output hash) before the
///      deadline: the job is Submitted and its challenge window starts (disputes and slashing are Phase 7).
///   4. After the window anyone may `finalize`: the provider is credited price minus the protocol fee, the collateral
///      is unlocked, the provider's `completed` count grows.
///   5. No receipt by the deadline: anyone may `reclaim`; the buyer is credited the price, the collateral is unlocked,
///      the provider's `missed` count grows.
///
/// Funding a job (`createJob`), in this order: the caller's credit (`claimable`), then the contract's unaccounted
/// balance (a token `transfer` to this contract earlier in the same transaction: an AgentRail session key may only make
/// capped `transfer`s, so an agent batches `transfer(marketplace, price)` + `createJob`), then `transferFrom`.
/// Unaccounted balance belongs to whoever uses it first: never transfer in one transaction and create in another.
///
/// Every payout is a credit claimed by its owner (`claim()` pays `msg.sender` only, so a session key allowed to call it
/// cannot redirect funds). `liabilities()` is everything the contract owes; `token.balanceOf(this) >= liabilities()`
/// always (solvency invariant). Pausing stops new registrations and jobs; nothing that releases funds can be paused.
contract ComputeMarketplace is EIP712, Ownable2Step, ReentrancyGuard {
    using SafeERC20 for IERC20;

    enum Status {
        None,
        Created,
        Submitted,
        Finalized,
        Reclaimed
    }

    struct Params {
        /// @dev Delay between `requestUnstake` and `withdrawStake`; >= challengeWindow so stake that backed a recent
        ///      job stays slashable while it is challengeable (Phase 7).
        uint32 unstakeDelay;
        /// @dev Time after a receipt before the job can be finalized.
        uint32 challengeWindow;
        /// @dev Protocol fee on finalized jobs, basis points (<= MAX_FEE_BPS).
        uint16 feeBps;
        /// @dev Provider collateral locked per job, basis points of the price (<= MAX_COLLATERAL_BPS).
        uint16 collateralBps;
        /// @dev Minimum stake (free + locked) of an active provider.
        uint128 minStake;
    }

    struct Provider {
        address signer;
        bool active;
        uint48 unstakeReadyAt;
        uint64 completed;
        uint64 missed;
        uint128 stake; // free: can back new jobs or be unstaked
        uint128 locked; // collateral of open jobs
        uint128 unstaking; // requested, withdrawable at unstakeReadyAt
    }

    struct Quote {
        address provider;
        address buyer;
        bytes32 modelId;
        bytes32 inputHash;
        uint128 price;
        uint48 deadline; // receipt due by (inclusive)
        uint48 expiry; // quote usable until (inclusive)
        uint256 nonce;
    }

    struct Job {
        address buyer;
        address provider;
        bytes32 modelId;
        bytes32 inputHash;
        bytes32 outputHash;
        uint128 price;
        uint128 collateral;
        uint128 fee; // fixed at creation
        uint48 deadline;
        uint48 finalizeAfter; // set by the receipt: receipt time + challenge window at that time
        Status status;
    }

    bytes32 public constant QUOTE_TYPEHASH = keccak256(
        "Quote(address provider,address buyer,bytes32 modelId,bytes32 inputHash,uint128 price,uint48 deadline,uint48 expiry,uint256 nonce)"
    );
    bytes32 public constant RECEIPT_TYPEHASH =
        keccak256("Receipt(uint256 jobId,bytes32 modelId,bytes32 inputHash,bytes32 outputHash)");
    uint16 public constant MAX_FEE_BPS = 1000; // 10%
    uint16 public constant MAX_COLLATERAL_BPS = 50_000; // 5x the price
    uint32 public constant MAX_DELAY = 30 days;

    IERC20 public immutable token;

    Params private _params;
    bool public paused;
    uint256 public nextJobId = 1;
    mapping(address provider => Provider) private _providers;
    mapping(uint256 jobId => Job) private _jobs;
    /// @dev Quote digests already used (a quote creates at most one job).
    mapping(bytes32 digest => bool) public quoteUsed;
    mapping(address account => uint256) public claimable;
    uint256 public feesAccrued;

    /// @dev Aggregates of what is owed, kept in step with every state change (solvency checks, surplus funding).
    uint256 private _totalStake; // sum of stake + locked + unstaking
    uint256 private _totalEscrow; // sum of prices of Created / Submitted jobs
    uint256 private _totalClaimable;

    event ParamsSet(Params params);
    event PausedSet(bool paused);
    event ProviderRegistered(address indexed provider, address signer, uint256 stake);
    event SignerSet(address indexed provider, address signer);
    event ActiveSet(address indexed provider, bool active);
    event StakeAdded(address indexed provider, uint256 amount);
    event UnstakeRequested(address indexed provider, uint256 amount, uint256 readyAt);
    event UnstakeCancelled(address indexed provider, uint256 amount);
    event StakeWithdrawn(address indexed provider, uint256 amount);
    event JobCreated(
        uint256 indexed jobId,
        address indexed buyer,
        address indexed provider,
        bytes32 modelId,
        bytes32 inputHash,
        uint256 price,
        uint256 collateral,
        uint256 deadline
    );
    event ReceiptSubmitted(uint256 indexed jobId, bytes32 outputHash, uint256 finalizeAfter);
    event JobFinalized(uint256 indexed jobId, uint256 providerAmount, uint256 fee);
    event JobReclaimed(uint256 indexed jobId, uint256 refund);
    event Claimed(address indexed account, uint256 amount);
    event FeesWithdrawn(address indexed to, uint256 amount);

    error Paused();
    error InvalidParams();
    error ZeroAddress();
    error ZeroAmount();
    error AlreadyRegistered(address provider);
    error NotRegistered(address provider);
    error StakeBelowMinimum(uint256 stake, uint256 minimum);
    error InsufficientStake(uint256 requested, uint256 available);
    error UnstakeNotReady(uint256 readyAt);
    error NothingToWithdraw();
    error ProviderInactive(address provider);
    error NotBuyer(address caller, address buyer);
    error QuoteExpired(uint256 expiry);
    error BadDeadline(uint256 deadline);
    error QuoteAlreadyUsed(bytes32 digest);
    error InvalidSignature();
    error WrongStatus(uint256 jobId, Status status);
    error DeadlinePassed(uint256 deadline);
    error DeadlineNotPassed(uint256 deadline);
    error ChallengeWindowOpen(uint256 finalizeAfter);

    modifier whenNotPaused() {
        if (paused) revert Paused();
        _;
    }

    constructor(IERC20 token_, address owner_, Params memory params_)
        EIP712("AgentRail ComputeMarketplace", "1")
        Ownable(owner_)
    {
        if (address(token_) == address(0)) revert ZeroAddress();
        token = token_;
        _setParams(params_);
    }

    // ------------------------------------------------------------------------------------------------
    // Admin
    // ------------------------------------------------------------------------------------------------

    /// @notice New params apply to new jobs and new unstake requests; open jobs keep their fee and window.
    function setParams(Params calldata params_) external onlyOwner {
        _setParams(params_);
    }

    function setPaused(bool paused_) external onlyOwner {
        paused = paused_;
        emit PausedSet(paused_);
    }

    function withdrawFees(address to) external onlyOwner nonReentrant {
        if (to == address(0)) revert ZeroAddress();
        uint256 amount = feesAccrued;
        if (amount == 0) revert NothingToWithdraw();
        feesAccrued = 0;
        token.safeTransfer(to, amount);
        emit FeesWithdrawn(to, amount);
    }

    // ------------------------------------------------------------------------------------------------
    // Providers
    // ------------------------------------------------------------------------------------------------

    function register(address signer, uint128 stake) external whenNotPaused nonReentrant {
        Provider storage p = _providers[msg.sender];
        if (p.signer != address(0)) revert AlreadyRegistered(msg.sender);
        if (signer == address(0)) revert ZeroAddress();
        if (stake < _params.minStake) revert StakeBelowMinimum(stake, _params.minStake);
        p.signer = signer;
        p.active = true;
        p.stake = stake;
        _totalStake += stake;
        token.safeTransferFrom(msg.sender, address(this), stake);
        emit ProviderRegistered(msg.sender, signer, stake);
    }

    function setSigner(address signer) external {
        Provider storage p = _registered(msg.sender);
        if (signer == address(0)) revert ZeroAddress();
        p.signer = signer;
        emit SignerSet(msg.sender, signer);
    }

    /// @notice Stop (false) or resume (true) taking new jobs. Resuming needs free + locked stake >= minStake.
    function setActive(bool active) external {
        Provider storage p = _registered(msg.sender);
        if (active && uint256(p.stake) + p.locked < _params.minStake) {
            revert StakeBelowMinimum(uint256(p.stake) + p.locked, _params.minStake);
        }
        p.active = active;
        emit ActiveSet(msg.sender, active);
    }

    function addStake(uint128 amount) external nonReentrant {
        Provider storage p = _registered(msg.sender);
        if (amount == 0) revert ZeroAmount();
        p.stake += amount;
        _totalStake += amount;
        token.safeTransferFrom(msg.sender, address(this), amount);
        emit StakeAdded(msg.sender, amount);
    }

    /// @notice Move free stake to the unstaking queue (restarts the delay). An active provider must keep
    ///         free + locked >= minStake; deactivate first to leave entirely.
    function requestUnstake(uint128 amount) external {
        Provider storage p = _registered(msg.sender);
        if (amount == 0) revert ZeroAmount();
        if (amount > p.stake) revert InsufficientStake(amount, p.stake);
        uint256 remaining = uint256(p.stake - amount) + p.locked;
        if (p.active && remaining < _params.minStake) revert StakeBelowMinimum(remaining, _params.minStake);
        p.stake -= amount;
        p.unstaking += amount;
        uint48 readyAt = uint48(block.timestamp) + _params.unstakeDelay;
        p.unstakeReadyAt = readyAt;
        emit UnstakeRequested(msg.sender, amount, readyAt);
    }

    function cancelUnstake() external {
        Provider storage p = _registered(msg.sender);
        uint128 amount = p.unstaking;
        if (amount == 0) revert NothingToWithdraw();
        p.unstaking = 0;
        p.unstakeReadyAt = 0;
        p.stake += amount;
        emit UnstakeCancelled(msg.sender, amount);
    }

    function withdrawStake() external nonReentrant {
        Provider storage p = _registered(msg.sender);
        uint128 amount = p.unstaking;
        if (amount == 0) revert NothingToWithdraw();
        if (block.timestamp < p.unstakeReadyAt) revert UnstakeNotReady(p.unstakeReadyAt);
        p.unstaking = 0;
        p.unstakeReadyAt = 0;
        _totalStake -= amount;
        token.safeTransfer(msg.sender, amount);
        emit StakeWithdrawn(msg.sender, amount);
    }

    // ------------------------------------------------------------------------------------------------
    // Jobs
    // ------------------------------------------------------------------------------------------------

    function createJob(Quote calldata q, bytes calldata signature)
        external
        whenNotPaused
        nonReentrant
        returns (uint256 jobId)
    {
        if (msg.sender != q.buyer) revert NotBuyer(msg.sender, q.buyer);
        if (q.price == 0) revert ZeroAmount();
        if (block.timestamp > q.expiry) revert QuoteExpired(q.expiry);
        if (q.deadline <= block.timestamp || q.deadline > block.timestamp + MAX_DELAY) revert BadDeadline(q.deadline);
        Provider storage p = _providers[q.provider];
        if (!p.active) revert ProviderInactive(q.provider);
        bytes32 digest = quoteDigest(q);
        if (quoteUsed[digest]) revert QuoteAlreadyUsed(digest);
        if (!SignatureChecker.isValidSignatureNow(p.signer, digest, signature)) revert InvalidSignature();
        quoteUsed[digest] = true;

        uint128 collateral = uint128((uint256(q.price) * _params.collateralBps) / 10_000);
        if (collateral > p.stake) revert InsufficientStake(collateral, p.stake);
        p.stake -= collateral;
        p.locked += collateral;

        jobId = nextJobId++;
        _jobs[jobId] = Job({
            buyer: q.buyer,
            provider: q.provider,
            modelId: q.modelId,
            inputHash: q.inputHash,
            outputHash: bytes32(0),
            price: q.price,
            collateral: collateral,
            fee: uint128((uint256(q.price) * _params.feeBps) / 10_000),
            deadline: q.deadline,
            finalizeAfter: 0,
            status: Status.Created
        });
        _fund(q.price);
        emit JobCreated(jobId, q.buyer, q.provider, q.modelId, q.inputHash, q.price, collateral, q.deadline);
    }

    /// @notice Relay the provider signer's receipt for a job (anyone may call). Starts the challenge window.
    function submitReceipt(uint256 jobId, bytes32 outputHash, bytes calldata signature) external {
        Job storage j = _jobs[jobId];
        if (j.status != Status.Created) revert WrongStatus(jobId, j.status);
        if (block.timestamp > j.deadline) revert DeadlinePassed(j.deadline);
        bytes32 digest = receiptDigest(jobId, j.modelId, j.inputHash, outputHash);
        if (!SignatureChecker.isValidSignatureNow(_providers[j.provider].signer, digest, signature)) {
            revert InvalidSignature();
        }
        uint48 finalizeAfter = uint48(block.timestamp) + _params.challengeWindow;
        j.outputHash = outputHash;
        j.finalizeAfter = finalizeAfter;
        j.status = Status.Submitted;
        emit ReceiptSubmitted(jobId, outputHash, finalizeAfter);
    }

    function finalize(uint256 jobId) external {
        Job storage j = _jobs[jobId];
        if (j.status != Status.Submitted) revert WrongStatus(jobId, j.status);
        if (block.timestamp < j.finalizeAfter) revert ChallengeWindowOpen(j.finalizeAfter);
        j.status = Status.Finalized;
        Provider storage p = _providers[j.provider];
        _unlock(p, j.collateral);
        p.completed += 1;
        uint256 toProvider = uint256(j.price) - j.fee;
        _totalEscrow -= j.price;
        feesAccrued += j.fee;
        _credit(j.provider, toProvider);
        emit JobFinalized(jobId, toProvider, j.fee);
    }

    function reclaim(uint256 jobId) external {
        Job storage j = _jobs[jobId];
        if (j.status != Status.Created) revert WrongStatus(jobId, j.status);
        if (block.timestamp <= j.deadline) revert DeadlineNotPassed(j.deadline);
        j.status = Status.Reclaimed;
        Provider storage p = _providers[j.provider];
        _unlock(p, j.collateral);
        p.missed += 1;
        _totalEscrow -= j.price;
        _credit(j.buyer, j.price);
        emit JobReclaimed(jobId, j.price);
    }

    /// @notice Pay the caller's credit (refunds, earnings) to the caller.
    function claim() external nonReentrant returns (uint256 amount) {
        amount = claimable[msg.sender];
        if (amount == 0) revert NothingToWithdraw();
        claimable[msg.sender] = 0;
        _totalClaimable -= amount;
        token.safeTransfer(msg.sender, amount);
        emit Claimed(msg.sender, amount);
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    function params() external view returns (Params memory) {
        return _params;
    }

    function providerOf(address provider) external view returns (Provider memory) {
        return _providers[provider];
    }

    function jobOf(uint256 jobId) external view returns (Job memory) {
        return _jobs[jobId];
    }

    /// @notice Everything the contract owes: stakes (free, locked, unstaking), escrowed prices, credits and fees.
    function liabilities() public view returns (uint256) {
        return _totalStake + _totalEscrow + _totalClaimable + feesAccrued;
    }

    /// @notice Token balance not owed to anyone (funds the next `createJob` in the same transaction).
    function surplus() public view returns (uint256) {
        uint256 balance = token.balanceOf(address(this));
        uint256 owed = liabilities();
        return balance > owed ? balance - owed : 0;
    }

    function quoteDigest(Quote calldata q) public view returns (bytes32) {
        return _hashTypedDataV4(
            keccak256(
                abi.encode(
                    QUOTE_TYPEHASH, q.provider, q.buyer, q.modelId, q.inputHash, q.price, q.deadline, q.expiry, q.nonce
                )
            )
        );
    }

    function receiptDigest(uint256 jobId, bytes32 modelId, bytes32 inputHash, bytes32 outputHash)
        public
        view
        returns (bytes32)
    {
        return _hashTypedDataV4(keccak256(abi.encode(RECEIPT_TYPEHASH, jobId, modelId, inputHash, outputHash)));
    }

    // ------------------------------------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------------------------------------

    function _setParams(Params memory p) private {
        if (
            p.feeBps > MAX_FEE_BPS || p.collateralBps > MAX_COLLATERAL_BPS || p.minStake == 0
                || p.challengeWindow > MAX_DELAY || p.unstakeDelay > MAX_DELAY || p.unstakeDelay < p.challengeWindow
        ) revert InvalidParams();
        _params = p;
        emit ParamsSet(p);
    }

    function _registered(address provider) private view returns (Provider storage p) {
        p = _providers[provider];
        if (p.signer == address(0)) revert NotRegistered(provider);
    }

    function _unlock(Provider storage p, uint128 collateral) private {
        p.locked -= collateral;
        p.stake += collateral;
    }

    function _credit(address account, uint256 amount) private {
        claimable[account] += amount;
        _totalClaimable += amount;
    }

    /// @dev Escrow `price` for a new job: caller's credit, then unaccounted balance, then transferFrom.
    function _fund(uint128 price) private {
        uint256 need = price;
        uint256 owedBefore = liabilities(); // escrow not yet counted
        uint256 fromCredit = claimable[msg.sender] < need ? claimable[msg.sender] : need;
        if (fromCredit != 0) {
            claimable[msg.sender] -= fromCredit;
            _totalClaimable -= fromCredit;
            need -= fromCredit;
        }
        uint256 balance = token.balanceOf(address(this));
        uint256 spare = balance > owedBefore ? balance - owedBefore : 0;
        uint256 fromSurplus = spare < need ? spare : need;
        need -= fromSurplus;
        _totalEscrow += price;
        if (need != 0) token.safeTransferFrom(msg.sender, address(this), need);
    }
}
