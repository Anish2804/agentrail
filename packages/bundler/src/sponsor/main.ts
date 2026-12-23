import { createPublicClient, defineChain, http } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import { redisClient } from "../common/redis.js";
import { loadConfig } from "./config.js";
import { FailureWatch } from "./failures.js";
import { createRpcServer, type Logger } from "./rpc.js";
import { Sponsor } from "./sponsor.js";
import { RedisStore } from "./store.js";

/** Structured one-line JSON logs. Never includes keys or signatures. */
const log: Logger = (event, fields) => {
  process.stdout.write(
    `${JSON.stringify({ t: new Date().toISOString(), svc: "sponsor", event, ...fields })}\n`,
  );
};

const cfg = loadConfig();
const chain = defineChain({
  id: cfg.chainId,
  name: cfg.chainId === 84532 ? "Base Sepolia" : "Anvil",
  nativeCurrency: { name: "Ether", symbol: "ETH", decimals: 18 },
  rpcUrls: { default: { http: [cfg.rpcUrl] } },
});
const client = createPublicClient({ chain, transport: http(cfg.rpcUrl), pollingInterval: 1_000 });
const rpcChain = await client.getChainId();
if (rpcChain !== cfg.chainId) throw new Error(`sponsor: RPC is chain ${rpcChain}, configured ${cfg.chainId}`);
const signer = privateKeyToAccount(cfg.sponsorKey);
const onChainSigner = await client.readContract({
  address: cfg.paymaster,
  abi: [
    { type: "function", name: "signer", inputs: [], outputs: [{ type: "address" }], stateMutability: "view" },
  ] as const,
  functionName: "signer",
});
if (onChainSigner.toLowerCase() !== signer.address.toLowerCase()) {
  throw new Error(`sponsor: key is not the paymaster's signer (${onChainSigner})`);
}
const redis = redisClient(cfg.redisUrl);
redis.on("error", (e: unknown) => {
  log("redis_error", { message: e instanceof Error ? e.message : "unknown" });
});
await redis.connect();
const store = new RedisStore(redis, `agentrail:sponsor:${cfg.chainId}:${cfg.paymaster.toLowerCase()}`);
const sponsor = new Sponsor(cfg, client, signer, store);

// T10 residual: an op sponsored on a stale mirror that still failed in execution puts its sender on cooldown.
const failures = new FailureWatch(client, store, cfg, async (sender, blockTime, userOpHash) => {
  await sponsor.strike(sender, blockTime);
  log("strike", { sender, userOpHash });
});
const watch = async (): Promise<void> => {
  try {
    await failures.poll();
  } catch (e) {
    // the position is unchanged, so the next round reads the same blocks again
    log("watch_error", { message: e instanceof Error ? e.name : "unknown" });
  }
  setTimeout(() => void watch(), 1_000);
};
await watch(); // failures from the time before the start count before the first request

createRpcServer(sponsor, log).listen(cfg.port, cfg.host, () => {
  log("listening", {
    host: cfg.host,
    port: cfg.port,
    chainId: cfg.chainId,
    paymaster: cfg.paymaster,
    signer: signer.address,
  });
});
