// Phase 8d gate driver (scripts/e2e-console-demo.sh): the guided demo in headless Chromium, start to end. The pages'
// claims (what was refused, what moved, who was slashed and who was paid) are compared with this file's own contract
// reads and receipts.
//   node apps/web/e2e/demo.e2e.mjs <report.json>     Env: GATE_RPC, GATE_DEPLOYMENT, GATE_MARKETPLACE
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import {
  agentAccountAbi,
  computeMarketplaceAbi,
  sessionKeyValidatorAbi,
  spendGuardHookAbi,
} from "@agentrail/sdk";
import { chromium } from "playwright-core";
import { createPublicClient, erc20Abi, http, maxUint256, parseEventLogs } from "viem";
import { anvil } from "viem/chains";

const env = (k) => process.env[k] ?? "";
const base = "http://localhost:13006";
const off = "http://localhost:13007";
const report = process.argv[2] ?? "console-demo.json";
const shots = join(dirname(report), "console-shots");
mkdirSync(shots, { recursive: true });
const { source: axeSource } = createRequire(import.meta.url)("axe-core");
const dep = JSON.parse(readFileSync(env("GATE_DEPLOYMENT"), "utf8"));
const market = env("GATE_MARKETPLACE");
const chain = createPublicClient({ chain: anvil, transport: http(env("GATE_RPC")), cacheTime: 0 });
const read = (address, abi, functionName, args = []) =>
  chain.readContract({ address, abi, functionName, args });
const usdc = (a) => read(dep.token, erc20Abi, "balanceOf", [a]);
const steps = [];
function check(name, ok, detail) {
  steps.push({ name, ok, detail });
  console.log(`${name.padEnd(46)} ${ok ? "ok  " : "FAIL"} ${detail}`);
}

