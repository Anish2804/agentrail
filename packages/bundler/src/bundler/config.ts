import { getAddress, isAddress, isHex, type Address, type Hex } from "viem";
import { ENTRYPOINT_V07 } from "@agentrail/sdk";

/** Own ERC-4337 v0.7 bundler configuration (BUNDLER_* env), validated at startup. Keys are never logged. */
export interface BundlerConfig {
  readonly rpcUrl: string;
  readonly chainId: number;
  readonly entryPoint: Address;
  /** Signs handleOps transactions. Never logged. */
  readonly executorKey: Hex;
  /** Receives the ops' gas payments; defaults to the executor. */
  readonly beneficiary: Address | undefined;
  /** Holds accepted ops and reputation. May contain a password: never logged. */
  readonly redisUrl: string;
  readonly host: string;
  readonly port: number;
  /** Enforce ERC-7562 with debug_traceCall (default). Off only with BUNDLER_UNSAFE=true. */
  readonly safeMode: boolean;
  /** debug_bundler_* methods (tests, local only). */
  readonly debugMethods: boolean;
  /** 0 = manual bundling only (debug_bundler_sendBundleNow). */
  readonly autoBundleIntervalMs: number;
  readonly maxBundleGas: bigint;
  readonly maxBundleOps: number;
  readonly minStake: bigint;
  readonly minUnstakeDelaySec: bigint;
  readonly maxVerificationGas: bigint;
  readonly maxMempoolOps: number;
  readonly maxOpsPerUnstakedSender: number;
  readonly maxOpsPerUnstakedEntity: number;
  readonly requestsPerMinute: number;
  readonly receiptLookbackBlocks: bigint;
  /** Blocks to wait for a bundle before resending it with higher fees, and how many times. */
  readonly replaceAfterBlocks: number;
  readonly maxReplacements: number;
}

/**
 * Chains the own bundler runs on. Phase 3b: local Anvil only. Base Sepolia needs the OP-stack L1 data fee in
 * preVerificationGas and a tracing RPC; until then the testnet gate uses Alto (ADR-034).
 */
export const BUNDLER_CHAINS = new Set([31337]);

function req(env: NodeJS.ProcessEnv, name: string): string {
  const v = env[name];
  if (v === undefined || v.trim() === "") throw new Error(`bundler config: ${name} is required`);
  return v.trim();
}

function int(env: NodeJS.ProcessEnv, name: string, fallback: number, min: number, max: number): number {
  const raw = env[name];
  const v = raw === undefined || raw === "" ? fallback : Number(raw);
  if (!Number.isInteger(v) || v < min || v > max)
    throw new Error(`bundler config: ${name} must be an integer in [${min}, ${max}]`);
  return v;
}

function big(env: NodeJS.ProcessEnv, name: string, fallback: bigint): bigint {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  if (!/^\d+$/.test(raw)) throw new Error(`bundler config: ${name} must be a non-negative integer`);
  return BigInt(raw);
}

function bool(env: NodeJS.ProcessEnv, name: string): boolean {
  const raw = env[name];
  if (raw === undefined || raw === "") return false;
  if (raw !== "true" && raw !== "false") throw new Error(`bundler config: ${name} must be true or false`);
  return raw === "true";
}

export function loadBundlerConfig(env: NodeJS.ProcessEnv): BundlerConfig {
  const chainId = int(env, "BUNDLER_CHAIN_ID", 31337, 1, Number.MAX_SAFE_INTEGER);
  if (!BUNDLER_CHAINS.has(chainId))
    throw new Error(`bundler config: chain ${chainId} not allowed (local Anvil only)`);
  const ep = env.BUNDLER_ENTRYPOINT ?? ENTRYPOINT_V07;
  if (!isAddress(ep) || getAddress(ep) !== ENTRYPOINT_V07)
    throw new Error("bundler config: BUNDLER_ENTRYPOINT must be the canonical EntryPoint v0.7");
  const key = req(env, "BUNDLER_EXECUTOR_KEY");
  if (!isHex(key) || key.length !== 66)
    throw new Error("bundler config: BUNDLER_EXECUTOR_KEY must be a 32-byte hex key");
  const ben = env.BUNDLER_BENEFICIARY;
  if (ben !== undefined && ben !== "" && !isAddress(ben))
    throw new Error("bundler config: BUNDLER_BENEFICIARY is not an address");
  return {
    rpcUrl: req(env, "BUNDLER_RPC_URL"),
    chainId,
    entryPoint: ENTRYPOINT_V07,
    executorKey: key,
    beneficiary: ben === undefined || ben === "" ? undefined : getAddress(ben),
    redisUrl: req(env, "BUNDLER_REDIS_URL"),
    host: env.BUNDLER_HOST ?? "127.0.0.1",
    port: int(env, "BUNDLER_PORT", 14337, 1, 65535),
    safeMode: !bool(env, "BUNDLER_UNSAFE"),
    debugMethods: bool(env, "BUNDLER_DEBUG_METHODS"),
    autoBundleIntervalMs: int(env, "BUNDLER_AUTO_BUNDLE_INTERVAL_MS", 1000, 0, 600_000),
    maxBundleGas: big(env, "BUNDLER_MAX_BUNDLE_GAS", 10_000_000n),
    maxBundleOps: int(env, "BUNDLER_MAX_BUNDLE_OPS", 16, 1, 256),
    minStake: big(env, "BUNDLER_MIN_STAKE_WEI", 10n ** 18n),
    minUnstakeDelaySec: big(env, "BUNDLER_MIN_UNSTAKE_DELAY_SEC", 86_400n),
    maxVerificationGas: big(env, "BUNDLER_MAX_VERIFICATION_GAS", 3_000_000n),
    maxMempoolOps: int(env, "BUNDLER_MAX_MEMPOOL_OPS", 4096, 1, 1_000_000),
    maxOpsPerUnstakedSender: int(env, "BUNDLER_MAX_OPS_PER_UNSTAKED_SENDER", 4, 1, 1000),
    maxOpsPerUnstakedEntity: int(env, "BUNDLER_MAX_OPS_PER_UNSTAKED_ENTITY", 10, 1, 10_000),
    requestsPerMinute: int(env, "BUNDLER_REQUESTS_PER_MINUTE", 600, 1, 1_000_000),
    receiptLookbackBlocks: big(env, "BUNDLER_RECEIPT_LOOKBACK_BLOCKS", 50_000n),
    replaceAfterBlocks: int(env, "BUNDLER_REPLACE_AFTER_BLOCKS", 3, 1, 1000),
    maxReplacements: int(env, "BUNDLER_MAX_REPLACEMENTS", 3, 0, 20),
  };
}
