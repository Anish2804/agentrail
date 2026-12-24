// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../src/compute/ComputeMarketplace.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Script, console} from "forge-std/Script.sol";

/// @notice Adds a ComputeMarketplace to an existing deployment (run Deploy.s.sol first) and records it as `marketplace`
///         in deployments/<chainId>.json. Local Anvil (31337) and Base Sepolia (84532) ONLY.
///
/// Env: DEPLOYER_PRIVATE_KEY (owner), optional MARKETPLACE_VERIFIERS (comma-separated addresses). Without at least two
/// verifiers no challenge can be decided: it expires and the receipt stands (ADR-047).
contract DeployMarketplace is Script {
    function run() external {
        require(block.chainid == 31_337 || block.chainid == 84_532, "DeployMarketplace: Anvil or Base Sepolia only");
        string memory path = string.concat("deployments/", vm.toString(block.chainid), ".json");
        address token = vm.parseJsonAddress(vm.readFile(path), ".token");
        require(token.code.length > 0, "DeployMarketplace: the deployment is not on this chain");
        uint256 key = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address[] memory verifiers = vm.envOr("MARKETPLACE_VERIFIERS", ",", new address[](0));

        vm.startBroadcast(key);
        ComputeMarketplace market = new ComputeMarketplace(
            IERC20(token),
            vm.addr(key),
            ComputeMarketplace.Params({
                unstakeDelay: 2 hours,
                challengeWindow: 5 minutes,
                feeBps: 100,
                collateralBps: 15_000,
                minStake: 10_000_000 // 10 USDC
            }),
            ComputeMarketplace.DisputeParams({
                verdictWindow: 10 minutes,
                challengeBondBps: 10_000, // bond = the price, at least 0.1 USDC
                slashRewardBps: 5000,
                falseChallengeRewardBps: 5000,
                threshold: 2,
                minChallengeBond: 100_000
            })
        );
        for (uint256 i; i < verifiers.length; ++i) {
            market.setVerifier(verifiers[i], true);
        }
        vm.stopBroadcast();

        vm.writeJson(vm.toString(address(market)), path, ".marketplace");
        console.log("marketplace written to", path);
    }
}
