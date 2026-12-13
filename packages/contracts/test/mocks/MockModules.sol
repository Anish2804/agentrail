// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {PackedUserOperation} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {
    IERC7579Execution,
    IERC7579Hook,
    IERC7579Module,
    IERC7579Validator
} from "@openzeppelin/contracts/interfaces/draft-IERC7579.sol";

/// @dev Test-only validator with a configurable verdict. Records what it was handed.
contract MockValidator is IERC7579Validator {
    uint256 public validationData;
    bytes4 public erc1271Result = 0x1626ba7e;
    bool public revert1271;
    bool public revertOnUninstall;
    bytes public lastSignature;
    mapping(address => bool) public installed;

    function setValidationData(uint256 v) external {
        validationData = v;
    }

    function set1271(bytes4 r, bool doRevert) external {
        erc1271Result = r;
        revert1271 = doRevert;
    }

    function setRevertOnUninstall(bool v) external {
        revertOnUninstall = v;
    }

    function onInstall(bytes calldata) external {
        installed[msg.sender] = true;
    }

    function onUninstall(bytes calldata) external {
        require(!revertOnUninstall, "MockValidator: uninstall blocked");
        installed[msg.sender] = false;
    }

    function isModuleType(uint256 t) external pure returns (bool) {
        return t == 1;
    }

    bytes public lastGuardSignature;
    bytes public lastGuardCall;
    uint256 public guardCalls;
    bool public revertGuard;

    function setRevertGuard(bool v) external {
        revertGuard = v;
    }

    /// @dev IExecutionGuard: records what the account passed in the execution phase.
    function onExecuteUserOp(bytes calldata sig, bytes calldata executeCall) external {
        require(!revertGuard, "MockValidator: guard revert");
        lastGuardSignature = sig;
        lastGuardCall = executeCall;
        guardCalls++;
    }

    function validateUserOp(PackedUserOperation calldata op, bytes32) external returns (uint256) {
        lastSignature = op.signature;
        return validationData;
    }

    function isValidSignatureWithSender(address, bytes32, bytes calldata) external view returns (bytes4) {
        require(!revert1271, "MockValidator: 1271 revert");
        return erc1271Result;
    }
}

/// @dev Test-only executor that forwards to executeFromExecutor.
contract MockExecutor is IERC7579Module {
    function onInstall(bytes calldata) external {}
    function onUninstall(bytes calldata) external {}

    function isModuleType(uint256 t) external pure returns (bool) {
        return t == 2;
    }

    function exec(address account, bytes32 mode, bytes calldata data) external returns (bytes[] memory) {
        return IERC7579Execution(account).executeFromExecutor(mode, data);
    }
}

/// @dev Test-only hook that records every pre/post check and can be told to revert.
contract MockHook is IERC7579Hook {
    struct Pre {
        address msgSender;
        uint256 value;
        bytes4 selector;
    }

    Pre[] public pres;
    uint256 public posts;
    bool public shouldRevert;

    function setRevert(bool v) external {
        shouldRevert = v;
    }

    function onInstall(bytes calldata) external {}
    function onUninstall(bytes calldata) external {}

    function isModuleType(uint256 t) external pure returns (bool) {
        return t == 4;
    }

    function preCheck(address msgSender, uint256 value, bytes calldata msgData) external returns (bytes memory) {
        require(!shouldRevert, "MockHook: blocked");
        pres.push(Pre(msgSender, value, bytes4(msgData[:4])));
        return abi.encode(pres.length);
    }

    function postCheck(bytes calldata hookData) external {
        require(!shouldRevert, "MockHook: blocked");
        require(abi.decode(hookData, (uint256)) == pres.length, "MockHook: hookData mismatch");
        posts++;
    }

    function preCount() external view returns (uint256) {
        return pres.length;
    }
}

/// @dev Module that claims to be of every type (to test type mismatch and multi-type handling).
contract MockWrongTypeModule is IERC7579Module {
    function onInstall(bytes calldata) external {}
    function onUninstall(bytes calldata) external {}

    function isModuleType(uint256) external pure returns (bool) {
        return false;
    }
}

/// @dev Plain call target.
contract MockTarget {
    uint256 public value;
    address public lastCaller;

    event Called(address caller, uint256 value, uint256 arg);

    error Boom();

    function setValue(uint256 v) external payable returns (uint256) {
        value = v;
        lastCaller = msg.sender;
        emit Called(msg.sender, msg.value, v);
        return v * 2;
    }

    function boom() external pure {
        revert Boom();
    }
}
