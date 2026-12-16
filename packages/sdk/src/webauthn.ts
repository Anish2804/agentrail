import { bytesToHex, type Hex } from "viem";
import { P256_N, type WebAuthnAssertion } from "./passkey.js";

/**
 * Browser WebAuthn results -> what the PasskeyValidator needs (console, ADR-043). Pure byte parsing: no DOM types,
 * so it runs (and is tested) in Node too.
 *
 * - Registration: `AuthenticatorAttestationResponse.getPublicKey()` returns the credential's public key as a DER
 *   SubjectPublicKeyInfo. For ES256 (COSE -7) that is a fixed 26-byte header and an uncompressed point.
 * - Assertion: `AuthenticatorAssertionResponse.signature` is an ASN.1 DER `SEQUENCE { INTEGER r, INTEGER s }`.
 */

/** DER header of a P-256 (prime256v1) SubjectPublicKeyInfo with an uncompressed point (0x04 || x || y). */
const P256_SPKI_HEADER = Uint8Array.from([
  0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a, 0x86, 0x48,
  0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00, 0x04,
]);

export class WebAuthnFormatError extends Error {
  override name = "WebAuthnFormatError";
}

/** The P-256 public key (x, y as bytes32) in a DER SubjectPublicKeyInfo; refuses any other key type or layout. */
export function p256PublicKeyFromSpki(spki: Uint8Array): { x: Hex; y: Hex } {
  if (spki.length !== P256_SPKI_HEADER.length + 64) throw new WebAuthnFormatError("not a P-256 public key");
  for (let i = 0; i < P256_SPKI_HEADER.length; i++) {
    if (spki[i] !== P256_SPKI_HEADER[i]) throw new WebAuthnFormatError("not a P-256 public key");
  }
  const at = P256_SPKI_HEADER.length;
  return { x: bytesToHex(spki.slice(at, at + 32)), y: bytesToHex(spki.slice(at + 32, at + 64)) };
}

/** r and s of a DER ECDSA signature (strict: minimal lengths and integers, 1 <= r, s < n, no trailing bytes). */
export function derSignatureToRs(der: Uint8Array): { r: bigint; s: bigint } {
  let i = 0;
  const byte = (): number => {
    const b = der[i++];
    if (b === undefined) throw new WebAuthnFormatError("truncated DER signature");
    return b;
  };
  if (byte() !== 0x30) throw new WebAuthnFormatError("DER signature is not a SEQUENCE");
  const seqLen = byte();
  if (seqLen > 0x7f || seqLen !== der.length - 2) throw new WebAuthnFormatError("bad DER sequence length");
  const integer = (): bigint => {
    if (byte() !== 0x02) throw new WebAuthnFormatError("DER signature part is not an INTEGER");
    const len = byte();
    if (len === 0 || len > 33) throw new WebAuthnFormatError("bad DER integer length");
    const start = i;
    i += len;
    if (i > der.length) throw new WebAuthnFormatError("truncated DER signature");
    const bytes = der.slice(start, i);
    const first = bytes[0] ?? 0;
    if (first & 0x80) throw new WebAuthnFormatError("negative DER integer");
    if (len > 1 && first === 0 && ((bytes[1] ?? 0) & 0x80) === 0) {
      throw new WebAuthnFormatError("non-minimal DER integer");
    }
    const v = BigInt(bytesToHex(bytes));
    if (v === 0n || v >= P256_N) throw new WebAuthnFormatError("signature value out of range");
    return v;
  };
  const r = integer();
  const s = integer();
  if (i !== der.length) throw new WebAuthnFormatError("trailing bytes after DER signature");
  return { r, s };
}

/** A `navigator.credentials.get()` result as a `WebAuthnAssertion` (encode it with `ownerApprovalSignature`). */
export function assertionFromWebAuthn(response: {
  readonly authenticatorData: Uint8Array;
  readonly clientDataJSON: Uint8Array;
  readonly signature: Uint8Array;
}): WebAuthnAssertion {
  const { r, s } = derSignatureToRs(response.signature);
  return {
    authenticatorData: bytesToHex(response.authenticatorData),
    clientDataJSON: new TextDecoder("utf-8", { fatal: true }).decode(response.clientDataJSON),
    r,
    s,
  };
}
