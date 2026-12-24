// Phase 8c gate driver (scripts/e2e-console-owner.sh): an owner creates an account, sets limits, edits and revokes an
// agent key and uses the kill switch in headless Chromium (CDP virtual authenticator). Signatures are real WebAuthn
// assertions, operations go through the real sponsor and bundler, results are read from the contracts, and an agent
// holding the granted key really pays or is refused.
//   node apps/web/e2e/owner.e2e.mjs <report.json>     Env: GATE_*
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import {
  agentAccountAbi,
  dummySessionSignature,
  encodeExecute,
  encodeSessionCallData,
  ENTRYPOINT_V07,
  sessionKeyValidatorAbi,
  signSessionUserOp,
  spendGuardHookAbi,
} from "@agentrail/sdk";
import { chromium } from "playwright-core";
import {
  createPublicClient,
  createWalletClient,
  encodeFunctionData,
  erc20Abi,
  getAbiItem,
  getAddress,
  http,
  parseAbi,
  parseEther,
  toFunctionSelector,
} from "viem";
import { entryPoint07Abi, formatUserOperationRequest } from "viem/account-abstraction";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { anvil } from "viem/chains";

const env = (k) => process.env[k] ?? "";
const base = "http://localhost:13003";
const report = process.argv[2] ?? "console-owner.json";
const shots = join(dirname(report), "console-shots");
mkdirSync(shots, { recursive: true });
const { source: axeSource } = createRequire(import.meta.url)("axe-core");
const dep = JSON.parse(readFileSync(env("GATE_DEPLOYMENT"), "utf8"));
const chain = createPublicClient({ chain: anvil, transport: http(env("GATE_RPC")), cacheTime: 0 });
const funder = createWalletClient({
  chain: anvil,
  transport: http(env("GATE_RPC")),
  account: privateKeyToAccount(env("GATE_FUNDER_KEY")),
});
const steps = [];
function check(name, ok, detail) {
  steps.push({ name, ok, detail });
  console.log(`${name.padEnd(46)} ${ok ? "ok  " : "FAIL"} ${detail}`);
}

// ---------------------------------------------------------------- the agent (holds only the granted session key)
const agent = privateKeyToAccount(generatePrivateKey());
const shop = privateKeyToAccount(generatePrivateKey()).address;
const shop2 = privateKeyToAccount(generatePrivateKey()).address;
let account;

async function rpc(url, method, params) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
  });
  const { result, error } = await res.json();
  if (error) throw new Error(error.message);
  return result;
}

const transfer = (to, amount) => ({
  to: dep.token,
  data: encodeFunctionData({ abi: erc20Abi, functionName: "transfer", args: [to, amount] }),
});
async function agentPays(to, amount) {
  const before = await balance(to);
  const why = await agentSends([transfer(to, amount)]);
  return { paid: why === "included" && (await balance(to)) - before === amount, why };
}

/** Funds and creates a job in one operation, like the compute buyer, with a quote nobody signed: once the key may buy
 *  jobs, only the marketplace itself is left to refuse it ("reverted"). Real purchases: `make e2e-compute`. */
const createJobAbi = parseAbi([
  "struct Quote { address provider; address buyer; bytes32 modelId; bytes32 inputHash; uint128 price; uint48 deadline; uint48 expiry; uint256 nonce; }",
  "function createJob(Quote quote, bytes signature)",
]);
function agentBuysJob() {
  const zero = `0x${"00".repeat(32)}`;
  const quote = {
    provider: shop,
    buyer: account,
    modelId: zero,
    inputHash: zero,
    price: 1_000n,
    deadline: 0,
    expiry: 0,
    nonce: 1n,
  };
  const data = encodeFunctionData({ abi: createJobAbi, functionName: "createJob", args: [quote, "0x"] });
  return agentSends([transfer(dep.marketplace, 1_000n), { to: dep.marketplace, data }]);
}

