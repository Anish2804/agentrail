// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../../src/compute/ComputeMarketplace.sol";
import {ComputeTest} from "../utils/ComputeTest.sol";

/// @notice Cross-language vectors for the marketplace's EIP-712 digests (asserted by pytest,
///         services/shared/tests/test_compute.py). `WRITE_VECTORS=1 forge test --mc ComputeVectorsTest` rewrites
///         e2e-out/compute_vectors.json; copy it to test/vectors/.
contract ComputeVectorsTest is ComputeTest {
    function test_vectors() public {
        ComputeMarketplace.Quote memory q = ComputeMarketplace.Quote({
            provider: provider,
            buyer: buyer,
            modelId: MODEL,
            inputHash: INPUT,
            price: PRICE,
            deadline: 1_800_000_600,
            expiry: 1_800_000_060,
            nonce: 42
        });
        bytes32 qd = market.quoteDigest(q);
        bytes32 rd = market.receiptDigest(7, MODEL, INPUT, OUTPUT);
        bytes32 ad = market.attestationDigest(7, OUTPUT, WRONG);
        string memory o = "v";
        vm.serializeUint(o, "chainId", block.chainid);
        vm.serializeAddress(o, "marketplace", address(market));
        vm.serializeAddress(o, "provider", provider);
        vm.serializeAddress(o, "buyer", buyer);
        vm.serializeBytes32(o, "modelId", MODEL);
        vm.serializeBytes32(o, "inputHash", INPUT);
        vm.serializeBytes32(o, "outputHash", OUTPUT);
        vm.serializeUint(o, "price", PRICE);
        vm.serializeUint(o, "deadline", q.deadline);
        vm.serializeUint(o, "expiry", q.expiry);
        vm.serializeUint(o, "nonce", q.nonce);
        vm.serializeUint(o, "jobId", 7);
        vm.serializeBytes32(o, "quoteDigest", qd);
        vm.serializeBytes(o, "quoteSignature", signQuote(q));
        vm.serializeAddress(o, "signer", worker);
        vm.serializeBytes32(o, "attestedOutputHash", WRONG);
        vm.serializeBytes32(o, "attestationDigest", ad);
        vm.serializeAddress(o, "verifier", verifiers[0]);
        vm.serializeBytes(o, "attestationSignature", sign(verifierKeys[0], ad));
        string memory json = vm.serializeBytes32(o, "receiptDigest", rd);
        if (vm.envOr("WRITE_VECTORS", false)) vm.writeJson(json, "e2e-out/compute_vectors.json");

        string memory committed = vm.readFile("test/vectors/compute_vectors.json");
        assertEq(vm.parseJsonBytes32(committed, ".quoteDigest"), qd, "quote digest drift");
        assertEq(vm.parseJsonBytes32(committed, ".receiptDigest"), rd, "receipt digest drift");
        assertEq(vm.parseJsonBytes32(committed, ".attestationDigest"), ad, "attestation digest drift");
        assertEq(vm.parseJsonAddress(committed, ".marketplace"), address(market));
    }
}
