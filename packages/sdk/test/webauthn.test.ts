import { bytesToHex, hexToBytes, type Hex } from "viem";
import { describe, expect, it } from "vitest";
import {
  assertionFromWebAuthn,
  derSignatureToRs,
  P256_N,
  p256PublicKeyFromSpki,
  WebAuthnFormatError,
} from "../src/index.js";

// WebCrypto (Node's globalThis.crypto) stands in for the browser: same SPKI export, same curve.
const subtle = globalThis.crypto.subtle;
const ecdsa = (namedCurve: string) =>
  subtle.generateKey({ name: "ECDSA", namedCurve }, true, ["sign", "verify"]);
const spkiOf = async (k: CryptoKey) => new Uint8Array(await subtle.exportKey("spki", k));
const b64uToHex = (s: string): Hex => {
  const b = atob(s.replace(/-/g, "+").replace(/_/g, "/"));
  return bytesToHex(Uint8Array.from(b, (c) => c.charCodeAt(0)));
};

/** DER-encode r || s (P1363, as WebCrypto signs) the way authenticators do. */
function toDer(p1363: Uint8Array): Uint8Array {
  const int = (b: Uint8Array): number[] => {
    let i = 0;
    while (i < b.length - 1 && b[i] === 0) i++;
    const v = Array.from(b.slice(i));
    return (v[0] ?? 0) & 0x80 ? [0x02, v.length + 1, 0, ...v] : [0x02, v.length, ...v];
  };
  const body = [...int(p1363.slice(0, 32)), ...int(p1363.slice(32))];
  return Uint8Array.from([0x30, body.length, ...body]);
}

describe("p256PublicKeyFromSpki", () => {
  it("returns the x and y of a P-256 SubjectPublicKeyInfo (as browsers' getPublicKey() gives it)", async () => {
    for (let n = 0; n < 16; n++) {
      const { publicKey } = await ecdsa("P-256");
      const jwk = await subtle.exportKey("jwk", publicKey);
      expect(p256PublicKeyFromSpki(await spkiOf(publicKey))).toEqual({
        x: b64uToHex(jwk.x ?? ""),
        y: b64uToHex(jwk.y ?? ""),
      });
    }
  });

  it("refuses other curves, compressed points and truncated keys", async () => {
    const p384 = (await ecdsa("P-384")).publicKey;
    expect(() => p256PublicKeyFromSpki(new Uint8Array(0))).toThrow(WebAuthnFormatError);
    await expect(spkiOf(p384).then(p256PublicKeyFromSpki)).rejects.toThrow(WebAuthnFormatError);
    const spki = await spkiOf((await ecdsa("P-256")).publicKey);
    expect(() => p256PublicKeyFromSpki(spki.slice(0, -1))).toThrow(WebAuthnFormatError);
    const compressed = spki.slice();
    compressed[26] = 0x02;
    expect(() => p256PublicKeyFromSpki(compressed)).toThrow(WebAuthnFormatError);
    const oid = spki.slice();
    oid[22] = 0x08; // secp256k1-like OID tail: not prime256v1
    expect(() => p256PublicKeyFromSpki(oid)).toThrow(WebAuthnFormatError);
  });
});

describe("derSignatureToRs", () => {
  it("returns the r, s of a real signature: they verify the signed message", async () => {
    const { privateKey, publicKey } = await ecdsa("P-256");
    for (let n = 0; n < 64; n++) {
      const msg = globalThis.crypto.getRandomValues(new Uint8Array(64));
      const p1363 = new Uint8Array(await subtle.sign({ name: "ECDSA", hash: "SHA-256" }, privateKey, msg));
      const { r, s } = derSignatureToRs(toDer(p1363));
      const back = hexToBytes(`0x${r.toString(16).padStart(64, "0")}${s.toString(16).padStart(64, "0")}`);
      expect(back).toEqual(p1363);
      expect(
        await subtle.verify({ name: "ECDSA", hash: "SHA-256" }, publicKey, Uint8Array.from(back), msg),
      ).toBe(true);
    }
  });

  const seq = (...parts: number[][]): Uint8Array => {
    const body = parts.flat();
    return Uint8Array.from([0x30, body.length, ...body]);
  };
  const int = (...bytes: number[]): number[] => [0x02, bytes.length, ...bytes];

  it("refuses malformed encodings", () => {
    const cases: [string, Uint8Array][] = [
      ["not a sequence", Uint8Array.from([0x31, 0x06, ...int(1), ...int(1)])],
      ["length mismatch", Uint8Array.from([0x30, 0x07, ...int(1), ...int(1)])],
      ["trailing bytes", Uint8Array.from([...seq(int(1), int(1)), 0x00])],
      ["missing s", seq(int(1))],
      ["negative r", seq(int(0x80), int(1))],
      ["non-minimal r", seq(int(0x00, 0x01), int(1))],
      ["zero s", seq(int(1), int(0))],
      ["empty integer", seq([0x02, 0x00], int(1))],
      ["r = n", seq(int(0x00, ...hexToBytes(`0x${P256_N.toString(16)}`)), int(1))],
    ];
    for (const [name, der] of cases) expect(() => derSignatureToRs(der), name).toThrow(WebAuthnFormatError);
    expect(derSignatureToRs(seq(int(0x00, 0x80), int(0x7f)))).toEqual({ r: 0x80n, s: 0x7fn });
  });
});

describe("assertionFromWebAuthn", () => {
  it("maps a browser assertion onto the validator's fields", () => {
    const clientDataJSON = '{"type":"webauthn.get","challenge":"AA","origin":"http://localhost:13000"}';
    const a = assertionFromWebAuthn({
      authenticatorData: Uint8Array.from([1, 2, 3]),
      clientDataJSON: new TextEncoder().encode(clientDataJSON),
      signature: Uint8Array.from([0x30, 0x06, 0x02, 0x01, 0x05, 0x02, 0x01, 0x07]),
    });
    expect(a).toEqual({ authenticatorData: "0x010203", clientDataJSON, r: 5n, s: 7n });
  });

  it("refuses clientDataJSON that is not UTF-8", () => {
    expect(() =>
      assertionFromWebAuthn({
        authenticatorData: Uint8Array.from([1]),
        clientDataJSON: Uint8Array.from([0xff, 0xfe]),
        signature: Uint8Array.from([0x30, 0x06, 0x02, 0x01, 0x05, 0x02, 0x01, 0x07]),
      }),
    ).toThrow();
  });
});
