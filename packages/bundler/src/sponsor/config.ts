import { getAddress, isAddress, isHex, type Address, type Hex } from "viem";

/** Sponsor service configuration, read from the environment and validated at startup (fail fast, no defaults for keys). */
export interface SponsorConfig {
  readonly rpcUrl: string;
  readonly chainId: number;
  readonly entryPoint: Address;
  readonly paymaster: Address;
  readonly factory: Address;
  readonly sessionValidator: Address;
  readonly token: Address;
  /** Never logged. */
  readonly sponsorKey: Hex;
  /** TOKEN-mode price: token base units per 1e18 wei (testnet: a configured price, see ADR-031). */
  readonly tokenPerNative: bigint;
  readonly ttlSeconds: number;
  readonly opsPerMinute: number;
  readonly opsPerDay: number;
  readonly strikeCooldownSeconds: number;
  readonly pmVerificationGasSponsored: bigint;
  readonly pmVerificationGasToken: bigint;
  readonly pmPostOpGasToken: bigint;
  /** Holds the limits' state. May contain a password: never logged. */
  readonly redisUrl: string;
  readonly host: string;
  readonly port: number;
}

/** Chains the sponsor may run on: local Anvil and Base Sepolia. Never mainnet. */
export const ALLOWED_CHAINS = new Set([31337, 84532]);

function req(env: NodeJS.ProcessEnv, name: string): string {
  const v = env[name];
  if (v === undefined || v.trim() === "") throw new Error(`sponsor config: ${name} is required`);
  return v.trim();
}

function addr(env: NodeJS.ProcessEnv, name: string): Address {
  const v = req(env, name);
  if (!isAddress(v)) throw new Error(`sponsor config: ${name} is not an address`);
  return getAddress(v);
}

function int(env: NodeJS.ProcessEnv, name: string, fallback: number, min: number, max: number): number {
  const raw = env[name];
  const v = raw === undefined || raw === "" ? fallback : Number(raw);
  if (!Number.isInteger(v) || v < min || v > max)
    throw new Error(`sponsor config: ${name} must be an integer in [${min}, ${max}]`);
  return v;
}

function big(env: NodeJS.ProcessEnv, name: string, fallback: bigint): bigint {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  if (!/^[0-9]+$/.test(raw)) throw new Error(`sponsor config: ${name} must be a base-10 integer`);
  return BigInt(raw);
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): SponsorConfig {
  const chainId = int(env, "SPONSOR_CHAIN_ID", 31337, 1, 2 ** 31);
  if (!ALLOWED_CHAINS.has(chainId))
    throw new Error(`sponsor config: chain ${chainId} is not allowed (Anvil / Base Sepolia only)`);
  const sponsorKey = req(env, "SPONSOR_PRIVATE_KEY");
  if (!isHex(sponsorKey) || sponsorKey.length !== 66)
    throw new Error("sponsor config: SPONSOR_PRIVATE_KEY must be 32 bytes hex");
  const tokenPerNative = big(env, "SPONSOR_TOKEN_PER_NATIVE", 0n);
  if (tokenPerNative === 0n)
    throw new Error("sponsor config: SPONSOR_TOKEN_PER_NATIVE is required (token units per 1e18 wei)");
  return {
    rpcUrl: req(env, "SPONSOR_RPC_URL"),
    chainId,
    entryPoint: addr(env, "SPONSOR_ENTRYPOINT"),
    paymaster: addr(env, "SPONSOR_PAYMASTER"),
    factory: addr(env, "SPONSOR_FACTORY"),
    sessionValidator: addr(env, "SPONSOR_SESSION_VALIDATOR"),
    token: addr(env, "SPONSOR_TOKEN"),
    sponsorKey,
    tokenPerNative,
    ttlSeconds: int(env, "SPONSOR_TTL_SECONDS", 300, 30, 3600),
    opsPerMinute: int(env, "SPONSOR_OPS_PER_MINUTE", 10, 1, 10_000),
    opsPerDay: int(env, "SPONSOR_OPS_PER_DAY", 500, 1, 1_000_000),
    strikeCooldownSeconds: int(env, "SPONSOR_STRIKE_COOLDOWN_SECONDS", 3600, 0, 7 * 86_400),
    pmVerificationGasSponsored: big(env, "SPONSOR_PM_VERIFICATION_GAS_SPONSORED", 60_000n),
    pmVerificationGasToken: big(env, "SPONSOR_PM_VERIFICATION_GAS_TOKEN", 120_000n),
    pmPostOpGasToken: big(env, "SPONSOR_PM_POSTOP_GAS_TOKEN", 80_000n),
    redisUrl: req(env, "SPONSOR_REDIS_URL"),
    host: env.SPONSOR_HOST ?? "127.0.0.1",
    port: int(env, "SPONSOR_PORT", 14338, 1, 65_535),
  };
}
