// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {Base64} from "@openzeppelin/contracts/utils/Base64.sol";
import {Script} from "forge-std/Script.sol";

/// @notice Local-Anvil-only signing helpers for scripts (throwaway keys; nothing here controls real funds).
abstract contract ScriptSigning is Script {
    uint256 internal constant P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551;
    /// @dev Throwaway test passkey for local Anvil only.
    uint256 internal constant DEMO_PASSKEY = 0x5EED0F1A9E2700000000000000000000000000000000000000000000000000AB;

    /// @dev A WebAuthn assertion in the browser's format, signed with the demo passkey (UP+UV).
    function _webauthn(bytes32 challenge) internal pure returns (bytes memory) {
        string memory clientDataJSON = string.concat(
            '{"type":"webauthn.get","challenge":"',
            Base64.encodeURL(abi.encodePacked(challenge)),
            '","origin":"http://localhost:13000","crossOrigin":false}'
        );
        bytes memory authData = abi.encodePacked(sha256("localhost"), bytes1(0x05), uint32(1));
        (bytes32 r, bytes32 s) =
            vm.signP256(DEMO_PASSKEY, sha256(abi.encodePacked(authData, sha256(bytes(clientDataJSON)))));
        if (uint256(s) > P256_N / 2) s = bytes32(P256_N - uint256(s));
        return abi.encode(r, s, uint256(23), uint256(1), authData, clientDataJSON);
    }
}