/** The agent acts with its key. The account pays gas, so nothing but bundler and contracts can refuse. */
async function agentSends(calls) {
  const [nonce, block] = await Promise.all([
    chain.readContract({
      address: ENTRYPOINT_V07,
      abi: entryPoint07Abi,
      functionName: "getNonce",
      args: [account, 0n],
    }),
    chain.getBlock(),
  ]);
  const op = {
    sender: account,
    nonce,
    callData: encodeSessionCallData(calls),
    callGasLimit: 400_000n,
    verificationGasLimit: 800_000n,
    preVerificationGas: 100_000n,
    maxFeePerGas: (block.baseFeePerGas ?? 0n) * 2n + 10n ** 9n,
    maxPriorityFeePerGas: 10n ** 9n,
    signature: dummySessionSignature(dep.sessionValidator, agent.address),
  };
  op.signature = await signSessionUserOp({
    op,
    chainId: 31337,
    sessionValidator: dep.sessionValidator,
    sessionKey: agent,
  });
  let hash;
  try {
    hash = await rpc(env("GATE_BUNDLER"), "eth_sendUserOperation", [
      formatUserOperationRequest(op),
      ENTRYPOINT_V07,
    ]);
  } catch (e) {
    return e.message.slice(0, 90);
  }
  for (let i = 0; i < 60; i++) {
    const r = await rpc(env("GATE_BUNDLER"), "eth_getUserOperationReceipt", [hash]);
    if (r) return r.success ? "included" : "reverted";
    await new Promise((x) => setTimeout(x, 250));
  }
  return "no receipt in 15 s";
}

// ---------------------------------------------------------------- contract reads
const read = (address, abi, functionName, args) => chain.readContract({ address, abi, functionName, args });
const balance = (a) => read(dep.token, erc20Abi, "balanceOf", [a]);
const paused = () => read(account, agentAccountAbi, "isPaused", []);
const cap = async () => {
  const r = await read(dep.spendGuardHook, spendGuardHookAbi, "capOf", [account, dep.token]);
  return BigInt(typeof r === "bigint" ? r : (r.cap ?? r[0]));
};
const session = () =>
  read(dep.sessionValidator, sessionKeyValidatorAbi, "sessionOf", [account, agent.address]);
const canPay = (to) =>
  read(dep.sessionValidator, sessionKeyValidatorAbi, "isRecipientAllowed", [account, agent.address, to]);

// ---------------------------------------------------------------- browser
const browser = await chromium.launch({ headless: true });
const errors = [];
let expectErrors = false;

async function person() {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: "dark" });
  const page = await context.newPage();
  page.on("console", (m) => m.type() === "error" && !expectErrors && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(String(e)));
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  const { authenticatorId } = await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  return { context, page, cdp, authenticatorId };
}

const review = async (page) => (await page.locator("dialog[open]").textContent()) ?? "";

/** Signs the open review. Returns the confirmed transaction, or the error code shown. */
async function sign(page) {
  await page.getByTestId("action-sign").click();
  const end = page.locator("[data-testid=action-tx], [data-testid=action-error]");
  await end.first().waitFor({ timeout: 40_000 });
  const error = page.getByTestId("action-error");
  const out =
    (await error.count()) === 1
      ? { error: await error.getAttribute("data-code") }
      : {
          tx: await page.getByTestId("action-tx").getAttribute("data-tx"),
          sponsored: await page.getByTestId("gas-payer").getAttribute("data-sponsored"),
        };
  return out;
}
const close = (page) => page.getByTestId("action-close").click();

const audited = [];
async function audit(page, name) {
  await page.evaluate(axeSource);
  const r = await page.evaluate(() => globalThis.axe.run(document, { resultTypes: ["violations"] }));
  const over = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  audited.push({ name, found: r.violations.map((v) => `${v.id} (${v.nodes[0]?.target.join(" ")})`), over });
  await page.screenshot({ path: join(shots, `${name}.png`) });
}
/** Both themes and phone width, on the page as it is now. */
async function auditAll(page, name) {
  for (const scheme of ["dark", "light"])
    for (const width of [1280, 375]) {
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.setViewportSize({ width, height: 900 });
      await audit(page, `${name}-${scheme}-${width}`);
    }
  await page.emulateMedia({ colorScheme: "dark" });
  await page.setViewportSize({ width: 1280, height: 900 });
}

