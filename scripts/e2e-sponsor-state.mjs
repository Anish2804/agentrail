// Phase 9d gate (ADR-058): what the sponsor signed is not forgotten. Two real sponsor processes share a private Redis;
// one is killed, then Redis goes away and comes back. Needs `make up` + `make up-gasless` (Anvil and a deployment).
import { execFileSync, spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";

const root = new URL("..", import.meta.url).pathname;
const [REDIS_PORT, PORT_A, PORT_B] = [16381, 14358, 14359];
const NAME = "agentrail-gate-sponsor-redis";
const docker = (...a) => execFileSync("docker", a, { stdio: ["ignore", "pipe", "pipe"] }).toString();
const local = Object.fromEntries(
  readFileSync(`${root}infra/gasless/local.env`, "utf8")
    .split("\n")
    .filter((l) => /^[A-Z_]+=/.test(l))
    .map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]),
);
if (local.SPONSOR_CHAIN_ID !== "31337") throw new Error("not the local Anvil");

const running = new Map();
async function start(port) {
  const p = spawn("node", [`${root}packages/bundler/dist/sponsor/main.js`], {
    stdio: ["ignore", "ignore", "inherit"],
    env: {
      PATH: process.env.PATH,
      ...local,
      SPONSOR_RPC_URL: `http://127.0.0.1:${process.env.AGENTRAIL_ANVIL_PORT ?? 18545}`,
      SPONSOR_REDIS_URL: `redis://127.0.0.1:${REDIS_PORT}/0`,
      SPONSOR_PORT: String(port),
      SPONSOR_OPS_PER_MINUTE: "10000",
      SPONSOR_OPS_PER_DAY: "3",
    },
  });
  running.set(port, p);
  for (let i = 0; i < 100; i++) {
    if (p.exitCode !== null) throw new Error(`sponsor ${port} exited with ${p.exitCode}`);
    if (await fetch(`http://127.0.0.1:${port}/health`).then((r) => r.ok, () => false)) return;
    await sleep(100);
  }
  throw new Error(`sponsor ${port} did not start`);
}
async function kill(port) {
  const p = running.get(port);
  const gone = new Promise((r) => p.once("exit", r));
  p.kill("SIGKILL");
  await gone;
}

// An undeployed account of our factory: accepted without any setup, and new in every run.
const sender = `0x${Array.from({ length: 40 }, () => Math.floor(Math.random() * 16).toString(16)).join("")}`;
let nonce = 0;
async function ask(port) {
  const op = {
    sender,
    nonce: `0x${(nonce++).toString(16)}`,
    factory: local.SPONSOR_FACTORY,
    factoryData: "0x",
    callData: "0x",
    callGasLimit: "0x30d40",
    verificationGasLimit: "0x61a80",
    preVerificationGas: "0xea60",
    maxFeePerGas: "0x3b9aca00",
    maxPriorityFeePerGas: "0x3b9aca00",
    signature: "0x",
  };
  const res = await fetch(`http://127.0.0.1:${port}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 1,
      method: "pm_getPaymasterData",
      params: [op, local.SPONSOR_ENTRYPOINT, "0x7a69", {}],
    }),
    signal: AbortSignal.timeout(10_000),
  });
  const body = await res.json();
  return body.result?.paymasterData !== undefined ? "signed" : (body.error?.message ?? "no answer");
}

let failed = 0;
function check(name, ok, detail) {
  if (!ok) failed++;
  console.log(`${ok ? "ok  " : "FAIL"} ${name}: ${detail}`);
}
const limit = /rate limit: 3 ops per day/;

try {
  docker("run", "-d", "--name", NAME, "--memory", "64m", "-p", `127.0.0.1:${REDIS_PORT}:6379`,
    "redis:8.12.2-alpine", "redis-server", "--appendonly", "yes", "--appendfsync", "always");
  await sleep(1_000);
  await Promise.all([start(PORT_A), start(PORT_B)]);

  const one = await ask(PORT_A);
  await kill(PORT_A);
  await start(PORT_A);
  const two = await ask(PORT_A);
  const three = await ask(PORT_B);
  check("three sponsorships are allowed", [one, two, three].every((x) => x === "signed"), `${one}, ${two}, ${three}`);
  const a = await ask(PORT_A);
  check("the killed and restarted sponsor still counts the first", limit.test(a), a);
  const b = await ask(PORT_B);
  check("the other instance counts them too", limit.test(b), b);

  docker("stop", "-t", "2", NAME);
  const from = Date.now();
  const down = await ask(PORT_A);
  check("without Redis nothing is signed", down !== "signed" && !limit.test(down), `${down} (${Date.now() - from} ms)`);
  docker("start", NAME);
  let back = "";
  for (let i = 0; i < 100 && !limit.test(back); i++) {
    await sleep(200);
    back = await ask(PORT_A);
    if (back === "signed") break;
  }
  check("when Redis is back the count goes on, without a restart", limit.test(back), back);
} finally {
  for (const p of running.values()) p.kill("SIGKILL");
  try {
    docker("rm", "-f", NAME);
  } catch {
    // never started
  }
}
process.exit(failed === 0 ? 0 : 1);
