// Phase 8b gate driver (scripts/e2e-console-data.sh): the console's data pages in headless Chromium, compared with
// contract reads made by services/indexer/tests/console_scene.py on a private Anvil fork.
//   node apps/web/e2e/data.e2e.mjs <report.json>     Env: CONSOLE_URL, SCENE_ARGS
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const { source: axeSource } = createRequire(import.meta.url)("axe-core");
const base = process.env.CONSOLE_URL ?? "http://localhost:13002";
const report = process.argv[2] ?? "console-data.json";
const shots = join(dirname(report), "console-shots");
mkdirSync(shots, { recursive: true });
const steps = [];

function check(name, ok, detail) {
  steps.push({ name, ok, detail });
  console.log(`${name.padEnd(44)} ${ok ? "ok  " : "FAIL"} ${detail}`);
}

const here = dirname(fileURLToPath(import.meta.url));
const child = spawn(
  "python",
  [
    join(here, "../../../services/indexer/tests/console_scene.py"),
    ...(process.env.SCENE_ARGS ?? "").split(" "),
  ],
  { stdio: ["pipe", "pipe", "inherit"] },
);
const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
async function scene(cmd) {
  child.stdin.write(`${cmd}\n`);
  const { value, done } = await lines.next();
  if (done) throw new Error(`scene ended during "${cmd}"`);
  return JSON.parse(value);
}

