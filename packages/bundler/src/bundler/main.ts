import { createPublicClient, createWalletClient, defineChain, http } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import { createJsonRpcServer, type Logger } from "../common/jsonrpc.js";
import { redisClient } from "../common/redis.js";
import { loadBundlerConfig } from "./config.js";
import { EntryPointSim, loadSimulations } from "./entrypoint.js";
import { Executor } from "./executor.js";
import { UserOpLookup } from "./lookup.js";
import { Mempool } from "./mempool.js";
import { createBundlerMetrics } from "./metrics.js";
import { Reputation } from "./reputation.js";
import { bundlerRpc, RemoteRateLimiter } from "./rpc.js";
import { BundlerService } from "./service.js";
import { Persistence, RedisPoolStore } from "./store.js";
import { UserOpValidator } from "./validation.js";

const log: Logger = (event, fields) => {
  process.stdout.write(`${JSON.stringify({ t: new Date().toISOString(), event, ...fields })}\n`);
};

const cfg = loadBundlerConfig(process.env);
const chain = defineChain({
  id: cfg.chainId,
  name: `chain-${String(cfg.chainId)}`,
  nativeCurrency: { name: "Ether", symbol: "ETH", decimals: 18 },
  rpcUrls: { default: { http: [cfg.rpcUrl] } },
});
// cacheTime 0: a cached block number would hide a just-mined bundle from receipt lookups and replacement timing
const client = createPublicClient({ chain, transport: http(cfg.rpcUrl), cacheTime: 0 });
const account = privateKeyToAccount(cfg.executorKey);
const wallet = createWalletClient({ chain, account, transport: http(cfg.rpcUrl) });

const rpcChain = await client.getChainId();
if (rpcChain !== cfg.chainId)
  throw new Error(`RPC is chain ${String(rpcChain)}, config says ${String(cfg.chainId)}`);
if ((await client.getCode({ address: cfg.entryPoint })) === undefined)
  throw new Error("EntryPoint v0.7 has no code on this chain (run scripts/anvil-canonical.sh)");

const sim = new EntryPointSim(client, cfg.entryPoint, loadSimulations(process.env.BUNDLER_SIMULATIONS_PATH));
if (cfg.safeMode) {
  // fail fast if the node cannot run our tracer (safe mode needs debug_traceCall with JS tracers)
  await client.request({
    method: "debug_traceCall" as never,
    params: [
      { to: cfg.entryPoint, data: "0x" },
      "latest",
      { tracer: "{step:function(){},fault:function(){},result:function(){return 1}}" },
    ] as never,
  });
}
const metrics = createBundlerMetrics();
const reputation = new Reputation();
const mempool = new Mempool(
  {
    maxOps: cfg.maxMempoolOps,
    maxOpsPerUnstakedSender: cfg.maxOpsPerUnstakedSender,
    maxOpsPerUnstakedEntity: cfg.maxOpsPerUnstakedEntity,
  },
  reputation,
);
const validator = new UserOpValidator(client, sim, {
  safeMode: cfg.safeMode,
  minStake: cfg.minStake,
  minUnstakeDelaySec: cfg.minUnstakeDelaySec,
  maxVerificationGas: cfg.maxVerificationGas,
});
const redis = redisClient(cfg.redisUrl);
redis.on("error", (e: unknown) => {
  log("redis_error", { message: e instanceof Error ? e.message : "unknown" });
});
await redis.connect();
const persistence = new Persistence(
  new RedisPoolStore(redis, `agentrail:bundler:${String(cfg.chainId)}:${account.address.toLowerCase()}`),
  mempool,
  reputation,
  log,
);
// A bundle of the previous process may still be on its way: its ops would validate again and be sent twice.
for (let i = 0; i < 60; i++) {
  const [mined, pending] = await Promise.all([
    client.getTransactionCount({ address: account.address, blockTag: "latest" }),
    client.getTransactionCount({ address: account.address, blockTag: "pending" }),
  ]);
  if (pending <= mined) break;
  await new Promise((r) => setTimeout(r, 1_000));
}
await persistence.restore(validator);
const executor = new Executor(
  client,
  wallet,
  validator,
  mempool,
  reputation,
  metrics,
  {
    entryPoint: cfg.entryPoint,
    beneficiary: cfg.beneficiary ?? account.address,
    maxBundleGas: cfg.maxBundleGas,
    maxBundleOps: cfg.maxBundleOps,
    replaceAfterBlocks: cfg.replaceAfterBlocks,
    maxReplacements: cfg.maxReplacements,
  },
  log,
);
const lookup = new UserOpLookup(client, cfg.entryPoint, cfg.chainId, cfg.receiptLookbackBlocks);
const service = new BundlerService({
  client,
  chainId: cfg.chainId,
  entryPoint: cfg.entryPoint,
  sim,
  validator,
  mempool,
  reputation,
  persistence,
  executor,
  lookup,
  metrics,
  log,
});

let auto = cfg.autoBundleIntervalMs > 0;
let timer: NodeJS.Timeout | undefined;
const tick = (): void => {
  timer = undefined;
  if (!auto) return;
  void executor
    .sendBundle()
    .catch((e: unknown) => {
      log("bundle_error", { message: e instanceof Error ? e.message : String(e) });
    })
    .finally(() => {
      metrics.mempoolSize.set(mempool.size);
      if (auto && timer === undefined) timer = setTimeout(tick, cfg.autoBundleIntervalMs);
    });
};
const setAutoBundling = (on: boolean): void => {
  auto = on && cfg.autoBundleIntervalMs > 0;
  if (auto && timer === undefined) timer = setTimeout(tick, cfg.autoBundleIntervalMs);
  if (!auto && timer !== undefined) {
    clearTimeout(timer);
    timer = undefined;
  }
};
setAutoBundling(auto);
const save = async (): Promise<void> => {
  persistence.decay();
  try {
    await persistence.sync();
  } catch (e) {
    log("sync_error", { message: e instanceof Error ? e.message : "unknown" });
  }
  setTimeout(() => void save(), 1_000).unref();
};
void save();

createJsonRpcServer({
  ...bundlerRpc({
    chainId: cfg.chainId,
    entryPoint: cfg.entryPoint,
    service,
    mempool,
    reputation,
    executor,
    metrics,
    limiter: new RemoteRateLimiter(cfg.requestsPerMinute),
    debugMethods: cfg.debugMethods,
    setAutoBundling,
    log,
  }),
  maxBody: 256 * 1024,
  allowBatch: true,
  health: () => ({ ok: true, executor: account.address, mempool: mempool.size, safeMode: cfg.safeMode }),
  metrics: () => metrics.registry.render(),
}).listen(cfg.port, cfg.host, () => {
  log("listening", {
    host: cfg.host,
    port: cfg.port,
    chainId: cfg.chainId,
    executor: account.address,
    safeMode: cfg.safeMode,
    autoBundleIntervalMs: cfg.autoBundleIntervalMs,
  });
});
