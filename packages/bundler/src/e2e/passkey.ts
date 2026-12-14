import { createECDH, createHash, createPrivateKey, randomBytes, sign, type KeyObject } from "node:crypto";
import { bytesToHex, concat, hexToBigInt, sha256, slice, toHex, type Address, type Hex } from "viem";
import { base64UrlChallenge, encodePasskeySignature } from "@agentrail/sdk";

const RP_ID = "console.agentrail.dev";
const ORIGIN = `https://${RP_ID}`;

/**
 * Software P-256 "passkey" for headless tests only: produces exactly the assertion a browser authenticator would
 * (authenticatorData = sha256(rpId) || flags UP|UV || signCount, clientDataJSON with the base64url challenge).
 * Real users sign with a WebAuthn authenticator in the console; the key here is generated per run and discarded.
 */
export class SoftPasskey {
  readonly x: Hex;
  readonly y: Hex;
  readonly #key: KeyObject;

  constructor() {
    const ecdh = createECDH("prime256v1");
    ecdh.generateKeys();
    const pub = ecdh.getPublicKey();
    this.x = bytesToHex(pub.subarray(1, 33));
    this.y = bytesToHex(pub.subarray(33, 65));
    this.#key = createPrivateKey({
      key: {
        kty: "EC",
        crv: "P-256",
        d: ecdh.getPrivateKey().toString("base64url"),
        x: pub.subarray(1, 33).toString("base64url"),
        y: pub.subarray(33, 65).toString("base64url"),
      },
      format: "jwk",
    });
  }

  /** PasskeyValidator signature (validator-prefixed) over a 32-byte challenge (the userOpHash). */
  sign(validator: Address, challenge: Hex): Hex {
    const clientDataJSON = `{"type":"webauthn.get","challenge":"${base64UrlChallenge(challenge)}","origin":"${ORIGIN}","crossOrigin":false}`;
    const authenticatorData = concat([sha256(toHex(RP_ID)), "0x05", "0x00000001"]);
    const clientHash = createHash("sha256").update(clientDataJSON).digest();
    const message = Buffer.concat([Buffer.from(authenticatorData.slice(2), "hex"), clientHash]);
    const rs = bytesToHex(sign("sha256", message, { key: this.#key, dsaEncoding: "ieee-p1363" }));
    return encodePasskeySignature(validator, {
      authenticatorData,
      clientDataJSON,
      r: hexToBigInt(slice(rs, 0, 32)),
      s: hexToBigInt(slice(rs, 32, 64)),
    });
  }

  /** A well-formed signature by an unrelated key: full P-256 verification runs (realistic gas), then fails. */
  static dummy(validator: Address): Hex {
    return new SoftPasskey().sign(validator, bytesToHex(randomBytes(32)));
  }
}
