/**
 * Phase 3 gate driver: gasless deploy + session-key UserOps through a real ERC-4337 bundler and the AgentRail sponsor,
 * on local Anvil (31337) or Base Sepolia (84532). Every outcome is read back from the chain; the report holds the real
 * userOpHashes / transaction hashes (honesty rule: nothing is assumed).
 *
 * Steps
 *   1 deploy       owner passkey op with initCode (counterfactual account with 0 ETH) installing the session validator
 *                  with one agent session, SPONSORED                                  -> deployed, account ETH still 0
 *   2 sessionPay   agent session-key USDC payment, SPONSORED                           -> success, merchant paid
 *   3 t10Refused   agent payment above the remaining daily cap                         -> sponsor refuses to sign (T10)
 *   4 approve      owner op approving the paymaster for USDC gas, SPONSORED           -> success
 *   5 tokenPay     agent payment, gas paid in USDC (TOKEN mode)                        -> success, USDC charge recorded
 *   6 tampered     sponsored op whose callData is changed after sponsorship            -> bundler rejects (AA34 / -32507)
 *
 * AgentRail bundler only (it exposes debug_bundler_*; Anvil): ERC-7562 enforced by tracing, on the real chain
 *   7 opcodeRule   op whose paymaster reads TIMESTAMP in validation                    -> -32502 OP-011
 *   8 storageRule  op whose unstaked paymaster writes its own storage in validation    -> -32505 STO-031
 *   9 replacement  same nonce: +5% fees rejected, +15% replaces; bundle; receipt + byHash agree with the chain
 *  10 metrics      /metrics counts the included and rejected ops; reputation records the paymaster's inclusions
 *  11 restart      the bundler is killed with an accepted op waiting: it is mined after the restart, a ban is kept
 */
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import {
  createPublicClient,
  createWalletClient,
  encodeFunctionData,
  formatEther,
  getAddress,
  http,
  parseEventLogs,
  type Abi,
  type Address,
  type Chain,
  type Hex,
} from "viem";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { entryPoint07Abi, formatUserOperationRequest } from "viem/account-abstraction";
import { anvil, baseSepolia } from "viem/chains";
import {
  agentPaymasterAbi,
  dummySessionSignature,
  encodeCreateAccount,
  encodeExecute,
  encodeInstallSessionValidator,
  encodePasskeyInitData,
  encodeSessionCallData,
  ENTRYPOINT_V07,
  getCounterfactualAddress,
  mockUSDCAbi,
  signSessionUserOp,
  userOpHash,
  type Call,
  type SessionGrant,
  type UserOp,
} from "@agentrail/sdk";
import { SoftPasskey } from "./passkey.js";

// ------------------------------------------------------------------ config

interface Deployment {
  chainId: number;
  entryPoint: Address;
  passkeyValidator: Address;
  factory: Address;
  sessionValidator: Address;
  token: Address;
  paymaster: Address;
}

function env(name: string): string {
  const v = process.env[name];
  if (v === undefined || v === "") throw new Error(`e2e: ${name} is required`);
  return v;
}

const rpcUrl = env("E2E_RPC_URL");
const bundlerUrl = env("E2E_BUNDLER_URL");
const sponsorUrl = env("E2E_SPONSOR_URL");
const funderKey = env("E2E_FUNDER_PRIVATE_KEY") as Hex;
const dep = JSON.parse(readFileSync(env("E2E_DEPLOYMENT"), "utf8")) as Deployment;
const reportPath = env("E2E_REPORT");
const chain: Chain =
  dep.chainId === 84532
    ? baseSepolia
    : dep.chainId === 31337
      ? anvil
      : (() => {
          throw new Error("Anvil / Base Sepolia only");
        })();
/** Payment unit: 1 USDC locally (MockUSDC), 0.01 USDC on Base Sepolia (faucet funds are scarce). */
const UNIT = dep.chainId === 84532 ? 10_000n : 1_000_000n;

const client = createPublicClient({ chain, transport: http(rpcUrl), pollingInterval: 500 });
const funder = createWalletClient({
  chain,
  transport: http(rpcUrl),
  account: privateKeyToAccount(funderKey),
});

// ------------------------------------------------------------------ JSON-RPC

class RpcFailure extends Error {
  constructor(
    readonly code: number,
    message: string,
  ) {
    super(message);
  }
}

