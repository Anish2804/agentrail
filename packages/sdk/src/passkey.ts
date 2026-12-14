import {
  bytesToHex,
  concat,
  encodeAbiParameters,
  hexToBytes,
  stringToBytes,
  type Address,
  type Hex,
} from "viem";

/** P-256 group order. */
export const P256_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551n;

export interface WebAuthnAssertion {
  readonly authenticatorData: Hex;
  readonly clientDataJSON: string;
  readonly r: bigint;
  readonly s: bigint;
}

/** base64url (no padding) of the 32-byte challenge, as browsers put it in clientDataJSON. */
export function base64UrlChallenge(challenge: Hex): string {
  return base64Url(hexToBytes(challenge));
}

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

/** RFC 4648 base64url without padding (portable: no Buffer / btoa). */
export function base64Url(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 3) {
    const n = ((bytes[i] ?? 0) << 16) | ((bytes[i + 1] ?? 0) << 8) | (bytes[i + 2] ?? 0);
    const chars = i + 2 < bytes.length ? 4 : i + 1 < bytes.length ? 3 : 2;
    for (let k = 0; k < chars; k++) out += B64.charAt((n >> (18 - 6 * k)) & 63);
  }
  return out;
}

function byteIndexOf(haystack: Uint8Array, needle: Uint8Array): number {
  outer: for (let i = 0; i + needle.length <= haystack.length; i++) {
    for (let j = 0; j < needle.length; j++) if (haystack[i + j] !== needle[j]) continue outer;
    return i;
  }
  return -1;
}

/**
 * PasskeyValidator signature (OZ `WebAuthn.tryDecodeAuth` flat layout), prefixed with the validator address:
 * `validator || abi.encode(r, s, challengeIndex, typeIndex, authenticatorData, clientDataJSON)`. `s` is normalised
 * to the lower half of the curve order (OZ rejects malleable high-s signatures).
 */
export function encodePasskeySignature(validator: Address, a: WebAuthnAssertion): Hex {
  const json = stringToBytes(a.clientDataJSON);
  const challengeIndex = byteIndexOf(json, stringToBytes('"challenge":"'));
  const typeIndex = byteIndexOf(json, stringToBytes('"type":"webauthn.get"'));
  if (challengeIndex < 0 || typeIndex < 0) throw new Error("clientDataJSON lacks challenge or type");
  const s = a.s > P256_N / 2n ? P256_N - a.s : a.s;
  const body = encodeAbiParameters(
    [
      { type: "uint256" },
      { type: "uint256" },
      { type: "uint256" },
      { type: "uint256" },
      { type: "bytes" },
      { type: "string" },
    ],
    [a.r, s, BigInt(challengeIndex), BigInt(typeIndex), a.authenticatorData, a.clientDataJSON],
  );
  return concat([validator, body]);
}

/** PasskeyValidator init data: abi.encode(bytes32 x, bytes32 y, bool requireUV, bytes credentialId). */
export function encodePasskeyInitData(
  x: Hex,
  y: Hex,
  requireUserVerification: boolean,
  credentialId: Hex,
): Hex {
  return encodeAbiParameters(
    [{ type: "bytes32" }, { type: "bytes32" }, { type: "bool" }, { type: "bytes" }],
    [x, y, requireUserVerification, credentialId],
  );
}

export function credentialIdFromString(id: string): Hex {
  return bytesToHex(stringToBytes(id));
}
