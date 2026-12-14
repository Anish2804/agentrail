import {
  concat,
  encodeAbiParameters,
  encodeFunctionData,
  getAbiItem,
  type Address,
  type Hex,
  type LocalAccount,
} from "viem";
import { agentAccountAbi, sessionKeyValidatorAbi } from "./generated/abis.js";
import { userOpHash, type UserOp, ENTRYPOINT_V07 } from "./userop.js";

/** SessionKeyValidator.SessionConfig. Amounts in token base units (USDC: 6 decimals). */
export interface SessionConfig {
  readonly validAfter: number;
  readonly validUntil: number;
  readonly token: Address;
  readonly maxPerTx: bigint;
  readonly dailyLimit: bigint;
  readonly maxTxPerDay: number;
  readonly allow1271: boolean;
}

export interface CallPermission {
  readonly target: Address;
  readonly selector: Hex;
}

export interface SessionGrant {
  readonly signer: Address;
  readonly config: SessionConfig;
  readonly recipients: readonly Address[];
  readonly calls: readonly CallPermission[];
}

const enableSessionInputs = getAbiItem({ abi: sessionKeyValidatorAbi, name: "enableSession" }).inputs;

function grantArgs(g: SessionGrant) {
  return [g.signer, g.config, g.recipients, g.calls] as const;
}

/** `onInstall` data of SessionKeyValidator granting one session: abi.encode(signer, config, recipients, calls). */
export function encodeSessionInstallData(g: SessionGrant): Hex {
  return encodeAbiParameters(enableSessionInputs, grantArgs(g));
}

/** Owner op callData: `installModule(validator type 1, sessionValidator, onInstall data)`. */
export function encodeInstallSessionValidator(sessionValidator: Address, g?: SessionGrant): Hex {
  return encodeFunctionData({
    abi: agentAccountAbi,
    functionName: "installModule",
    args: [1n, sessionValidator, g === undefined ? "0x" : encodeSessionInstallData(g)],
  });
}

/** Owner op callData: `configureModule(sessionValidator, enableSession(...))`. */
export function encodeEnableSession(sessionValidator: Address, g: SessionGrant): Hex {
  return encodeFunctionData({
    abi: agentAccountAbi,
    functionName: "configureModule",
    args: [
      sessionValidator,
      encodeFunctionData({ abi: sessionKeyValidatorAbi, functionName: "enableSession", args: grantArgs(g) }),
    ],
  });
}

/** Owner op callData: `configureModule(sessionValidator, revokeSession(signer))`. */
export function encodeRevokeSession(sessionValidator: Address, signer: Address): Hex {
  return encodeFunctionData({
    abi: agentAccountAbi,
    functionName: "configureModule",
    args: [
      sessionValidator,
      encodeFunctionData({ abi: sessionKeyValidatorAbi, functionName: "revokeSession", args: [signer] }),
    ],
  });
}

/**
 * Session-key UserOp signature: `validator (20) || signer (20) || ECDSA(EIP-191 over userOpHash) (65)` (ADR-026).
 * The agent only ever holds `sessionKey` (a scoped key), never the owner's passkey.
 */
export async function signSessionUserOp(params: {
  readonly op: UserOp;
  readonly chainId: number;
  readonly sessionValidator: Address;
  readonly sessionKey: LocalAccount;
  readonly entryPoint?: Address;
}): Promise<Hex> {
  const hash = userOpHash(params.op, params.chainId, params.entryPoint ?? ENTRYPOINT_V07);
  const sig = await params.sessionKey.signMessage({ message: { raw: hash } });
  return concat([params.sessionValidator, params.sessionKey.address, sig]);
}

/** Placeholder session signature with the right length, for gas estimation (85 bytes after the validator). */
export function dummySessionSignature(sessionValidator: Address, signer: Address): Hex {
  return concat([sessionValidator, signer, `0x${"ff".repeat(32)}${"7f".repeat(32)}1c`]);
}