async function rpc<T>(url: string, method: string, params: unknown[]): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }, (_k, v: unknown) =>
      typeof v === "bigint" ? `0x${v.toString(16)}` : v,
    ),
  });
  const body = (await res.json()) as { result?: T; error?: { code: number; message: string } };
  if (body.error !== undefined) throw new RpcFailure(body.error.code, body.error.message);
  if (body.result === undefined) throw new Error(`${method}: empty result`);
  return body.result;
}

interface PmFields {
  paymaster: Address;
  paymasterData: Hex;
  paymasterVerificationGasLimit: Hex;
  paymasterPostOpGasLimit: Hex;
}

type Context = { mode: "sponsored" | "token"; sessionSigner?: Address };

const chainHex = `0x${dep.chainId.toString(16)}`;
const withPm = (op: UserOp, pm: PmFields): UserOp => ({
  ...op,
  paymaster: pm.paymaster,
  paymasterData: pm.paymasterData,
  paymasterVerificationGasLimit: BigInt(pm.paymasterVerificationGasLimit),
  paymasterPostOpGasLimit: BigInt(pm.paymasterPostOpGasLimit),
});

// ------------------------------------------------------------------ op pipeline

type Signer = (op: UserOp) => Promise<Hex>;

/**
 * Op fees: Alto publishes its required price (pimlico_getUserOperationGasPrice); a bundler without that method gets
 * 2 x base fee + the node's suggested priority fee.
 */
async function gasPrice(): Promise<{ maxFeePerGas: bigint; maxPriorityFeePerGas: bigint }> {
  try {
    const p = await rpc<{ fast: { maxFeePerGas: Hex; maxPriorityFeePerGas: Hex } }>(
      bundlerUrl,
      "pimlico_getUserOperationGasPrice",
      [],
    );
    return {
      maxFeePerGas: BigInt(p.fast.maxFeePerGas),
      maxPriorityFeePerGas: BigInt(p.fast.maxPriorityFeePerGas),
    };
  } catch (e) {
    if (!(e instanceof RpcFailure) || e.code !== -32601) throw e;
  }
  const block = await client.getBlock({ blockTag: "latest" });
  const priority = await client.estimateMaxPriorityFeePerGas();
  return { maxFeePerGas: (block.baseFeePerGas ?? 0n) * 2n + priority, maxPriorityFeePerGas: priority };
}

/** stub -> estimate -> margins -> sponsor -> sign. Returns the signed op ready for eth_sendUserOperation. */
async function prepare(
  base: Omit<
    UserOp,
    | "callGasLimit"
    | "verificationGasLimit"
    | "preVerificationGas"
    | "maxFeePerGas"
    | "maxPriorityFeePerGas"
    | "signature"
  >,
  dummySig: Hex,
  sign: Signer,
  ctx: Context,
  feeOverride?: { maxFeePerGas: bigint; maxPriorityFeePerGas: bigint },
): Promise<UserOp> {
  const fees = feeOverride ?? (await gasPrice());
  let op: UserOp = {
    ...base,
    callGasLimit: 0n,
    verificationGasLimit: 0n,
    preVerificationGas: 0n,
    ...fees,
    signature: dummySig,
  };
  const stub = await rpc<PmFields>(sponsorUrl, "pm_getPaymasterStubData", [
    formatUserOperationRequest(op),
    ENTRYPOINT_V07,
    chainHex,
    ctx,
  ]);
  op = withPm(op, stub);
  const est = await rpc<{ callGasLimit: Hex; verificationGasLimit: Hex; preVerificationGas: Hex }>(
    bundlerUrl,
    "eth_estimateUserOperationGas",
    [formatUserOperationRequest(op), ENTRYPOINT_V07],
  );
  // Margins: placeholder signatures fail early in validation (session: before the policy check), so verification is
  // under-estimated; unused verification gas is not penalised in v0.7. Call gas gets 20% (10% of unused is billed).
  op = {
    ...op,
    callGasLimit: (BigInt(est.callGasLimit) * 12n) / 10n,
    verificationGasLimit: (BigInt(est.verificationGasLimit) * 15n) / 10n + 60_000n,
    preVerificationGas: (BigInt(est.preVerificationGas) * 11n) / 10n,
  };
  op = withPm(
    op,
    await rpc<PmFields>(sponsorUrl, "pm_getPaymasterData", [
      formatUserOperationRequest(op),
      ENTRYPOINT_V07,
      chainHex,
      ctx,
    ]),
  );
  return { ...op, signature: await sign(op) };
}

