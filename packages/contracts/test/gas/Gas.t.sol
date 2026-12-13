// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {P256} from "@openzeppelin/contracts/utils/cryptography/P256.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Gas measurements recorded with forge's gas snapshots (snapshots/*.json).
///         Each snapshot group is named after the P-256 path actually used:
///           default profile (cancun, no precompile) -> snapshots/gas_solidity.json
///           gas-osaka profile (EIP-7951 precompile at 0x100) -> snapshots/gas_precompile.json
///         Reproduce: `make gas` (runs both profiles).
contract GasTest is AgentRailTest {
    address internal merchant = makeAddr("merchant");

    /// @dev RIP-7212 / EIP-7951 valid test vector. A precompile answers it with a 32-byte 1; an absent precompile
    ///      (empty account) returns no data. (Invalid inputs also return no data, so a valid vector is required.)
    bytes internal constant P256_VECTOR =
        hex"4cee90eb86eaa050036147a12d49004b6b9c72bd725d39d4785011fe190f0b4da73bd4903f0ce3b639bbbf6e8e80d16931ff4bcf5993d58468e8fb19086e8cac36dbcd03009df8c59286b162af3bd7fcc0450c9aa81be5d10d312af6c66b1d604aebd3099c618202fcfe16ae7770b0c49ab5eadf74b754204a3bb6060e44eff37618b065f9832de4ca6ca971a7a1adc826d0f7c00181a5fb2ddf79ae00b4e10e";

    function _path() internal view returns (string memory) {
        (, bytes memory ret) = address(0x100).staticcall(P256_VECTOR);
        return ret.length == 32 ? "_precompile" : "_solidity";
    }

    /// @dev One snapshot file per P-256 path: snapshots/gas_precompile.json and snapshots/gas_solidity.json.
    function _group() internal view returns (string memory) {
        return string.concat("gas", _path());
    }

    function test_gas_accountDeploy_viaFactory() public {
        bytes memory init = initDataFor(0xB0B, true);
        vm.startSnapshotGas(_group(), "factory_createAccount");
        factory.createAccount(init, 99);
        vm.stopSnapshotGas();
    }

    function test_gas_passkeyUserOp_usdcTransfer() public {
        usdc.mint(address(account), 100 * USDC_1);
        handle(ownerOp(usdcTransferCall(merchant, USDC_1))); // warm the nonce + balances like a 2nd op in practice
        PackedUserOperation memory op = ownerOp(usdcTransferCall(merchant, USDC_1));
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.prank(bundler, bundler);
        vm.startSnapshotGas(_group(), "handleOps_passkey_usdcTransfer");
        ep.handleOps(ops, bundler);
        vm.stopSnapshotGas();
        assertEq(usdc.balanceOf(merchant), 2 * USDC_1);
    }

    function test_gas_passkeyUserOp_deployAndTransfer() public {
        uint256 key = 0xB0B;
        bytes memory init = initDataFor(key, true);
        address predicted = factory.getAddress(init, 5);
        usdc.mint(predicted, 10 * USDC_1);
        vm.deal(predicted, 1 ether);
        PackedUserOperation memory op = buildOp(predicted, usdcTransferCall(merchant, USDC_1));
        op.initCode = abi.encodePacked(address(factory), abi.encodeCall(factory.createAccount, (init, 5)));
        op = signWithPasskey(op, key);
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.prank(bundler, bundler);
        vm.startSnapshotGas(_group(), "handleOps_passkey_deployAndTransfer");
        ep.handleOps(ops, bundler);
        vm.stopSnapshotGas();
    }

    function test_gas_p256Verify_isolated() public {
        bytes32 h = keccak256("m");
        (bytes32 r, bytes32 s) = vm.signP256(OWNER_KEY, h);
        if (uint256(s) > P256_N / 2) s = bytes32(P256_N - uint256(s));
        Verifier v = new Verifier();
        vm.startSnapshotGas(_group(), "p256_verify");
        bool ok = v.verify(h, r, s, ownerX, ownerY);
        vm.stopSnapshotGas();
        assertTrue(ok);
        vm.startSnapshotGas(_group(), "p256_verifySolidity_forced");
        ok = v.verifySolidity(h, r, s, ownerX, ownerY);
        vm.stopSnapshotGas();
        assertTrue(ok);
    }
}

contract Verifier {
    function verify(bytes32 h, bytes32 r, bytes32 s, bytes32 x, bytes32 y) external view returns (bool) {
        return P256.verify(h, r, s, x, y);
    }

    function verifySolidity(bytes32 h, bytes32 r, bytes32 s, bytes32 x, bytes32 y) external view returns (bool) {
        return P256.verifySolidity(h, r, s, x, y);
    }
}