const browser = await chromium.launch({ headless: true });
let failed = false;
const errors = [];
try {
  const s = await scene("setup");
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: "dark" });
  const stranger = `0x${"11".repeat(20)}`; // not an account: its page asks twice and gets 404 each time
  const page = await context.newPage();
  let expectErrors = false; // while the indexer is down, failed requests are the point
  page.on(
    "console",
    (m) =>
      m.type() === "error" &&
      !expectErrors &&
      !m.location().url.includes(stranger) &&
      errors.push(`${m.text()} ${m.location().url}`),
  );
  page.on("pageerror", (e) => errors.push(String(e)));
  const live = page.locator("[data-testid=live-status][data-connection=live]");
  const attrs = (sel, ...names) =>
    page.locator(sel).evaluateAll((els, ns) => els.map((e) => ns.map((n) => e.getAttribute(n))), names);
  const accountPage = `/accounts/${s.account}`;
  const jobPage = (id) => `/jobs/${s.marketplace}/${id}`;
  const money = (units) => (Number(units) / 1e6).toFixed(2); // whole cents in this scene

  // 1) overview = the index's newest events
  await page.goto(base);
  await live.waitFor();
  await page.getByTestId("event").first().waitFor();
  const api = (await (await fetch(`${base}/api/index/events?limit=50`)).json()).events.map((e) => [
    String(e.seq),
    e.tx,
  ]);
  const shown = await attrs("[data-testid=event]", "data-seq", "data-tx");
  check(
    "overview_shows_the_newest_events",
    api.length === 50 && JSON.stringify(api) === JSON.stringify(shown),
    `${shown.length} rows, newest seq ${shown[0]?.[0]}`,
  );

  // 2) account page = contract reads
  const accountMatches = async () => {
    const t = await scene("truth");
    const got = {
      balance: await page.getByTestId("balance").first().getAttribute("data-units"),
      rails: (await attrs("[data-testid=policy-rail]", "data-spent")).flat(),
      paused: (await page.getByTestId("paused-banner").count()) === 1,
      session: (await attrs("[data-testid=session-state]", "data-state")).flat(),
    };
    const want = {
      balance: t.balance,
      rails: [t.capSpent, t.sessionSpent],
      paused: t.paused,
      session: [t.paused ? "suspended" : "active"],
    };
    return { ok: JSON.stringify(got) === JSON.stringify(want), got, t };
  };
  const until = async (probe, ms = 15_000) => {
    const end = Date.now() + ms;
    let last = await probe();
    while (!last.ok && Date.now() < end) {
      await page.waitForTimeout(250);
      last = await probe();
    }
    return last;
  };
  await page.goto(base + accountPage);
  await page.getByTestId("balance").first().waitFor();
  let a = await until(accountMatches);
  const text = (await page.getByTestId("policy-rail").first().textContent()) ?? "";
  check(
    "account_page_equals_contracts",
    a.ok && a.t.capSpent === String(s.price) && text.includes(`${money(s.price)} of 1.00`),
    `balance ${a.got.balance}, cap and session spent ${a.got.rails.join(", ")}; "${text}"`,
  );

  // 3) an agent spends: the open page follows without a reload
  await scene("agent_buy");
  a = await until(accountMatches);
  check(
    "spending_updates_without_reload",
    a.ok && a.t.capSpent === String(2 * s.price) && a.t.sessionSpent === a.t.capSpent,
    `cap and session spent ${a.got.rails.join(", ")}`,
  );

  // 4) kill switch
  await scene("pause");
  await page.getByTestId("paused-banner").waitFor({ timeout: 15_000 });
  a = await until(accountMatches);
  check("kill_switch_shows_without_reload", a.ok && a.got.paused, `session ${a.got.session.join()}`);
  await page.screenshot({ path: join(shots, "account-paused.png"), fullPage: true });
  await scene("unpause");
  a = await until(accountMatches);
  check("unpause_shows_without_reload", a.ok && !a.got.paused, `session ${a.got.session.join()}`);

  await page.goto(`${base}/accounts/${stranger}`);
  // the activity list has an empty state too and may load first: wait for the notice, not for the first one
  const explained = await until(async () => {
    const got = (await page.getByTestId("empty").allTextContents()).join(" | ");
    return { ok: got.includes("isn't an AgentRail account"), got };
  });
  check("unknown_address_is_explained", explained.ok, `"${explained.got}"`);

  // 5) jobs list and each status = contracts
  await page.goto(`${base}/jobs`);
  await page.locator("[data-job]").first().waitFor();
  const t = await scene("truth");
  const listed = await page
    .locator("tr[data-job]")
    .evaluateAll(
      (rows, market) =>
        rows
          .filter((r) => r.querySelector("a").getAttribute("href").toLowerCase().includes(market))
          .map((r) => [r.getAttribute("data-job"), r.getAttribute("data-status")]),
      s.marketplace.toLowerCase(),
    );
  check(
    "jobs_equal_contracts",
    JSON.stringify(Object.fromEntries(listed)) === JSON.stringify(t.jobs),
    `${listed.length} jobs of ${Object.keys(t.jobs).length}, statuses ${[...new Set(listed.map((l) => l[1]))].sort().join(", ")}`,
  );
  await page.getByTestId("job-status").selectOption("slashed");
  await page.waitForFunction(() => {
    const rows = [...document.querySelectorAll("tr[data-job]")];
    return rows.length > 0 && rows.every((r) => r.dataset.status === "slashed");
  });
  check(
    "jobs_filter_by_status",
    (await page.locator(`tr[data-job="${s.jobs.slashed}"]`).count()) >= 1,
    `${await page.locator("tr[data-job]").count()} slashed`,
  );
  const rails = {};
  for (const [status, id] of Object.entries(s.jobs)) {
    await page.goto(base + jobPage(id));
    const state = page.getByTestId("job-state");
    await state.waitFor();
    rails[status] =
      (await state.getAttribute("data-state")) === status
        ? (await attrs("[data-testid=step-rail] li", "data-state")).flat().join(" ")
        : "wrong status";
  }
  const wantRails = {
    created: "done current",
    submitted: "done done current",
    challenged: "done done done current",
    finalized: "done done done",
    reclaimed: "done failed",
    slashed: "done done done failed",
  };
  check(
    "job_steps_show_what_happened",
    JSON.stringify(rails) === JSON.stringify(wantRails),
    JSON.stringify(rails),
  );

  await page.goto(`${base}/providers`);
  const row = page.locator(`tr[data-provider="${t.provider}" i]`).first();
  await row.waitFor();
  const slashed = await row.getAttribute("data-slashed");
  check(
    "provider_record_equals_contracts",
    slashed === "1",
    `slashed ${slashed}, active ${t.providerActive}`,
  );

  // 6) a new job arrives in the live feed; then a real reorg takes a payment back
  await page.goto(base);
  await live.waitFor();
  const { job } = await scene("buy");
  await page
    .locator(`[data-testid=event][data-event="ComputeMarketplace.JobCreated"] a[href$="/${job}"]`)
    .waitFor({ timeout: 15_000 });
  check("new_event_appears_live", true, `job ${job}`);
  const { tx } = await scene("finalize");
  const finalized = page.locator(
    `[data-testid=event][data-event="ComputeMarketplace.JobFinalized"][data-tx="${tx}"]`,
  );
  await finalized.waitFor({ timeout: 15_000 });
  const detail = await context.newPage();
  await detail.goto(base + jobPage(s.jobs.submitted));
  await detail.locator("[data-testid=job-state][data-state=finalized]").waitFor();
  await scene("reorg");
  await finalized.waitFor({ state: "detached", timeout: 15_000 });
  await detail.locator("[data-testid=job-state][data-state=submitted]").waitFor({ timeout: 15_000 });
  const note = await page.getByTestId("rollback").textContent();
  const afterReorg = (await scene("truth")).jobs[s.jobs.submitted];
  check(
    "reorg_takes_back_what_it_removed",
    afterReorg === "submitted" && (note ?? "").includes("replaced recent blocks"),
    `contract ${afterReorg}; feed row removed, job page back to submitted, "${note}"`,
  );
  await detail.close();

  // 7) indexer down: said so, never shown as empty; then back without a reload
  expectErrors = true;
  await scene("kill_indexer");
  await page.locator("[data-testid=live-status]:not([data-connection=live])").waitFor({ timeout: 15_000 });
  const other = await context.newPage();
  await other.goto(`${base}/jobs`);
  await other.getByTestId("error-state").first().waitFor({ timeout: 15_000 });
  const code = await other.getByTestId("error-state").first().getAttribute("data-code");
  const empty = await other.getByTestId("empty").count();
  await scene("start_indexer");
  await live.waitFor({ timeout: 40_000 });
  await other.locator("tr[data-job]").first().waitFor({ timeout: 40_000 });
  check(
    "indexer_outage_is_shown_and_recovers",
    code === "indexer_unreachable" && empty === 0,
    `error ${code}, shown as empty: ${empty > 0}, live again without a reload`,
  );
  await other.goto(`${base}/payments`);
  await other.getByTestId("error-state").waitFor();
  const pay = await other.getByTestId("error-state").getAttribute("data-code");
  check(
    "missing_facilitator_is_an_error_not_empty",
    pay === "facilitator_unreachable" && (await other.getByTestId("empty").count()) === 0,
    `${pay}`,
  );
  await other.close();
  expectErrors = false;

  // 8) console routes
  const code_ = async (path, headers = {}) => (await fetch(base + path, { headers })).status;
  const cross = { "sec-fetch-site": "cross-site" };
  const got = [
    await code_("/api/index/jobs", cross),
    await code_("/api/stream", cross),
    await code_(`/api/accounts/${s.account}`, cross),
    await code_("/api/payments", cross),
    await code_("/api/index/%2e%2e/metrics"),
    await code_("/api/index/metrics"),
    await code_("/api/stream?after=1%26x"),
    await code_("/api/accounts/0x12"),
    await code_(`/api/accounts/0x${"11".repeat(20)}`),
  ];
  check(
    "routes_refuse_what_they_should",
    got.join() === "403,403,403,403,404,404,400,400,404",
    `cross-site 4x, other indexer paths 2x, bad query, bad address, unknown account: ${got.join(" ")}`,
  );

  // more tabs than the browser has connections per host (6): hidden ones must let go of their stream
  const many = await browser.newContext();
  await many.addInitScript(() => {
    let state = "visible"; // headless tabs always say "visible"
    Object.defineProperty(document, "visibilityState", { get: () => state });
    globalThis.setVisibility = (v) => {
      state = v;
      document.dispatchEvent(new Event("visibilitychange"));
    };
  });
  const tabs = [];
  const tabLive = (p) =>
    p.locator("[data-testid=live-status][data-connection=live]").waitFor({ timeout: 10_000 });
  for (let i = 0; i < 9; i++) {
    const p = await many.newPage();
    await p.goto(`${base}/jobs`, { timeout: 10_000 });
    await tabLive(p);
    await p.evaluate(() => globalThis.setVisibility("hidden"));
    tabs.push(p);
  }
  const bought = (await scene("buy")).job;
  await tabs[0].evaluate(() => globalThis.setVisibility("visible"));
  await tabLive(tabs[0]);
  await tabs[0].locator(`tr[data-job="${bought}"]`).first().waitFor({ timeout: 10_000 });
  check("nine_tabs_work", true, `tab 1 live again and shows job ${bought}, bought while it was hidden`);
  await many.close();

  // 9) accessibility and layout on every page
  const pages = {
    overview: "/",
    accounts: "/accounts",
    account: accountPage,
    jobs: "/jobs",
    job: jobPage(s.jobs.slashed),
    providers: "/providers",
    owner: "/owner",
    "design-system": "/design-system",
  };
  const found = [];
  const wide = [];
  for (const scheme of ["dark", "light"]) {
    for (const width of [1280, 375]) {
      const c = await browser.newContext({
        viewport: { width, height: 900 },
        colorScheme: scheme,
        reducedMotion: "reduce",
      });
      const audit = async ([name, path]) => {
        const p = await c.newPage();
        await p.goto(base + path);
        await p.locator("[data-testid=live-status][data-connection=live]").waitFor();
        // the design system shows a loading state on purpose; elsewhere, wait for the data and the token symbols
        await p.waitForFunction(
          (all) =>
            (all || document.querySelector("[data-testid=loading]") === null) &&
            ![...document.querySelectorAll("span")].some((e) => e.textContent === "…"),
          name === "design-system",
        );
        await p.evaluate(axeSource);
        const res = await p.evaluate(() => globalThis.axe.run(document, { resultTypes: ["violations"] }));
        for (const v of res.violations)
          found.push(`${name}/${scheme}/${width}: ${v.id} (${v.nodes[0]?.target.join(" ")})`);
        const over = await p.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        if (over > 0) wide.push(`${name}/${width}: ${over}px`);
        await p.screenshot({ path: join(shots, `${name}-${scheme}-${width}.png`) });
        await p.close();
      };
      // visible tabs keep their streams, so stay below the 6 connections per host
      const all = Object.entries(pages);
      for (let i = 0; i < all.length; i += 4) await Promise.all(all.slice(i, i + 4).map(audit));
      await c.close();
    }
  }
  check(
    "axe_finds_nothing",
    found.length === 0,
    found.slice(0, 6).join("; ") || "8 pages x 2 themes x 2 widths",
  );
  check("no_page_scrolls_sideways", wide.length === 0, wide.join("; ") || "1280 and 375 px");

  // 10) theme choice survives a reload, before React runs
  await page.getByTestId("theme").selectOption("light");
  await page.reload({ waitUntil: "commit" });
  await page.waitForFunction(() => document.body !== null);
  const theme = await page.evaluate(() => document.documentElement.dataset.theme);
  await live.waitFor();
  check(
    "theme_is_remembered",
    theme === "light" && (await page.getByTestId("theme").inputValue()) === "light",
    `${theme}`,
  );
  check("no_browser_errors", errors.length === 0, errors.slice(0, 3).join(" | ") || "none");
} catch (e) {
  failed = true;
  console.error("console data gate:", e instanceof Error ? e.stack : e);
} finally {
  child.stdin.end();
  await browser.close();
}
const date = new Date().toISOString();
writeFileSync(
  report,
  JSON.stringify({ phase: "8b", chainId: 31337, date, command: "make e2e-console-data", steps }, null, 2),
);
console.log(`console-data: ${steps.filter((x) => x.ok).length}/${steps.length}`);
if (failed || steps.some((x) => !x.ok)) process.exit(1);
