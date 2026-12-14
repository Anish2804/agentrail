import { createPublicClient, defineChain, http } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import { entryPoint07Abi } from "viem/account-abstraction";
import { loadConfig } from "./config.js";
import { createRpcServer, type Logger } from "./rpc.js";
import { Sponsor } from "./sponsor.js";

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
const sponsor = new Sponsor(cfg, client, signer);

// T10 residual: an op sponsored on a stale mirror that still failed in execution puts its sender on cooldown.
client.watchContractEvent({
  address: cfg.entryPoint,
  abi: entryPoint07Abi,
  eventName: "UserOperationEvent",
  args: { paymaster: cfg.paymaster },
  onLogs: (logs) => {
    for (const l of logs) {
      if (l.args.success === false && l.args.sender !== undefined) {
        sponsor.strike(l.args.sender, Math.floor(Date.now() / 1000));
        log("strike", { sender: l.args.sender, userOpHash: l.args.userOpHash });
      }
    }
  },
  onError: (e) => {
    log("watch_error", { message: e.message });
  },
});

createRpcServer(sponsor, log).listen(cfg.port, cfg.host, () => {
  log("listening", {
    host: cfg.host,
    port: cfg.port,
    chainId: cfg.chainId,
    paymaster: cfg.paymaster,
    signer: signer.address,
  });
});
