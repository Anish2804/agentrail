// Pay one x402 call with the SDK's createX402Fetch (used by scripts/e2e-phase4.sh against the local stack).
// Env: X402_URL, X402_RPC, X402_ACCOUNT, X402_VALIDATOR, X402_ASSET, X402_MAX_SLOTS, X402_SESSION_KEY (never printed).
// Prints {"status": <http>, "success": <bool>, "transaction": <hash>}.
import { createPublicClient, http } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import { chainReader, createX402Fetch, paymentResponse } from "../dist/index.js";

const env = (k) => {
  const v = process.env[k];
  if (!v) throw new Error(`${k} is required`);
  return v;
};
const client = createPublicClient({ transport: http(env("X402_RPC")) });
const chainId = await client.getChainId();
const pay = createX402Fetch({
  account: env("X402_ACCOUNT"),
  validator: env("X402_VALIDATOR"),
  sessionKey: privateKeyToAccount(env("X402_SESSION_KEY")),
  chainId,
  assets: [env("X402_ASSET")],
  maxAmount: 10_000n,
  maxSlots: Number(env("X402_MAX_SLOTS")),
  chain: chainReader(client, env("X402_VALIDATOR")),
});
const res = await pay(env("X402_URL"));
const settled = paymentResponse(res);
console.log(
  JSON.stringify({
    status: res.status,
    success: settled?.success ?? false,
    transaction: settled?.transaction ?? "",
  }),
);
