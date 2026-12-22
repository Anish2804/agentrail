// Console approvals in a real browser (ADR-043), driven by scripts/e2e-console.sh.
// Headless Chromium with a CDP virtual WebAuthn authenticator stands in for the owner's device: the console creates
// a real P-256 passkey on it, and every approval is a real WebAuthn assertion that the account checks via ERC-1271.
//   node apps/web/e2e/console.e2e.mjs <report.json>
// Env: CONSOLE_URL (default http://localhost:13000), CONSOLE_ACCOUNT, CONSOLE_SH (scripts/console.sh).
import { execFileSync, spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { chromium } from "playwright-core";

const base = process.env.CONSOLE_URL ?? "http://localhost:13000";
const account = process.env.CONSOLE_ACCOUNT ?? "";
const consoleSh = process.env.CONSOLE_SH ?? "scripts/console.sh";
const report = process.argv[2] ?? "console-e2e.json";
const steps = [];
const agents = [];

function check(name, ok, detail) {
  steps.push({ name, ok, detail });
  console.log(`${name.padEnd(44)} ${ok ? "ok  " : "FAIL"} ${detail}`);
}

/** Starts `console.sh request`: the agent asks for approval and waits. Resolves with its JSON result. */
function agentRequest() {
  const child = spawn(consoleSh, ["request"], { stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  let err = "";
  child.stdout.on("data", (d) => (out += d));
  child.stderr.on("data", (d) => (err += d));
  const done = new Promise((resolve) => {
    child.on("close", (code) => {
      try {
        resolve({ code, result: JSON.parse(out) });
      } catch {
        resolve({ code, result: null, err: err.slice(-500) });
      }
    });
  });
  agents.push(child);
  return done;
}

const refusals = (r) => (r?.refusals ?? []).map((x) => `${x.by}:${x.reason}`).join(",");

const browser = await chromium.launch({ headless: true });
let failed = false;
try {
  const context = await browser.newContext();
  const page = await context.newPage();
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
  const card = page.getByTestId("approval");

  // 1) the owner creates a passkey in the console; only public values come back
  await page.goto(`${base}/owner?account=${account}`);
  await page.getByTestId("create-passkey").click();
  await page.getByTestId("passkey").waitFor();
  const x = (await page.getByTestId("pk-x").textContent()) ?? "";
  const y = (await page.getByTestId("pk-y").textContent()) ?? "";
  const cred = (await page.getByTestId("pk-cred").textContent()) ?? "";
  const hex32 = /^0x[0-9a-f]{64}$/;
  check(
    "browser_passkey_created",
    hex32.test(x) && hex32.test(y) && /^0x[0-9a-f]+$/.test(cred),
    `x ${x.slice(0, 18)}…`,
  );
  await page.getByTestId("check-owner").click();
  await page.locator("[data-testid=owner-check]:not([data-state=idle])").waitFor();
  const before = await page.getByTestId("owner-check").getAttribute("data-state");
  check("not_owner_before_rotation", before === "not_owner", `owner check: ${before}`);

  // 2) an agent asks; the console shows the payment; this passkey is not the owner yet: the account refuses it
  const first = agentRequest();
  await page.goto(`${base}/approvals`);
  await card.first().waitFor({ timeout: 60_000 });
  const amount = await card.first().getByTestId("amount").textContent();
  const symbol = await card.first().getByTestId("symbol").textContent();
  const url = await card.first().getByTestId("url").textContent();
  check(
    "request_shown_from_chain_and_api",
    amount === "0.001" && symbol === "USDC" && (url ?? "").endsWith("/v1/chain/block"),
    `${amount} ${symbol} for ${url}`,
  );
  const firstId = await card.first().getAttribute("data-request-id");
  await card.first().getByTestId("approve").click();
  const err = card.first().getByTestId("error");
  await err.waitFor({ timeout: 30_000 });
  const errText = (await err.textContent()) ?? "";
  check(
    "foreign_passkey_refused_by_account",
    errText.includes("not the account's owner") && (await card.count()) === 1,
    `"${errText}"; request still pending`,
  );

  // 3) the passkey becomes the owner (local demo: the demo owner signs the rotation), the console confirms it
  execFileSync(consoleSh, ["owner", x, y, cred], { stdio: ["ignore", "ignore", "inherit"] });
  await page.goto(`${base}/owner?account=${account}`);
  await page.getByTestId("check-owner").click();
  await page.locator("[data-testid=owner-check]:not([data-state=idle])").waitFor();
  const after = await page.getByTestId("owner-check").getAttribute("data-state");
  check("browser_passkey_is_owner", after === "owner", `owner check: ${after}`);

  // 4) the owner approves the same request with the passkey: the agent pays
  await page.goto(`${base}/approvals`);
  await page.locator(`[data-testid=approval][data-request-id="${firstId}"]`).waitFor();
  await card.first().getByTestId("approve").click();
  await page.locator("[data-testid=outcome][data-kind=approved]").waitFor({ timeout: 30_000 });
  const a = await first;
  const tx = a.result?.payments?.[0] ?? "";
  check(
    "owner_approves_with_browser_passkey",
    a.result?.spent === 1000 && /^0x[0-9a-f]{64}$/.test(tx),
    `agent spent ${a.result?.spent}, tx ${tx}`,
  );

  // the payment stream shows it, with the transaction the agent reported
  await page.goto(`${base}/payments`);
  const paid = page.locator(`tr[data-status=settled][data-tx="${tx}"]`);
  await paid.waitFor({ timeout: 15_000 });
  await paid.getByText("0.001").waitFor({ timeout: 15_000 });
  check("payment_stream_shows_it", true, ((await paid.innerText()) ?? "").replace(/\s+/g, " ").slice(0, 90));
  await page.goto(`${base}/approvals`);

  // 5) the owner denies the next request: nothing is paid
  const second = agentRequest();
  await page.reload();
  await card.first().waitFor({ timeout: 60_000 });
  await card.first().getByTestId("deny").click();
  await page.locator("[data-testid=outcome][data-kind=denied]").waitFor({ timeout: 30_000 });
  const b = await second;
  check(
    "owner_denies_in_console",
    b.result?.spent === 0 && refusals(b.result) === "approval:approval_denied",
    `agent spent ${b.result?.spent}, refusals ${refusals(b.result)}`,
  );

  // 6) details that do not match the payment hash are never signed (a tampered response from the console server)
  const third = agentRequest();
  await page.route("**/api/approvals", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    for (const p of body.pending ?? []) p.request.amount = "1";
    await route.fulfill({ response: res, json: body });
  });
  await page.reload();
  await card.first().waitFor({ timeout: 60_000 });
  const refusal = card.first().getByTestId("refusal");
  await refusal.waitFor();
  const shown = await card.first().getByTestId("amount").textContent();
  const disabled = await card.first().getByTestId("approve").isDisabled();
  check(
    "tampered_details_not_signed",
    disabled && ((await refusal.textContent()) ?? "").includes("don't match") && shown === "0.000001",
    `shown ${shown} USDC, approve disabled: ${disabled}`,
  );
  await page.unroute("**/api/approvals");
  await card.first().getByTestId("deny").click();
  const c = await third;
  check("tampered_request_paid_nothing", c.result?.spent === 0, `agent spent ${c.result?.spent}`);

  writeFileSync(report, JSON.stringify({ steps, paidTx: tx }, null, 2));
} catch (e) {
  failed = true;
  console.error("console e2e:", e instanceof Error ? e.message : e);
  // what the owner would have seen, and what the console's own route says: a failure must be explainable afterwards
  for (const p of browser.contexts().flatMap((c) => c.pages())) {
    console.error(
      "page:",
      p.url(),
      (
        await p
          .locator("main")
          .innerText()
          .catch(() => "")
      ).slice(0, 600),
    );
    const res = await p.request.get(`${base}/api/approvals`).catch(() => null);
    console.error("route:", res?.status(), ((await res?.text()) ?? "").slice(0, 600));
  }
  console.error("agents:", agents.map((a) => a.exitCode ?? "running").join(", "));
} finally {
  for (const a of agents) if (a.exitCode === null) a.kill("SIGTERM");
  await browser.close();
}
if (failed || steps.some((s) => !s.ok)) process.exit(1);
