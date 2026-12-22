// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";
import {PasskeyValidator} from "../src/modules/PasskeyValidator.sol";
import {RecoveryExecutor} from "../src/modules/RecoveryExecutor.sol";
import {SessionKeyValidator} from "../src/modules/SessionKeyValidator.sol";
import {SpendGuardHook} from "../src/modules/SpendGuardHook.sol";
import {AgentPaymaster} from "../src/paymaster/AgentPaymaster.sol";
import {IEntryPoint} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Script, console} from "forge-std/Script.sol";

/// @notice Deploys the AgentRail contracts against the canonical EntryPoint v0.7 and writes
///         deployments/<chainId>.json. Local Anvil (31337) and Base Sepolia (84532) ONLY: any other chain reverts.
///
/// Env: DEPLOYER_PRIVATE_KEY, SPONSOR_ADDRESS (paymaster signer; its key lives only in the sponsor service),
///      optional PAYMASTER_DEPOSIT_WEI, PAYMASTER_STAKE_WEI, FACTORY_STAKE_WEI, UNSTAKE_DELAY_SEC, MAX_COST_PER_OP_WEI.
/// Token: Anvil deploys MockUSDC; Base Sepolia uses Circle USDC (address verified, CLAUDE.md "Addresses").
contract Deploy is Script {
    address internal constant ENTRYPOINT_V07 = 0x0000000071727De22E5E9d8BAf0edAc6f37da032;
    address internal constant BASE_SEPOLIA_USDC = 0x036CbD53842c5426634e7929541eC2318f3dCF7e;
    uint256 internal constant ANVIL = 31_337;
    uint256 internal constant BASE_SEPOLIA = 84_532;

    function run() external {
        require(block.chainid == ANVIL || block.chainid == BASE_SEPOLIA, "Deploy: Anvil or Base Sepolia only");
        require(ENTRYPOINT_V07.code.length > 0, "Deploy: EntryPoint v0.7 missing (Anvil: scripts/anvil-canonical.sh)");
        uint256 key = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address deployer = vm.addr(key);
        address sponsor = vm.envAddress("SPONSOR_ADDRESS");
        uint256 deposit = vm.envOr("PAYMASTER_DEPOSIT_WEI", uint256(1 ether));
        uint256 pmStake = vm.envOr("PAYMASTER_STAKE_WEI", uint256(1 ether));
        uint256 factoryStake = vm.envOr("FACTORY_STAKE_WEI", uint256(1 ether));
        uint32 unstakeDelay = uint32(vm.envOr("UNSTAKE_DELAY_SEC", uint256(1 days)));
        uint128 maxCost = uint128(vm.envOr("MAX_COST_PER_OP_WEI", uint256(0.02 ether)));
        IEntryPoint ep = IEntryPoint(ENTRYPOINT_V07);

        vm.startBroadcast(key);
        PasskeyValidator passkey = new PasskeyValidator();
        RecoveryExecutor recovery = new RecoveryExecutor();
        AgentAccountFactory factory = new AgentAccountFactory(ep, address(passkey), address(recovery), deployer);
        SessionKeyValidator sessions = new SessionKeyValidator();
        SpendGuardHook guard = new SpendGuardHook();
        address token = block.chainid == BASE_SEPOLIA ? BASE_SEPOLIA_USDC : address(new MockUSDC(deployer));
        AgentPaymaster pm = new AgentPaymaster(
            ep,
            IERC20(token),
            deployer,
            sponsor,
            AgentPaymaster.Config({
                maxCostPerOp: maxCost,
                minTokenPerNative: 100e6, // 100 USDC per ETH floor
                postOpOverheadGas: 60_000, // >= measured postOp + EntryPoint bookkeeping (snapshots/paymaster.json)
                minPostOpGas: 60_000
            })
        );
        pm.deposit{value: deposit}();
        // ERC-7562: TOKEN mode returns a context and writes token storage in validation; initCode ops need a staked
        // factory (ADR-022). Both stake.
        pm.addStake{value: pmStake}(unstakeDelay);
        factory.addStake{value: factoryStake}(unstakeDelay);
        vm.stopBroadcast();

        string memory o = "deployment";
        vm.serializeUint(o, "chainId", block.chainid);
        vm.serializeAddress(o, "entryPoint", ENTRYPOINT_V07);
        vm.serializeAddress(o, "passkeyValidator", address(passkey));
        vm.serializeAddress(o, "factory", address(factory));
        vm.serializeAddress(o, "sessionValidator", address(sessions));
        vm.serializeAddress(o, "recoveryExecutor", address(recovery));
        vm.serializeAddress(o, "spendGuardHook", address(guard));
        vm.serializeAddress(o, "token", token);
        vm.serializeAddress(o, "sponsor", sponsor);
        vm.serializeAddress(o, "owner", deployer);
        vm.serializeUint(o, "deployedAtBlock", block.number);
        string memory json = vm.serializeAddress(o, "paymaster", address(pm));
        string memory path = string.concat("deployments/", vm.toString(block.chainid), ".json");
        vm.writeJson(json, path);
        console.log("deployment written to", path);
    }
}
