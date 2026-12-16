// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../src/compute/ComputeMarketplace.sol";
import {AgentAccount} from "../src/core/AgentAccount.sol";
import {AgentAccountFactory} from "../src/core/AgentAccountFactory.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";
import {SessionKeyValidator} from "../src/modules/SessionKeyValidator.sol";
import {ScriptSigning} from "./utils/ScriptSigning.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 6b gate setup (Anvil 31337 only), on top of `make up-gasless` (canonical EntryPoint v0.7 and the
///         deployment in deployments/31337.json): a ComputeMarketplace, a staked provider whose worker signs quotes
///         and receipts with a separate key, and a fresh AgentRail account whose agent session may only
///         `USDC.transfer(marketplace, <= 5 USDC)` and `marketplace.createJob` (ADR-044 surplus funding). The account
///         pays gas from its EntryPoint deposit. Writes e2e-out/phase6-env.txt (KEY=value; throwaway local keys).
contract Phase6Compute is ScriptSigning {
    uint256 internal constant AGENT = 0xA6E176;
    uint256 internal constant PROVIDER = 0xC0FFEE06;
    uint256 internal constant WORKER_SIGNER = 0x51C4E606;
    uint128 internal constant STAKE = 100_000_000; // 100 USDC
    string internal constant OUT = "e2e-out/phase6-env.txt";

    function run() external {
        require(block.chainid == 31_337, "Phase6Compute: local Anvil only");
        uint256 deployerKey = vm.envUint("ANVIL_DEPLOYER_PRIVATE_KEY");
        address payable deployer = payable(vm.addr(deployerKey));
        string memory dep = vm.readFile("deployments/31337.json");
        IEntryPoint ep = IEntryPoint(vm.parseJsonAddress(dep, ".entryPoint"));
        AgentAccountFactory factory = AgentAccountFactory(vm.parseJsonAddress(dep, ".factory"));
        address passkey = vm.parseJsonAddress(dep, ".passkeyValidator");
        SessionKeyValidator sessions = SessionKeyValidator(vm.parseJsonAddress(dep, ".sessionValidator"));
        MockUSDC usdc = MockUSDC(vm.parseJsonAddress(dep, ".token"));
        address provider = vm.addr(PROVIDER);
        uint256 salt = vm.envOr("COMPUTE_SALT", block.timestamp);

        vm.startBroadcast(deployerKey);
        ComputeMarketplace market = new ComputeMarketplace(
            IERC20(address(usdc)),
            deployer,
            ComputeMarketplace.Params({
                unstakeDelay: 2 hours,
                challengeWindow: 5 minutes,
                feeBps: 100,
                collateralBps: 15_000,
                minStake: 10_000_000
            })
        );
        (uint256 x, uint256 y) = vm.publicKeyP256(DEMO_PASSKEY);
        bytes memory initData = abi.encode(bytes32(x), bytes32(y), true, bytes("phase6-demo-passkey"));
        address account = factory.getAddress(initData, salt);
        usdc.mint(account, 20_000_000); // 20 USDC
        usdc.mint(provider, STAKE);
        ep.depositTo{value: 1 ether}(account);
        (bool ok,) = payable(provider).call{value: 1 ether}("");
        require(ok, "fund provider");
        vm.stopBroadcast();

        vm.startBroadcast(PROVIDER);
        usdc.approve(address(market), STAKE);
        market.register(vm.addr(WORKER_SIGNER), STAKE);
        vm.stopBroadcast();

        address[] memory recipients = new address[](1);
        recipients[0] = address(market);
        SessionKeyValidator.CallPermission[] memory calls = new SessionKeyValidator.CallPermission[](1);
        calls[0] = SessionKeyValidator.CallPermission({target: address(market), selector: market.createJob.selector});
        SessionKeyValidator.SessionConfig memory cfg = SessionKeyValidator.SessionConfig({
            validAfter: uint48(block.timestamp - 60),
            validUntil: uint48(block.timestamp + 7 days),
            token: address(usdc),
            maxPerTx: 5_000_000,
            dailyLimit: 50_000_000,
            maxTxPerDay: 20,
            allow1271: false
        });
        bytes memory sessionInit = abi.encode(vm.addr(AGENT), cfg, recipients, calls);

        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0].sender = account;
        ops[0].nonce = 0;
        ops[0].initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (initData, salt)));
        ops[0].callData = abi.encodeCall(AgentAccount.installModule, (1, address(sessions), sessionInit));
        ops[0].accountGasLimits = bytes32((uint256(1_500_000) << 128) | uint256(500_000));
        ops[0].preVerificationGas = 80_000;
        ops[0].gasFees = bytes32((uint256(1 gwei) << 128) | uint256(2 gwei));
        ops[0].signature = abi.encodePacked(passkey, _webauthn(ep.getUserOpHash(ops[0])));
        vm.startBroadcast(deployerKey);
        ep.handleOps(ops, deployer);
        vm.stopBroadcast();
        require(sessions.isSessionActive(account, vm.addr(AGENT)), "agent session missing");

        if (vm.exists(OUT)) vm.removeFile(OUT);
        vm.writeLine(OUT, string.concat("PHASE6_MARKETPLACE=", vm.toString(address(market))));
        vm.writeLine(OUT, string.concat("PHASE6_USDC=", vm.toString(address(usdc))));
        vm.writeLine(OUT, string.concat("PHASE6_ACCOUNT=", vm.toString(account)));
        vm.writeLine(OUT, string.concat("PHASE6_VALIDATOR=", vm.toString(address(sessions))));
        vm.writeLine(OUT, string.concat("PHASE6_AGENT=", vm.toString(vm.addr(AGENT))));
        vm.writeLine(OUT, string.concat("PHASE6_AGENT_KEY=", vm.toString(bytes32(AGENT))));
        vm.writeLine(OUT, string.concat("PHASE6_PROVIDER=", vm.toString(provider)));
        vm.writeLine(OUT, string.concat("PHASE6_PROVIDER_KEY=", vm.toString(bytes32(PROVIDER))));
        vm.writeLine(OUT, string.concat("PHASE6_WORKER_SIGNER=", vm.toString(vm.addr(WORKER_SIGNER))));
        vm.writeLine(OUT, string.concat("PHASE6_WORKER_SIGNER_KEY=", vm.toString(bytes32(WORKER_SIGNER))));
    }
}
