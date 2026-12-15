import { getAddress, isAddress, isHex, numberToHex, type Address, type Hex } from "viem";
import { formatUserOperationRequest } from "viem/account-abstraction";
import {
  JSONRPC_ERRORS,
  RpcError,
  type DispatchOptions,
  type Logger,
  type MethodHandler,
} from "../common/jsonrpc.js";
import { InvalidUserOpError, parseRpcUserOp } from "../common/userop.js";
import type { StateOverride } from "./entrypoint.js";
import type { Executor } from "./executor.js";
import type { GasEstimate } from "./gas.js";
import type { Mempool } from "./mempool.js";
import type { BundlerMetrics } from "./metrics.js";
import type { Reputation, ReputationEntry } from "./reputation.js";
import type { BundlerService } from "./service.js";

/** Sliding one-minute request budget per remote address (eth_sendUserOperation and estimation). */
export class RemoteRateLimiter {
  private readonly hits = new Map<string, number[]>();
  constructor(private readonly perMinute: number) {}
  take(remote: string, now = Date.now()): void {
    const list = (this.hits.get(remote) ?? []).filter((t) => t > now - 60_000);
    if (list.length >= this.perMinute) throw new RpcError(-32504, "rate limit exceeded");
    list.push(now);
    this.hits.set(remote, list);
  }
}

function op(raw: unknown) {
  try {
    return parseRpcUserOp(raw, true);
  } catch (e) {
    if (e instanceof InvalidUserOpError) throw new RpcError(JSONRPC_ERRORS.invalidParams, e.message);
    throw e;
  }
}

function addr(raw: unknown, what: string): Address {
  if (typeof raw !== "string" || !isAddress(raw))
    throw new RpcError(JSONRPC_ERRORS.invalidParams, `${what} must be an address`);
  return getAddress(raw);
}

function hash32(raw: unknown): Hex {
  if (typeof raw !== "string" || !isHex(raw) || raw.length !== 66)
    throw new RpcError(JSONRPC_ERRORS.invalidParams, "userOpHash must be 32 bytes");
  return raw;
}

function stateOverride(raw: unknown): StateOverride | undefined {
  if (raw === undefined || raw === null) return undefined;
  if (typeof raw !== "object" || Array.isArray(raw))
    throw new RpcError(JSONRPC_ERRORS.invalidParams, "stateOverride must be an object");
  for (const [k, v] of Object.entries(raw)) {
    if (!isAddress(k) || typeof v !== "object" || v === null || Array.isArray(v))
      throw new RpcError(JSONRPC_ERRORS.invalidParams, "stateOverride must map addresses to objects");
  }
  return raw as StateOverride;
}

function gasToRpc(g: GasEstimate): Record<string, Hex> {
  return {
    preVerificationGas: numberToHex(g.preVerificationGas),
    verificationGasLimit: numberToHex(g.verificationGasLimit),
    callGasLimit: numberToHex(g.callGasLimit),
    ...(g.paymasterVerificationGasLimit === undefined
      ? {}
      : { paymasterVerificationGasLimit: numberToHex(g.paymasterVerificationGasLimit) }),
    ...(g.paymasterPostOpGasLimit === undefined
      ? {}
      : { paymasterPostOpGasLimit: numberToHex(g.paymasterPostOpGasLimit) }),
  };
}

export interface RpcDeps {
  readonly chainId: number;
  readonly entryPoint: Address;
  readonly service: BundlerService;
  readonly mempool: Mempool;
  readonly reputation: Reputation;
  readonly executor: Executor;
  readonly metrics: BundlerMetrics;
  readonly limiter: RemoteRateLimiter;
  readonly debugMethods: boolean;
  readonly setAutoBundling: (on: boolean) => void;
  readonly log: Logger;
}

export function bundlerRpc(d: RpcDeps): DispatchOptions {
  const counted = (name: string, h: MethodHandler): MethodHandler => {
    return (params, ctx) => {
      d.metrics.rpcRequests.inc({ method: name });
      return h(params, ctx);
    };
  };
  const methods: Record<string, MethodHandler> = {
    eth_chainId: () => Promise.resolve(numberToHex(d.chainId)),
    eth_supportedEntryPoints: () => Promise.resolve([d.entryPoint]),
    eth_sendUserOperation: async (p, ctx) => {
      d.limiter.take(ctx.remote);
      return d.service.sendUserOperation(op(p[0]), addr(p[1], "params[1] (EntryPoint)"));
    },
    eth_estimateUserOperationGas: async (p, ctx) => {
      d.limiter.take(ctx.remote);
      return gasToRpc(
        await d.service.estimateUserOperationGas(
          op(p[0]),
          addr(p[1], "params[1] (EntryPoint)"),
          stateOverride(p[2]),
        ),
      );
    },
    eth_getUserOperationReceipt: (p) => d.service.getUserOperationReceipt(hash32(p[0])),
    eth_getUserOperationByHash: (p) => d.service.getUserOperationByHash(hash32(p[0])),
  };
  if (d.debugMethods) {
    Object.assign(methods, {
      debug_bundler_clearState: () => {
        d.mempool.clear();
        d.reputation.clear();
        return Promise.resolve("ok");
      },
      debug_bundler_dumpMempool: () =>
        Promise.resolve(d.mempool.entries().map((e) => formatUserOperationRequest(e.v.op))),
      debug_bundler_sendBundleNow: async () => (await d.executor.sendBundle())?.transactionHash ?? null,
      debug_bundler_setBundlingMode: (p: readonly unknown[]) => {
        if (p[0] !== "auto" && p[0] !== "manual")
          throw new RpcError(JSONRPC_ERRORS.invalidParams, 'mode must be "auto" or "manual"');
        d.setAutoBundling(p[0] === "auto");
        return Promise.resolve("ok");
      },
      debug_bundler_dumpReputation: () => Promise.resolve(d.reputation.dump()),
      debug_bundler_setReputation: (p: readonly unknown[]) => {
        if (!Array.isArray(p[0]))
          throw new RpcError(JSONRPC_ERRORS.invalidParams, "params[0] must be an array");
        for (const raw of p[0] as unknown[]) {
          const e = (typeof raw === "object" && raw !== null ? raw : {}) as Record<string, unknown>;
          const count = (v: unknown): number => {
            const n = typeof v === "string" ? Number(BigInt(v)) : v;
            if (typeof n !== "number" || !Number.isSafeInteger(n) || n < 0)
              throw new RpcError(
                JSONRPC_ERRORS.invalidParams,
                "opsSeen / opsIncluded must be non-negative integers",
              );
            return n;
          };
          if (typeof e.address !== "string" || !isAddress(e.address))
            throw new RpcError(JSONRPC_ERRORS.invalidParams, "reputation entry needs an address");
          const entry: ReputationEntry = {
            address: e.address,
            opsSeen: count(e.opsSeen ?? 0),
            opsIncluded: count(e.opsIncluded ?? 0),
          };
          d.reputation.set(entry);
        }
        return Promise.resolve("ok");
      },
    } satisfies Record<string, MethodHandler>);
  }
  return {
    log: d.log,
    methods: Object.fromEntries(Object.entries(methods).map(([k, h]) => [k, counted(k, h)])),
  };
}
