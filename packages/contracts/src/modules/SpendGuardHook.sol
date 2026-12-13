// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {RollingWindow} from "../libraries/RollingWindow.sol";
import {IERC7579Hook, MODULE_TYPE_HOOK} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// @title SpendGuardHook
/// @notice Account-wide rolling 24-hour outflow cap per asset (ERC-7579 global hook).
///
/// The account calls `preCheck` before and `postCheck` after every execution (and module install/configure). The hook
/// snapshots the balance of each guarded asset, measures the net decrease across the call, and records it in an exact
/// rolling 24h window ({RollingWindow}); if the window would exceed the cap, `postCheck` reverts and the whole
/// execution is undone. Because it measures balances, it catches every outflow path through the account (transfers,
/// approvals pulled in the same call, calls to allowlisted contracts), whichever key signed the op. It is a second,
/// key-independent line of defence behind per-session limits.
///
/// Scope (ADR-028): net outflow per execution (inflows in the same call offset outflows); executions only, so ERC-1271
/// signatures settled by third parties (x402 transferWithAuthorization) are NOT seen; asset address(0) means the
/// native coin. The kill switch is in the account core (ADR-019), not here. The owner changes caps through
/// `AgentAccount.configureModule` and can always uninstall the hook (uninstall bypasses hooks).
contract SpendGuardHook is IERC7579Hook {
    using RollingWindow for RollingWindow.Window;

    uint256 public constant MAX_ASSETS = 8;
    /// @dev Bounds the window queue (and so the pruning cost of a single call).
    uint256 public constant MAX_OUTFLOWS_PER_WINDOW = 256;

    event CapSet(address indexed account, address indexed asset, uint128 cap);
    event Outflow(address indexed account, address indexed asset, uint256 amount, uint256 windowSum);

    error AlreadyInstalled(address account);
    error NotInstalled(address account);
    error TooManyAssets();
    error LengthMismatch();

    mapping(address account => bool) public isInstalled;
    mapping(address account => uint64) private _epoch;
    mapping(address account => address[]) private _assets;
    mapping(address account => mapping(address asset => uint128)) private _caps;
    mapping(address account => mapping(uint64 epoch => mapping(address asset => RollingWindow.Window))) private
        _windows;

    // ------------------------------------------------------------------------------------------------
    // ERC-7579 module
    // ------------------------------------------------------------------------------------------------

    /// @param data abi.encode(address[] assets, uint128[] caps)
    function onInstall(bytes calldata data) external {
        if (isInstalled[msg.sender]) revert AlreadyInstalled(msg.sender);
        isInstalled[msg.sender] = true;
        if (data.length == 0) return;
        (address[] memory assets, uint128[] memory caps) = abi.decode(data, (address[], uint128[]));
        if (assets.length != caps.length) revert LengthMismatch();
        for (uint256 i; i < assets.length; ++i) {
            _setCap(msg.sender, assets[i], caps[i]);
        }
    }

    function onUninstall(bytes calldata) external {
        if (!isInstalled[msg.sender]) revert NotInstalled(msg.sender);
        address[] storage assets = _assets[msg.sender];
        for (uint256 i; i < assets.length; ++i) {
            delete _caps[msg.sender][assets[i]];
        }
        delete _assets[msg.sender];
        // A new epoch gives a later reinstall fresh windows.
        _epoch[msg.sender] += 1;
        isInstalled[msg.sender] = false;
    }

    function isModuleType(uint256 moduleTypeId) external pure returns (bool) {
        return moduleTypeId == MODULE_TYPE_HOOK;
    }

    // ------------------------------------------------------------------------------------------------
    // Owner configuration (through AgentAccount.configureModule)
    // ------------------------------------------------------------------------------------------------

    /// @notice Sets the rolling 24h outflow cap of `asset` for the calling account. cap 0 stops guarding the asset.
    function setCap(address asset, uint128 cap) external {
        if (!isInstalled[msg.sender]) revert NotInstalled(msg.sender);
        _setCap(msg.sender, asset, cap);
    }

    // ------------------------------------------------------------------------------------------------
    // Hook
    // ------------------------------------------------------------------------------------------------

    /// @inheritdoc IERC7579Hook
    function preCheck(address, uint256, bytes calldata) external view returns (bytes memory hookData) {
        address[] memory assets = _assets[msg.sender];
        uint256[] memory balances = new uint256[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            balances[i] = _balanceOf(assets[i], msg.sender);
        }
        // Carry the asset list: a configure call inside the hooked function may change it before postCheck.
        return abi.encode(assets, balances);
    }

    /// @inheritdoc IERC7579Hook
    function postCheck(bytes calldata hookData) external {
        (address[] memory assets, uint256[] memory before) = abi.decode(hookData, (address[], uint256[]));
        uint64 epoch = _epoch[msg.sender];
        for (uint256 i; i < assets.length; ++i) {
            uint256 afterBal = _balanceOf(assets[i], msg.sender);
            if (afterBal >= before[i]) continue;
            uint256 outflow = before[i] - afterBal;
            uint128 cap = _caps[msg.sender][assets[i]];
            // Asset unguarded during this call (cap removed inside it): nothing to enforce.
            if (cap == 0) continue;
            // Reverts with RollingWindow.WindowLimitExceeded(attemptedWindowSum, cap) when over the cap.
            uint256 windowSum =
                _windows[msg.sender][epoch][assets[i]].record(outflow, cap, MAX_OUTFLOWS_PER_WINDOW, block.timestamp);
            emit Outflow(msg.sender, assets[i], outflow, windowSum);
        }
    }

    // ------------------------------------------------------------------------------------------------
    // Views
    // ------------------------------------------------------------------------------------------------

    function assetsOf(address account) external view returns (address[] memory) {
        return _assets[account];
    }

    function capOf(address account, address asset) external view returns (uint128) {
        return _caps[account][asset];
    }

    /// @notice Net outflow of `asset` and number of outflows in the trailing 24 hours.
    function spentInWindow(address account, address asset) external view returns (uint256 sum, uint256 count) {
        return _windows[account][_epoch[account]][asset].current(block.timestamp);
    }

    // ------------------------------------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------------------------------------

    function _setCap(address account, address asset, uint128 cap) private {
        address[] storage assets = _assets[account];
        bool known = _caps[account][asset] != 0;
        if (cap == 0) {
            if (known) {
                for (uint256 i; i < assets.length; ++i) {
                    if (assets[i] == asset) {
                        assets[i] = assets[assets.length - 1];
                        assets.pop();
                        break;
                    }
                }
            }
        } else if (!known) {
            if (assets.length == MAX_ASSETS) revert TooManyAssets();
            assets.push(asset);
        }
        _caps[account][asset] = cap;
        emit CapSet(account, asset, cap);
    }

    function _balanceOf(address asset, address account) private view returns (uint256) {
        return asset == address(0) ? account.balance : IERC20(asset).balanceOf(account);
    }
}