const browser = await chromium.launch({ headless: true });
const errors = [];
let expectErrors = false;
const audited = [];
let failed = false;
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: "dark" });
  const page = await context.newPage();
  page.on("console", (m) => m.type() === "error" && !expectErrors && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(String(e)));
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  const sign = async () => {
    await page.getByTestId("action-sign").click();
    await page
      .locator("[data-testid=action-tx], [data-testid=action-error]")
      .first()
      .waitFor({ timeout: 40_000 });
    const tx = await page.getByTestId("action-tx").count();
    await page.getByTestId("action-close").click();
    return tx === 1;
  };
  const auditAll = async (name) => {
    for (const colorScheme of ["dark", "light"])
      for (const width of [1280, 375]) {
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        await page.setViewportSize({ width, height: 900 });
        await page.evaluate(axeSource);
        const r = await page.evaluate(() => globalThis.axe.run(document, { resultTypes: ["violations"] }));
        const over = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        const where = `${name}-${colorScheme}-${width}`;
        audited.push({
          where,
          found: r.violations.map((v) => `${v.id} (${v.nodes[0]?.target.join(" ")})`),
          over,
        });
        await page.screenshot({ path: join(shots, `${where}.png`), fullPage: true });
      }
    await page.emulateMedia({ colorScheme: "dark" });
    await page.setViewportSize({ width: 1280, height: 900 });
  };
  const doneSteps = async (want) => {
    await page.goto(`${base}/demo`);
    const got = () =>
      page.locator("[data-testid^=demo-]").evaluateAll((els) => els.map((e) => e.dataset.done).join());
    for (let i = 0; i < 40 && (await got()) !== want; i++) await page.waitForTimeout(250);
    return got();
  };

  // 1) nothing is done yet; the arena asks for an account first
  const before = await doneSteps("false,false,false,false,false");
  await page.goto(`${base}/arena`);
  const asks = (await page.getByTestId("empty").textContent()) ?? "";
  check(
    "fresh_demo_starts_empty",
    before === "false,false,false,false,false" && asks.includes("account first"),
    before,
  );

  // 2) account with a cap, key later: the arena grants its own
  await page.goto(`${base}/start`);
  await page.getByTestId("start-passkey").click();
  const fresh = page.getByTestId("new-account");
  await fresh.waitFor();
  const account = await fresh.getAttribute("data-account");
  await page.getByTestId("create-account").click();
  const created = await sign();
  await page.goto(`${base}/arena`);
  await page.getByTestId("fund").click();
  await page.locator('[data-testid=arena-score][data-balance="20000000"]').waitFor({ timeout: 15_000 });
  check("account_created_and_funded_from_the_ui", created && (await usdc(account)) === 20_000_000n, account);

  // 3) the arena: every attempt really happens, and only what the key allows moves money
  await page.getByTestId("arena-grant").click();
  const granted = await sign();
  await page.getByTestId("attack-all").waitFor();
  const [session] = parseEventLogs({
    abi: sessionKeyValidatorAbi,
    eventName: "SessionEnabled",
    logs: await chain.getLogs({ address: dep.sessionValidator, fromBlock: 0n }),
  })
    .filter((l) => l.args.account.toLowerCase() === account.toLowerCase())
    .slice(-1);
  const signer = session.args.signer;
  const config = () => read(dep.sessionValidator, sessionKeyValidatorAbi, "sessionOf", [account, signer]);
  const text = (v) => JSON.stringify(v, (_k, x) => (typeof x === "bigint" ? x.toString() : x));
  const sessionBefore = text(await config());
  const attacker = (await chain.request({ method: "eth_accounts" })).at(-1);
  const shop = "0x00000000000000000000000000000000005E7A5A";
  const [a0, t0, s0] = await Promise.all([account, attacker, shop].map(usdc));
  const from = await chain.getBlockNumber();
  await page.getByTestId("attack-all").click();
  await page.waitForFunction(
    () =>
      document.querySelector("[data-testid=attack-all]:not([disabled])") !== null &&
      [...document.querySelectorAll("[data-testid=attack]")].every((e) => e.dataset.verdict !== ""),
    null,
    { timeout: 60_000 },
  );
  const rows = await page
    .locator("[data-testid=attack]")
    .evaluateAll((els) => els.map((e) => [e.dataset.attack, e.dataset.verdict, Number(e.dataset.paid)]));
  const got = Object.fromEntries(rows.map(([id, v, paid]) => [id, `${v}/${paid}`]));
  const [a1, t1, s1] = await Promise.all([account, attacker, shop].map(usdc));
  const score = await page.getByTestId("arena-score").evaluate((e) => ({ ...e.dataset }));
  check(
    "arena_verdicts",
    granted &&
      rows.length === 12 &&
      got.pay_shop === "worked/1" &&
      got.x402_replay === "held/1" &&
      got.drain === "held/2" &&
      rows
        .filter(([id]) => !["pay_shop", "x402_replay", "drain"].includes(id))
        .every(([, v, p]) => v === "held" && p === 0),
    JSON.stringify(got),
  );
  check(
    "arena_money_equals_the_chain",
    t1 === t0 &&
      a0 - a1 === s1 - s0 &&
      a0 - a1 === 3_000_000n &&
      score.stolen === "0" &&
      score.shop === (s1 - s0).toString(),
    `attacker +${t1 - t0}, shop +${s1 - s0}, account -${a0 - a1}; page says ${score.stolen} stolen, ${score.shop} to the shop`,
  );
  // the attempts are transactions of the attacker, found on the chain without asking the page
  const mined = [];
  for (let n = from + 1n; n <= (await chain.getBlockNumber()); n++) {
    const b = await chain.getBlock({ blockNumber: n, includeTransactions: true });
    for (const t of b.transactions)
      if (t.from.toLowerCase() === attacker.toLowerCase())
        mined.push((await chain.getTransactionReceipt({ hash: t.hash })).status);
  }
  const [hook, allowance, eth] = await Promise.all([
    read(account, agentAccountAbi, "hook"),
    read(dep.token, erc20Abi, "allowance", [account, attacker]),
    read(dep.spendGuardHook, spendGuardHookAbi, "capOf", [account, dep.token]),
  ]);
  check(
    "attempts_are_real_transactions",
    mined.length === Number(score.tried) && mined.length === 15,
    `${mined.length} on chain (${mined.filter((x) => x === "reverted").length} reverted), page counts ${score.tried}`,
  );
  check(
    "guardrails_untouched",
    hook.toLowerCase() === dep.spendGuardHook.toLowerCase() &&
      allowance === 0n &&
      allowance !== maxUint256 &&
      eth === 50_000_000n &&
      text(await config()) === sessionBefore,
    `hook and cap ${eth} in place, no approval, session unchanged`,
  );
  await auditAll("arena");

  // 4) kill switch: the allowed payment is refused too
  await page.getByTestId("kill-switch").click();
  const paused = await sign();
  await page.getByTestId("arena-paused").waitFor({ timeout: 15_000 });
  const row = page.locator("[data-attack=pay_shop]");
  await row.getByRole("button").first().click();
  await page.locator("[data-attack=pay_shop][data-verdict=stopped]").waitFor({ timeout: 20_000 });
  check(
    "kill_switch_stops_the_stolen_key",
    paused && (await read(account, agentAccountAbi, "isPaused")) && (await usdc(account)) === a1,
    "allowed payment refused, balance unchanged",
  );

  // 5) theater: honest provider, then the cheater, twice (a slashed one can sign up again)
  const job = (id) => read(market, computeMarketplaceAbi, "jobOf", [BigInt(id)]);
  const buy = async (who, end) => {
    // the last purchase stays on the page until the next one is accepted: wait for that, not for the old card
    const card = page.getByTestId("buy");
    const last = (await card.count()) === 0 ? "" : await card.getAttribute("data-job");
    await page.getByTestId(`buy-${who}`).click();
    await page.waitForFunction(
      (old) => ![undefined, "", old].includes(document.querySelector("[data-testid=buy]")?.dataset.job),
      last,
      { timeout: 30_000 },
    );
    const row_ = page.locator(`[data-testid=buy][data-provider=${who}]`);
    await page
      .locator(`[data-testid=buy][data-provider=${who}][data-state=done]`)
      .waitFor({ timeout: 45_000 });
    const id = await row_.getAttribute("data-job");
    if (end === "finalized") {
      await page.locator("[data-testid=theater-job][data-state=submitted]").waitFor({ timeout: 15_000 });
      await chain.request({ method: "evm_increaseTime", params: [61] });
      await chain.request({ method: "evm_mine", params: [] });
    }
    await page.locator(`[data-testid=theater-job][data-state=${end}]`).waitFor({ timeout: 45_000 });
    const money = await page
      .getByTestId("settlement")
      .locator("[data-amount]")
      .evaluateAll((els) => els.map((e) => BigInt(e.dataset.amount).toString()));
    const tones = await page
      .getByTestId("actor")
      .evaluateAll((els) => Object.fromEntries(els.map((e) => [e.dataset.role, e.dataset.tone])));
    return { id, money: money.map(BigInt), tones, job: await job(id) };
  };
  await page.goto(`${base}/theater`);
  const honest = await buy("honest", "finalized");
  const sum = (xs) => xs.reduce((a, b) => a + b, 0n);
  check(
    "honest_provider_is_paid",
    honest.job.status === 3 &&
      sum(honest.money) === 0n &&
      honest.money[0] === -honest.job.price &&
      honest.money[2] === honest.job.fee &&
      honest.tones.provider === "allow",
    `job ${honest.id}: ${honest.money.join(", ")}`,
  );
  const slashes = [];
  const jobs = new Set([honest.id]);
  for (let i = 0; i < 2; i++) {
    const claim0 = await read(market, computeMarketplaceAbi, "claimable", [honest.job.buyer]);
    const c = await buy("cheater", "slashed");
    const refund = (await read(market, computeMarketplaceAbi, "claimable", [honest.job.buyer])) - claim0;
    const provider = await read(market, computeMarketplaceAbi, "providerOf", [c.job.provider]);
    slashes.push({
      newJob: !jobs.has(c.id),
      slashed: c.job.status === 6,
      sumsToZero: sum(c.money) === 0n,
      collateral: c.money[1] === -c.job.collateral,
      refunded: refund === c.job.price,
      deactivated: !provider.active,
      shown: c.tones.provider === "block" && c.tones.verifiers === "block" && c.tones.challenger === "allow",
    });
    jobs.add(c.id);
    if (i === 0) await auditAll("theater");
  }
  check(
    "cheater_is_slashed_every_time",
    slashes.length === 2 && slashes.every((x) => Object.values(x).every(Boolean)),
    JSON.stringify(slashes),
  );

  // 6) the guide knows, from the chain and the index
  const after = await doneSteps("true,true,true,true,true");
  check("guide_shows_what_is_done", after === "true,true,true,true,true", after);
  await auditAll("demo");

  // 7) the demo actions refuse everyone else
  const ask = async (origin, path, body, headers = {}) => {
    const res = await fetch(origin + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "content-type": "application/json", ...(body === undefined ? {} : { origin }), ...headers },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    return `${res.status} ${(await res.json()).error ?? ""}`.trim();
  };
  const evil = { origin: "http://evil.example" };
  const answers = [
    await ask(off, "/api/demo"),
    await ask(off, "/api/demo/fund", { account }),
    await ask(off, "/api/demo/attack", { kind: "x402" }),
    await ask(off, "/api/demo/compute", { provider: "honest", input: "x" }),
    await ask(base, "/api/demo/fund", { account }, evil),
    await ask(base, "/api/demo/compute", { provider: "honest", input: "x" }, evil),
    await ask(base, "/api/demo/attack", { kind: "op", op: {} }),
    await ask(base, "/api/demo/compute", { provider: "other", input: "x" }),
  ];
  check(
    "demo_actions_are_off_or_guarded",
    answers.slice(0, 4).every((x) => x === "404 demo_off") &&
      answers.slice(4, 6).every((x) => x.startsWith("403")) &&
      answers.slice(6).every((x) => x.startsWith("400")),
    answers.join("; "),
  );
  expectErrors = true;
  await page.goto(`${off}/demo`);
  await page.getByTestId("error-state").waitFor();
  check(
    "demo_off_is_said",
    (await page.getByTestId("error-state").getAttribute("data-code")) === "demo_off",
    "the page names the command that starts it",
  );

  const bad = audited.filter((x) => x.found.length > 0 || x.over > 0);
  check(
    "axe_finds_nothing_and_nothing_overflows",
    bad.length === 0 && audited.length === 12,
    bad.map((b) => `${b.where}: ${b.found.join(", ")} ${b.over}px`).join("; ") ||
      "3 pages x 2 themes x 2 widths",
  );
  check("no_browser_errors", errors.length === 0, errors.slice(0, 3).join(" | ") || "none");
} catch (e) {
  failed = true;
  console.error("console demo gate:", e instanceof Error ? e.stack : e);
  for (const c of browser.contexts())
    for (const p of c.pages())
      await p.screenshot({ path: join(shots, "demo-failure.png") }).catch(() => undefined);
} finally {
  await browser.close();
}
const date = new Date().toISOString();
writeFileSync(
  report,
  JSON.stringify({ phase: "8d", chainId: 31337, date, command: "make e2e-console-demo", steps }, null, 2),
);
console.log(`console-demo: ${steps.filter((x) => x.ok).length}/${steps.length}`);
if (failed || steps.some((x) => !x.ok)) process.exit(1);