let failed = false;
try {
  const { page, cdp, authenticatorId } = await person();

  // 1) onboarding: passkey, account with a cap, agent key; the account never holds ETH
  await page.goto(`${base}/start`);
  await page.getByTestId("start-passkey").click();
  const fresh = page.getByTestId("new-account");
  await fresh.waitFor();
  account = getAddress(await fresh.getAttribute("data-account"));
  check(
    "passkey_gives_a_counterfactual_account",
    (await fresh.getAttribute("data-deployed")) === "false" &&
      (await chain.getCode({ address: account })) === undefined,
    account,
  );
  await page.getByLabel("Most in 24 hours").fill("0");
  await page.getByTestId("create-account").click();
  const invalid = await page.getByText("Enter an amount above zero").count();
  await page.getByLabel("Most in 24 hours").fill("5");
  await page.getByTestId("create-account").click();
  let text = await review(page);
  let r = await sign(page);
  check(
    "account_created_with_cap_and_no_eth",
    invalid === 1 &&
      text.includes(account) &&
      text.includes("5.00 USDC") &&
      r.sponsored === "true" &&
      (await cap()) === 5_000_000n &&
      (await chain.getBalance({ address: account })) === 0n,
    `cap ${await cap()}, tx ${r.tx ?? r.error}`,
  );
  await close(page);

  await page.reload(); // progress is read back, not remembered
  await page.locator("[data-testid=step-2][data-done=true]").waitFor();
  const form = page.getByTestId("grant-form");
  await form.waitFor();
  await auditAll(page, "start");
  await page.getByTestId("review-grant").click();
  const blank = await form.locator("[aria-invalid=true]").count();
  await form.locator("[name=signer]").fill(agent.address);
  await form.locator("[name=perPayment]").fill("1");
  await form.locator("[name=daily]").fill("3");
  await form.locator("[name=count]").fill("6");
  await form.locator("[name=recipients]").fill(shop);
  const limit = (await page.getByTestId("x402-limit").textContent()) ?? "";
  await page.getByTestId("review-grant").click();
  text = await review(page);
  await audit(page, "review-grant");
  r = await sign(page);
  let s = await session();
  const config = s.config ?? s;
  check(
    "agent_key_granted_as_reviewed",
    blank === 2 &&
      limit.includes("Up to 0.50 USDC each, 6 a day (UTC): 3.00 USDC a day on top") &&
      text.includes("not counted by the account-wide cap") &&
      [agent.address, shop, "1.00 USDC", "3.00 USDC"].every((v) => text.includes(v)) &&
      config.maxPerTx === 1_000_000n &&
      config.dailyLimit === 3_000_000n &&
      Number(config.maxTxPerDay) === 6 &&
      config.allow1271 === true &&
      (await canPay(shop)) &&
      !(await canPay(shop2)),
    `tx ${r.tx ?? r.error}; one x402 payment at most 0.50`,
  );
  await close(page);
  await page.locator("[data-testid=step-3][data-done=true]").waitFor();

  // 2) the agent spends within it, and only within it
  execFileSync(env("GATE_CONSOLE_SH"), ["fund", account]);
  await funder.writeContract({
    address: ENTRYPOINT_V07,
    abi: entryPoint07Abi,
    functionName: "depositTo",
    args: [account],
    value: parseEther("0.1"),
  });
  await chain.waitForTransactionReceipt({
    hash: await funder.writeContract({
      address: ENTRYPOINT_V07,
      abi: entryPoint07Abi,
      functionName: "depositTo",
      args: [account],
      value: 1n,
    }),
  });
  const ok = await agentPays(shop, 1_000_000n);
  const over = await agentPays(shop, 1_000_001n);
  const stranger = await agentPays(shop2, 1_000n);
  check(
    "agent_pays_only_within_its_key",
    ok.paid && !over.paid && !stranger.paid,
    `1.00 to the shop: ${ok.why}; 1.000001: ${over.why}; other payee: ${stranger.why}`,
  );

  // 3) policy editor: the cap, then the key
  const policy = `${base}/accounts/${account}/policy`;
  await page.goto(policy);
  const key = page.locator(`[data-testid=key][data-signer="${agent.address}" i]`);
  await key.getByTestId("can-pay").waitFor({ timeout: 20_000 });
  const payees = (await key.getByTestId("can-pay").textContent()) ?? "";
  await auditAll(page, "policy");
  await page.locator("[name=cap]").fill("4.5");
  await page.getByTestId("save-cap").click();
  text = await review(page);
  r = await sign(page);
  await close(page);
  await page.waitForFunction(() => document.querySelector("[name=cap]")?.value === "4.5", null, {
    timeout: 15_000,
  });
  check(
    "cap_changed_and_shown",
    payees.trim() === getAddress(shop) && text.includes("4.50 USDC") && (await cap()) === 4_500_000n,
    `cap ${await cap()}; payees read back: ${payees}`,
  );

  await key.getByTestId("edit-key").click();
  const locked = await form.locator("[name=signer]").getAttribute("readonly");
  await form
    .locator("[name=recipients]")
    .fill(`${await form.locator("[name=recipients]").inputValue()}\n${shop2}`);
  await form.locator("[name=daily]").fill("2");
  const jobBefore = await agentBuysJob();
  await form.locator("[name=compute]").check();
  await page.getByTestId("review-grant").click();
  text = await review(page);
  r = await sign(page);
  await close(page);
  s = await session();
  const second = await agentPays(shop2, 1_000n);
  const edited = {
    signerLocked: locked !== null,
    warned: text.includes("budget starts over"),
    newLimit: (s.config ?? s).dailyLimit === 2_000_000n,
    oldPayeeKept: await canPay(shop),
    newPayeePaid: second.paid,
  };
  check(
    "key_edited",
    Object.values(edited).every(Boolean),
    `tx ${r.tx ?? r.error}; ${JSON.stringify(edited)}`,
  );

  const mayCreate = () =>
    read(dep.sessionValidator, sessionKeyValidatorAbi, "isCallAllowed", [
      account,
      agent.address,
      dep.marketplace,
      toFunctionSelector(getAbiItem({ abi: createJobAbi, name: "createJob" })),
    ]);
  await page.waitForFunction(
    () => document.querySelector("[data-testid=can-buy-compute]")?.textContent === "Yes",
    null,
    { timeout: 20_000 },
  );
  const jobAfter = await agentBuysJob();
  const allowed = (await canPay(dep.marketplace)) && (await mayCreate());
  // editing again starts from the box, not from a payee, and unticking it takes both halves away
  await key.getByTestId("edit-key").click();
  const kept = {
    box: await form.locator("[name=compute]").isChecked(),
    payees: await form.locator("[name=recipients]").inputValue(),
  };
  await form.locator("[name=compute]").uncheck();
  await page.getByTestId("review-grant").click();
  const off = await sign(page);
  await close(page);
  check(
    "compute_jobs_allowed_only_while_ticked",
    text.includes(`Yes, on the marketplace ${getAddress(dep.marketplace)}`) &&
      !["reverted", "included"].includes(jobBefore) &&
      jobAfter === "reverted" &&
      allowed &&
      kept.box &&
      !kept.payees.toLowerCase().includes(dep.marketplace.toLowerCase()) &&
      off.tx !== undefined &&
      !(await canPay(dep.marketplace)) &&
      !(await mayCreate()),
    `before: ${jobBefore}; ticked: ${jobAfter} by the marketplace (unsigned quote); unticked: tx ${off.tx ?? off.error}`,
  );

  // 4) kill switch from the keyboard
  await page.goto(`${base}/accounts/${account}`);
  await page.getByTestId("kill-switch").waitFor();
  await page.keyboard.press("Control+k");
  await page.getByTestId("palette-input").fill("pause");
  await audit(page, "palette");
  await page.keyboard.press("Enter");
  text = await review(page);
  const unsigned = await paused();
  r = await sign(page);
  await close(page);
  await page.locator("[data-testid=kill-switch][data-paused=true]").waitFor({ timeout: 15_000 });
  await page.getByTestId("paused-banner").waitFor({ timeout: 15_000 });
  const whilePaused = await agentPays(shop, 1_000n);
  check(
    "kill_switch_stops_the_agent",
    !unsigned && text.includes("Agent keys stop working") && (await paused()) && !whilePaused.paid,
    `tx ${r.tx ?? r.error}; agent: ${whilePaused.why}`,
  );

  await page.keyboard.press("Control+k"); // the same command again, on the page it already led to
  await page.getByTestId("palette-input").fill("pause");
  await page.keyboard.press("Enter");
  const again = await review(page);
  await close(page);
  check(
    "palette_command_works_twice",
    again.includes("Unpause account") && (await paused()),
    "review opened",
  );

  // 5) nothing changes without the owner's signature
  expectErrors = true; // refused requests are the point
  await cdp.send("WebAuthn.setUserVerified", { authenticatorId, isUserVerified: false });
  await page.getByTestId("kill-switch").click();
  const cancelled = await sign(page);
  await cdp.send("WebAuthn.setUserVerified", { authenticatorId, isUserVerified: true });
  await close(page);
  check(
    "unverified_prompt_changes_nothing",
    cancelled.error === "owner_cancelled" && (await paused()),
    `error ${cancelled.error}`,
  );

  const thief = await person();
  await thief.page.goto(`${base}/start`);
  await thief.page.getByTestId("start-passkey").click();
  await thief.page.getByTestId("new-account").waitFor();
  await thief.page.goto(`${base}/accounts/${account}`);
  await thief.page.getByTestId("kill-switch").click();
  const stolen = await sign(thief.page);
  await thief.context.close();
  check(
    "another_passkey_is_refused",
    stolen.error === "not_owner" && (await paused()),
    `error ${stolen.error}, still paused`,
  );

  // a server (or anything between) that swaps the operation: the page must not ask the passkey
  let sends = 0;
  await page.route("**/api/ops/send", (route) => {
    sends += 1;
    return route.continue();
  });
  const swapped = [];
  for (const change of [
    (b) => ({ ...b, op: { ...b.op, callData: encodeExecute([{ to: shop2, data: "0x" }]) } }),
    (b) => ({ ...b, op: { ...b.op, sender: shop2 } }),
    (b) => ({ ...b, chainId: 84532 }),
  ]) {
    await page.route("**/api/ops/prepare", async (route) => {
      const res = await route.fetch();
      await route.fulfill({ response: res, json: change(await res.json()) });
    });
    await page.getByTestId("kill-switch").click();
    swapped.push((await sign(page)).error);
    await close(page);
    await page.unroute("**/api/ops/prepare");
  }
  await page.unroute("**/api/ops/send");
  check(
    "swapped_operation_is_never_signed",
    swapped.join() === "op_changed,op_changed,wrong_chain" && sends === 0 && (await paused()),
    `${swapped.join(", ")}; ${sends} sent`,
  );

  // 6) the console's server relays only owner changes
  const post = async (path, body, headers = {}) => {
    const res = await fetch(base + path, {
      method: "POST",
      headers: { "content-type": "application/json", origin: base, ...headers },
      body: JSON.stringify(body),
    });
    return `${res.status} ${(await res.json()).error ?? ""}`.trim();
  };
  const spend = encodeExecute([{ to: dep.token, data: "0x" }]);
  const wire = (callData) => ({
    sender: account,
    nonce: "0x0",
    callData,
    callGasLimit: "0x1",
    verificationGasLimit: "0x1",
    preVerificationGas: "0x1",
    maxFeePerGas: "0x1",
    maxPriorityFeePerGas: "0x1",
    signature: "0x",
  });
  const refused = [
    await post("/api/ops/prepare", { sender: account, callData: spend, factoryData: null }),
    await post("/api/ops/send", wire(spend)),
    await post("/api/ops/prepare", { sender: "0x12" }),
    await post("/api/ops/send", wire(spend), { origin: "http://evil.example" }),
  ];
  check(
    "server_relays_only_owner_changes",
    refused[0] === "400 change_not_allowed" &&
      refused[1] === "400 change_not_allowed" &&
      refused[2] === "400 bad_operation" &&
      refused[3].startsWith("403"),
    refused.join("; "),
  );

  // 7) services down. Another origin: no stored passkey either, like a second device with a synced one
  await page.goto(`http://localhost:13005/accounts/${account}`);
  await page.getByTestId("kill-switch").click();
  const noBundler = await sign(page);
  await page.goto(`http://localhost:13004/accounts/${account}`);
  await page.getByTestId("kill-switch").click();
  r = await sign(page);
  check(
    "sponsor_down_account_pays_bundler_down_is_said",
    noBundler.error === "bundler_unreachable" && r.sponsored === "false" && !(await paused()),
    `bundler down: ${noBundler.error}; sponsor down: unpaused, gas from the account, tx ${r.tx ?? r.error}`,
  );
  const back = await agentPays(shop, 1_000n);
  check("agent_works_again_after_unpause", back.paid, back.why);

  // 8) revoke
  await page.goto(policy);
  await key.getByTestId("revoke-key").waitFor({ timeout: 20_000 });
  await key.getByTestId("revoke-key").click();
  r = await sign(page);
  await close(page);
  await key.waitFor({ state: "detached", timeout: 15_000 });
  const revoked = await agentPays(shop, 1_000n);
  check("revoked_key_is_dead", !revoked.paid && !(await paused()), `tx ${r.tx ?? r.error}; ${revoked.why}`);

  // 9) the kill switch does not need the index
  process.kill(Number(env("GATE_INDEXER_PID")), "SIGKILL");
  await page.goto(`${base}/accounts/${account}`);
  await page.getByTestId("error-state").first().waitFor({ timeout: 20_000 });
  await page.getByTestId("kill-switch").click();
  r = await sign(page);
  check(
    "kill_switch_works_without_the_indexer",
    (await paused()) && r.tx !== undefined,
    `tx ${r.tx ?? r.error}`,
  );

  const bad = audited.filter((a) => a.found.length > 0 || a.over > 0);
  check(
    "axe_finds_nothing_and_nothing_overflows",
    bad.length === 0 && audited.length === 10,
    bad.map((b) => `${b.name}: ${b.found.join(", ")} ${b.over}px`).join("; ") ||
      "onboarding and policy in 2 themes x 2 widths, review dialog, palette",
  );
  check("no_browser_errors", errors.length === 0, errors.slice(0, 3).join(" | ") || "none");
} catch (e) {
  failed = true;
  console.error("console owner gate:", e instanceof Error ? e.stack : e);
  for (const c of browser.contexts())
    for (const p of c.pages())
      await p.screenshot({ path: join(shots, "owner-failure.png") }).catch(() => undefined);
} finally {
  await browser.close();
}
const date = new Date().toISOString();
writeFileSync(
  report,
  JSON.stringify({ phase: "8c", chainId: 31337, date, command: "make e2e-console-owner", steps }, null, 2),
);
console.log(`console-owner: ${steps.filter((x) => x.ok).length}/${steps.length}`);
if (failed || steps.some((x) => !x.ok)) process.exit(1);