interface OpResult {
  userOpHash: Hex;
  transactionHash: Hex;
  blockNumber: string;
  success: boolean;
  actualGasCostWei: string;
  actualGasUsed: string;
  paymaster: Address;
  latencyMs: number;
}

async function submit(op: UserOp): Promise<OpResult> {
  const t0 = performance.now();
  const hash = await rpc<Hex>(bundlerUrl, "eth_sendUserOperation", [
    formatUserOperationRequest(op),
    ENTRYPOINT_V07,
  ]);
  for (let i = 0; i < 120; i++) {
    const r = await rpc<{ receipt: { transactionHash: Hex; blockNumber: Hex } } | null>(
      bundlerUrl,
      "eth_getUserOperationReceipt",
      [hash],
    ).catch(() => null);
    if (r !== null) {
      // Read the outcome from the chain itself, not from the bundler.
      const receipt = await client.getTransactionReceipt({ hash: r.receipt.transactionHash });
      const ev = parseEventLogs({
        abi: entryPoint07Abi,
        eventName: "UserOperationEvent",
        logs: receipt.logs,
      }).find((l) => l.args.userOpHash === hash);
      if (ev === undefined) throw new Error(`no UserOperationEvent for ${hash}`);
      return {
        userOpHash: hash,
        transactionHash: r.receipt.transactionHash,
        blockNumber: receipt.blockNumber.toString(),
        success: ev.args.success,
        actualGasCostWei: ev.args.actualGasCost.toString(),
        actualGasUsed: ev.args.actualGasUsed.toString(),
        paymaster: ev.args.paymaster,
        latencyMs: Math.round(performance.now() - t0),
      };
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`userOp ${hash} not included within 60 s`);
}

// ------------------------------------------------------------------ scenario

const report: Record<string, unknown> = {
  chainId: dep.chainId,
  startedAt: new Date().toISOString(),
  deployment: dep,
  steps: {},
};
const steps = report.steps as Record<string, unknown>;
const outcome = { failed: false };
function check(name: string, ok: boolean, detail: object): void {
  steps[name] = { ok, ...detail };
  if (!ok) outcome.failed = true;
  console.log(
    `${ok ? "ok      " : "FAILED  "} ${name} ${JSON.stringify(detail, (_k, v: unknown) => (typeof v === "bigint" ? v.toString() : v))}`,
  );
}

const usdc = (who: Address) =>
  client.readContract({ address: dep.token, abi: mockUSDCAbi, functionName: "balanceOf", args: [who] });
const nonceOf = (who: Address) =>
  client.readContract({
    address: ENTRYPOINT_V07,
    abi: entryPoint07Abi,
    functionName: "getNonce",
    args: [who, 0n],
  });

const owner = new SoftPasskey();
const ownerInit = encodePasskeyInitData(owner.x, owner.y, true, "0x6532652d7068617365332d6f776e6572");
const salt = BigInt(Date.now());
const account = await getCounterfactualAddress(client, dep.factory, ownerInit, salt);
const agent = privateKeyToAccount(generatePrivateKey()); // throwaway session key, held only by the "agent"
const merchant = getAddress(`0x${Buffer.from(generatePrivateKey().slice(2, 42), "hex").toString("hex")}`);
report.account = account;
report.agent = agent.address;
report.merchant = merchant;

const ownerSign: Signer = (op) =>
  Promise.resolve(owner.sign(dep.passkeyValidator, userOpHash(op, dep.chainId)));
const agentSign: Signer = (op) =>
  signSessionUserOp({ op, chainId: dep.chainId, sessionValidator: dep.sessionValidator, sessionKey: agent });
const ownerDummy = SoftPasskey.dummy(dep.passkeyValidator);
const agentDummy = dummySessionSignature(dep.sessionValidator, agent.address);

// Fund the counterfactual account with USDC only (no ETH): local mint / testnet transfer from the funder.
const fundAmount = 20n * UNIT;
const fundTx =
  dep.chainId === 31337
    ? await funder.writeContract({
        address: dep.token,
        abi: mockUSDCAbi,
        functionName: "mint",
        args: [account, fundAmount],
      })
    : await funder.writeContract({
        address: dep.token,
        abi: mockUSDCAbi,
        functionName: "transfer",
        args: [account, fundAmount],
      });
await client.waitForTransactionReceipt({ hash: fundTx });
report.fundTx = fundTx;

const head = await client.getBlock();
const grant: SessionGrant = {
  signer: agent.address,
  config: {
    validAfter: Number(head.timestamp) - 60,
    validUntil: Number(head.timestamp) + 86_400,
    token: dep.token,
    maxPerTx: 5n * UNIT,
    dailyLimit: 6n * UNIT,
    maxTxPerDay: 10,
    allow1271: false,
  },
  recipients: [merchant],
  calls: [],
};

// 1 gasless deploy
const codeBefore = await client.getCode({ address: account });
const ethBefore = await client.getBalance({ address: account });
const deployOp = await prepare(
  {
    sender: account,
    nonce: 0n,
    factory: dep.factory,
    factoryData: encodeCreateAccount(ownerInit, salt),
    callData: encodeInstallSessionValidator(dep.sessionValidator, grant),
  },
  ownerDummy,
  ownerSign,
  { mode: "sponsored" },
);
const r1 = await submit(deployOp);
const codeAfter = await client.getCode({ address: account });
const ethAfter = await client.getBalance({ address: account });
check(
  "1 deploy (gasless, sponsored)",
  r1.success &&
    (codeBefore ?? "0x") === "0x" &&
    (codeAfter ?? "0x") !== "0x" &&
    ethBefore === 0n &&
    ethAfter === 0n,
  {
    ...r1,
    accountEthWei: ethAfter.toString(),
  },
);

// 2 session-key payment, sponsored
const pay = (amount: bigint): Call[] => [
  {
    to: dep.token,
    data: encodeFunctionData({ abi: mockUSDCAbi, functionName: "transfer", args: [merchant, amount] }),
  },
];
const agentCtx = (mode: Context["mode"]): Context => ({ mode, sessionSigner: agent.address });
const r2 = await submit(
  await prepare(
    { sender: account, nonce: await nonceOf(account), callData: encodeSessionCallData(pay(4n * UNIT)) },
    agentDummy,
    agentSign,
    agentCtx("sponsored"),
  ),
);
check(
  "2 sessionPay (session key, sponsored)",
  r2.success &&
    (await usdc(merchant)) === 4n * UNIT &&
    (await client.getBalance({ address: account })) === 0n,
  r2,
);

// 3 T10: 4 spent of 6 per day; 3 more would fail in execution. An attacker skips gas estimation and asks the sponsor
//   directly with hand-set gas limits: the sponsor must refuse to sign. (The bundler's estimation refuses it too.)
{
  const overCap: UserOp = {
    sender: account,
    nonce: await nonceOf(account),
    callData: encodeSessionCallData(pay(3n * UNIT)),
    callGasLimit: 300_000n,
    verificationGasLimit: 400_000n,
    preVerificationGas: 100_000n,
    maxFeePerGas: deployOp.maxFeePerGas,
    maxPriorityFeePerGas: deployOp.maxPriorityFeePerGas,
    signature: agentDummy,
  };
  let sponsorRefusal = "";
  try {
    await rpc<PmFields>(sponsorUrl, "pm_getPaymasterData", [
      formatUserOperationRequest(overCap),
      ENTRYPOINT_V07,
      chainHex,
      agentCtx("sponsored"),
    ]);
  } catch (e) {
    sponsorRefusal = e instanceof RpcFailure ? e.message : "";
  }
  let bundlerRefusal = "";
  try {
    await prepare(
      { sender: account, nonce: overCap.nonce, callData: overCap.callData },
      agentDummy,
      agentSign,
      agentCtx("sponsored"),
    );
  } catch (e) {
    bundlerRefusal = e instanceof Error ? e.message.slice(0, 200) : "";
  }
  check("3 t10Refused (sponsor refuses over-cap op)", /daily cap/.test(sponsorRefusal), {
    sponsorRefusal,
    bundlerEstimation: bundlerRefusal,
  });
}

// 4 owner approves the paymaster for USDC gas (the allowance is the on-chain cap on gas paid in USDC)
const approveCall: Call[] = [
  {
    to: dep.token,
    data: encodeFunctionData({ abi: mockUSDCAbi, functionName: "approve", args: [dep.paymaster, 5n * UNIT] }),
  },
];
const r4 = await submit(
  await prepare(
    { sender: account, nonce: await nonceOf(account), callData: encodeExecute(approveCall) },
    ownerDummy,
    ownerSign,
    { mode: "sponsored" },
  ),
);
check("4 approve (owner, sponsored)", r4.success, r4);

// 5 session payment with gas paid in USDC
const before5 = {
  account: await usdc(account),
  merchant: await usdc(merchant),
  pm: await usdc(dep.paymaster),
};
const r5 = await submit(
  await prepare(
    { sender: account, nonce: await nonceOf(account), callData: encodeSessionCallData(pay(1n * UNIT)) },
    agentDummy,
    agentSign,
    agentCtx("token"),
  ),
);
const tokenCharged = (await usdc(dep.paymaster)) - before5.pm;
const tokenOk =
  r5.success &&
  (await usdc(merchant)) - before5.merchant === 1n * UNIT &&
  tokenCharged > 0n &&
  before5.account - (await usdc(account)) === 1n * UNIT + tokenCharged;
check("5 tokenPay (session key, gas in USDC)", tokenOk, { ...r5, usdcCharged: tokenCharged.toString() });

// 6 tampered: sponsor signs one call, the agent swaps in another and re-signs; the bundler must reject it
// (paymaster signature check fails: AA34 from Alto, -32507 from the AgentRail bundler).
const honest = await prepare(
  { sender: account, nonce: await nonceOf(account), callData: encodeSessionCallData(pay(1n)) },
  agentDummy,
  agentSign,
  agentCtx("sponsored"),
);
const tampered: UserOp = { ...honest, callData: encodeSessionCallData(pay(2n)) };
const tamperedSigned = { ...tampered, signature: await agentSign(tampered) };
try {
  const h = await rpc<Hex>(bundlerUrl, "eth_sendUserOperation", [
    formatUserOperationRequest(tamperedSigned),
    ENTRYPOINT_V07,
  ]);
  check("6 tampered (bundler rejects)", false, { accepted: h });
} catch (e) {
  const msg = e instanceof Error ? e.message : String(e);
  const code = e instanceof RpcFailure ? e.code : undefined;
  // Alto reports the EntryPoint reason (AA34); the AgentRail bundler the ERC-7769 code for a failed signature check
  const rejected = /AA34/.test(msg) || (code === -32507 && /paymaster signature/.test(msg));
  check("6 tampered (bundler rejects)", rejected, { rejection: msg.slice(0, 200), code });
}

// ------------------------------------------------------------------ AgentRail bundler (Phase 3b)

const isAgentRailBundler =
  dep.chainId === 31337 &&
  (await rpc<unknown>(bundlerUrl, "debug_bundler_dumpReputation", []).then(
    () => true,
    () => false,
  ));
if (isAgentRailBundler) {
  const out = join(dirname(dirname(env("E2E_DEPLOYMENT"))), "out", "RuleBreakers.sol");
  const deployBreaker = async (name: string): Promise<Address> => {
    const art = JSON.parse(readFileSync(join(out, `${name}.json`), "utf8")) as {
      abi: Abi;
      bytecode: { object: Hex };
    };
    const hash = await funder.deployContract({
      abi: art.abi,
      bytecode: art.bytecode.object,
      args: [ENTRYPOINT_V07],
    });
    const addr = (await client.waitForTransactionReceipt({ hash })).contractAddress;
    if (addr === null || addr === undefined) throw new Error(`${name} not deployed`);
    const dep1 = await funder.writeContract({
      address: addr,
      abi: art.abi,
      functionName: "deposit",
      value: 10n ** 18n,
    });
    await client.waitForTransactionReceipt({ hash: dep1 });
    return addr;
  };
  /** A session payment of 1 base unit through `paymaster`, hand-set limits (no sponsor involved). */
  const breakerOp = async (paymaster: Address): Promise<UserOp> => {
    const fees = await gasPrice();
    const op: UserOp = {
      sender: account,
      nonce: await nonceOf(account),
      callData: encodeSessionCallData(pay(1n)),
      callGasLimit: 300_000n,
      verificationGasLimit: 600_000n,
      preVerificationGas: 120_000n,
      ...fees,
      paymaster,
      paymasterVerificationGasLimit: 100_000n,
      paymasterPostOpGasLimit: 0n,
      paymasterData: "0x",
      signature: "0x",
    };
    return { ...op, signature: await agentSign(op) };
  };
  const expectRejected = async (name: string, op: UserOp, code: number, pattern: RegExp): Promise<void> => {
    try {
      const h = await rpc<Hex>(bundlerUrl, "eth_sendUserOperation", [
        formatUserOperationRequest(op),
        ENTRYPOINT_V07,
      ]);
      check(name, false, { accepted: h });
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      const got = e instanceof RpcFailure ? e.code : undefined;
      check(name, got === code && pattern.test(msg), { code: got, rejection: msg.slice(0, 240) });
    }
  };

  // 7 / 8: the bundler's tracer sees the paymaster's validation and refuses before anything reaches the chain
  await expectRejected(
    "7 opcodeRule (TIMESTAMP in paymaster validation)",
    await breakerOp(await deployBreaker("TimestampPaymaster")),
    -32502,
    /OP-011 .*TIMESTAMP/,
  );
  await expectRejected(
    "8 storageRule (unstaked paymaster writes own storage)",
    await breakerOp(await deployBreaker("CountingPaymaster")),
    -32505,
    /STO-031/,
  );

  // 9 replacement: manual bundling so the first op waits in the mempool
  await rpc(bundlerUrl, "debug_bundler_setBundlingMode", ["manual"]);
  try {
    const nonce = await nonceOf(account);
    const base = { sender: account, nonce, callData: encodeSessionCallData(pay(1n)) };
    const f0 = await gasPrice();
    const scaled = (pct: bigint) => ({
      maxFeePerGas: (f0.maxFeePerGas * pct) / 100n,
      maxPriorityFeePerGas: (f0.maxPriorityFeePerGas * pct) / 100n,
    });
    const first = await prepare(base, agentDummy, agentSign, agentCtx("sponsored"), f0);
    const h1 = await rpc<Hex>(bundlerUrl, "eth_sendUserOperation", [
      formatUserOperationRequest(first),
      ENTRYPOINT_V07,
    ]);
    let cheapRejected = "";
    try {
      await rpc(bundlerUrl, "eth_sendUserOperation", [
        formatUserOperationRequest(
          await prepare(base, agentDummy, agentSign, agentCtx("sponsored"), scaled(105n)),
        ),
        ENTRYPOINT_V07,
      ]);
    } catch (e) {
      cheapRejected = e instanceof Error ? e.message : String(e);
    }
    const bumped = await prepare(base, agentDummy, agentSign, agentCtx("sponsored"), scaled(115n));
    const h2 = await rpc<Hex>(bundlerUrl, "eth_sendUserOperation", [
      formatUserOperationRequest(bumped),
      ENTRYPOINT_V07,
    ]);
    const pool = await rpc<{ maxFeePerGas: Hex }[]>(bundlerUrl, "debug_bundler_dumpMempool", []);
    const bundleTx = await rpc<Hex | null>(bundlerUrl, "debug_bundler_sendBundleNow", []);
    const receipt = await rpc<{ success: boolean; receipt: { transactionHash: Hex } } | null>(
      bundlerUrl,
      "eth_getUserOperationReceipt",
      [h2],
    );
    const replacedReceipt = await rpc<unknown>(bundlerUrl, "eth_getUserOperationReceipt", [h1]);
    const byHash = await rpc<{ transactionHash: Hex; userOperation: { maxFeePerGas: Hex } } | null>(
      bundlerUrl,
      "eth_getUserOperationByHash",
      [h2],
    );
    // the chain is the judge: the bundle tx carries a successful UserOperationEvent for h2 only
    const chainReceipt =
      bundleTx === null ? undefined : await client.getTransactionReceipt({ hash: bundleTx });
    const events = parseEventLogs({
      abi: entryPoint07Abi,
      eventName: "UserOperationEvent",
      logs: chainReceipt?.logs ?? [],
    });
    const onChain = events.find((l) => l.args.userOpHash === h2);
    const conditions = {
      cheapRejected: /replacement underpriced/.test(cheapRejected),
      newHash: h1 !== h2,
      poolHoldsOnlyBumped:
        pool.length === 1 && BigInt(pool[0]?.maxFeePerGas ?? "0x0") === bumped.maxFeePerGas,
      bumpedIncludedOnChain: onChain?.args.success === true,
      replacedNotOnChain: events.every((l) => l.args.userOpHash !== h1),
      receiptMatchesChain: receipt?.success === true && receipt.receipt.transactionHash === bundleTx,
      replacedHasNoReceipt: replacedReceipt === null,
      byHashMatchesChain:
        byHash?.transactionHash === bundleTx &&
        BigInt(byHash.userOperation.maxFeePerGas) === bumped.maxFeePerGas,
    };
    check(
      "9 replacement (fee bump, manual bundle, receipt/byHash)",
      Object.values(conditions).every(Boolean),
      {
        replacedUserOpHash: h1,
        userOpHash: h2,
        transactionHash: bundleTx,
        conditions,
      },
    );
  } finally {
    await rpc(bundlerUrl, "debug_bundler_setBundlingMode", ["auto"]);
  }

  // 10 metrics + reputation
  const metricsText = await (await fetch(new URL("/metrics", bundlerUrl))).text();
  const metric = (re: RegExp): number => Number(re.exec(metricsText)?.[1] ?? "0");
  const included = metric(/^agentrail_bundler_userops_included_total (\d+)$/m);
  const rejected7562 = metric(/^agentrail_bundler_userops_rejected_total\{code="-32502"\} (\d+)$/m);
  const rep = await rpc<{ address: string; opsIncluded: number; status: string }[]>(
    bundlerUrl,
    "debug_bundler_dumpReputation",
    [],
  );
  const pmRep = rep.find((r) => r.address === dep.paymaster.toLowerCase());
  check(
    "10 metrics (counters, reputation)",
    included >= 5 && rejected7562 >= 1 && (pmRep?.opsIncluded ?? 0) >= 5,
    {
      included,
      rejected7562,
      paymasterReputation: pmRep,
    },
  );

  // 11 restart: E2E_BUNDLER_CONTAINER is the bundler's container
  const container = env("E2E_BUNDLER_CONTAINER");
  const banned = privateKeyToAccount(generatePrivateKey()).address;
  await rpc(bundlerUrl, "debug_bundler_setBundlingMode", ["manual"]);
  await rpc(bundlerUrl, "debug_bundler_setReputation", [
    [{ address: banned, opsSeen: 10_000, opsIncluded: 0 }],
  ]);
  const waiting = await prepare(
    { sender: account, nonce: await nonceOf(account), callData: encodeSessionCallData(pay(1n)) },
    agentDummy,
    agentSign,
    agentCtx("sponsored"),
    await gasPrice(),
  );
  const waitingHash = await rpc<Hex>(bundlerUrl, "eth_sendUserOperation", [
    formatUserOperationRequest(waiting),
    ENTRYPOINT_V07,
  ]);
  await new Promise((r) => setTimeout(r, 1_500)); // reputation is saved once a second
  const minedBefore = (await nonceOf(account)) !== waiting.nonce;
  execFileSync("docker", ["kill", "--signal", "KILL", container], { stdio: "ignore" });
  execFileSync("docker", ["start", container], { stdio: "ignore" });
  interface OpReceipt {
    success: boolean;
    receipt: { transactionHash: Hex };
  }
  let after: OpReceipt | null = null;
  for (let i = 0; i < 60 && after === null; i++) {
    await new Promise((r) => {
      setTimeout(r, 500);
    });
    try {
      after = await rpc<OpReceipt | null>(bundlerUrl, "eth_getUserOperationReceipt", [waitingHash]);
    } catch {
      // still starting
    }
  }
  const repAfter = await rpc<{ address: string; status: string }[]>(
    bundlerUrl,
    "debug_bundler_dumpReputation",
    [],
  );
  const nonceUsed = (await nonceOf(account)) === waiting.nonce + 1n;
  const banStatus = repAfter.find((r) => r.address === banned.toLowerCase())?.status;
  check(
    "11 restart (killed with an op waiting)",
    !minedBefore && after?.success === true && nonceUsed && banStatus === "banned",
    {
      userOpHash: waitingHash,
      transactionHash: after?.receipt.transactionHash,
      minedBefore,
      nonceUsed,
      banStatus,
    },
  );
}

const deposit = await client.readContract({
  address: dep.paymaster,
  abi: agentPaymasterAbi,
  functionName: "getDeposit",
});
report.paymasterDepositEth = formatEther(deposit);
report.finishedAt = new Date().toISOString();
report.ok = !outcome.failed;
mkdirSync(dirname(reportPath), { recursive: true });
writeFileSync(reportPath, `${JSON.stringify(report, null, 2)}\n`);
console.log(`report: ${reportPath}`);
if (outcome.failed) process.exit(1);
