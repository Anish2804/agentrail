import {
  assertionFromWebAuthn,
  ownerApprovalSignature,
  p256PublicKeyFromSpki,
  WebAuthnFormatError,
} from "@agentrail/sdk";
import { bytesToHex, hexToBytes, type Address, type Hex } from "viem";

/** Browser passkey calls (WebAuthn). The private key never leaves the authenticator; the page only gets public
 *  values: the public key at registration, a signature over the challenge at approval. */

const ES256 = -7;

export interface CreatedPasskey {
  readonly x: Hex;
  readonly y: Hex;
  readonly credentialId: Hex;
}

export class PasskeyError extends Error {
  override name = "PasskeyError";
  constructor(
    readonly code: "unsupported" | "cancelled" | "not_p256" | "failed",
    message?: string,
  ) {
    super(message ?? code);
  }
}

function webauthnAvailable(): boolean {
  return typeof window !== "undefined" && window.isSecureContext && "PublicKeyCredential" in window;
}

function asBytes(b: ArrayBuffer): Uint8Array {
  return new Uint8Array(b);
}

function mapError(e: unknown): PasskeyError {
  if (e instanceof PasskeyError) return e;
  if (e instanceof WebAuthnFormatError) return new PasskeyError("not_p256", e.message);
  if (e instanceof DOMException && (e.name === "NotAllowedError" || e.name === "AbortError")) {
    return new PasskeyError("cancelled", e.message);
  }
  return new PasskeyError("failed", e instanceof Error ? e.message : String(e));
}

/** A new P-256 passkey for this site (discoverable, user verification required). */
export async function createOwnerPasskey(): Promise<CreatedPasskey> {
  if (!webauthnAvailable()) throw new PasskeyError("unsupported");
  try {
    const cred = await navigator.credentials.create({
      publicKey: {
        rp: { name: "AgentRail Console", id: window.location.hostname },
        user: {
          id: crypto.getRandomValues(new Uint8Array(16)),
          name: "agentrail-owner",
          displayName: "AgentRail account owner",
        },
        challenge: crypto.getRandomValues(new Uint8Array(32)),
        pubKeyCredParams: [{ type: "public-key", alg: ES256 }],
        authenticatorSelection: { residentKey: "required", userVerification: "required" },
        attestation: "none",
        timeout: 120_000,
      },
    });
    if (!(cred instanceof PublicKeyCredential)) throw new PasskeyError("failed", "no credential returned");
    const res = cred.response as AuthenticatorAttestationResponse;
    if (res.getPublicKeyAlgorithm() !== ES256) throw new PasskeyError("not_p256");
    const spki = res.getPublicKey();
    if (spki === null) throw new PasskeyError("not_p256");
    const { x, y } = p256PublicKeyFromSpki(asBytes(spki));
    return { x, y, credentialId: bytesToHex(asBytes(cred.rawId)) };
  } catch (e) {
    throw mapError(e);
  }
}

const STORE = "agentrail.console.passkey"; // public values only (x, y, credential id)

export function storedPasskey(): CreatedPasskey | null {
  try {
    const saved = localStorage.getItem(STORE);
    return saved === null ? null : (JSON.parse(saved) as CreatedPasskey);
  } catch {
    return null;
  }
}

export function storePasskey(k: CreatedPasskey): void {
  localStorage.setItem(STORE, JSON.stringify(k));
}

/** The owner's passkey signs `challenge`; returns `ownerValidator || assertion`. With `credentialId` the browser asks
 *  for that passkey, without it offers this site's passkeys. The account decides whether the signer is its owner. */
export async function signWithPasskey(
  challenge: Hex,
  ownerValidator: Address,
  credentialId?: Hex,
): Promise<Hex> {
  if (!webauthnAvailable()) throw new PasskeyError("unsupported");
  try {
    const cred = await navigator.credentials.get({
      publicKey: {
        challenge: Uint8Array.from(hexToBytes(challenge)),
        rpId: window.location.hostname,
        ...(credentialId === undefined
          ? {}
          : { allowCredentials: [{ type: "public-key", id: Uint8Array.from(hexToBytes(credentialId)) }] }),
        userVerification: "required",
        timeout: 120_000,
      },
    });
    if (!(cred instanceof PublicKeyCredential)) throw new PasskeyError("failed", "no assertion returned");
    const res = cred.response as AuthenticatorAssertionResponse;
    const assertion = assertionFromWebAuthn({
      authenticatorData: asBytes(res.authenticatorData),
      clientDataJSON: asBytes(res.clientDataJSON),
      signature: asBytes(res.signature),
    });
    return ownerApprovalSignature(ownerValidator, assertion);
  } catch (e) {
    throw mapError(e);
  }
}
