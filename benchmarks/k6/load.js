// k6 load test (`make load`): POST /verify with one valid signed payment (scorecard C3) and the read API (F3, F4).
// Started by scripts/load.sh, which prepares the services and passes everything through the environment.
import http from "k6/http";
import { check } from "k6";
import exec from "k6/execution";

const { FACILITATOR, INDEXER, API, SUMMARY } = __ENV;
const rate = (name) => Number(__ENV[name]);
const duration = __ENV.DURATION;
const body = open(__ENV.PAYMENT);

const load = (fn, rps) => ({
  executor: "constant-arrival-rate", // a slow server does not slow the load down
  exec: fn,
  rate: rps,
  timeUnit: "1s",
  duration,
  preAllocatedVUs: Math.max(10, Math.ceil(rps / 5)),
  maxVUs: Math.max(20, rps),
});

export const options = {
  scenarios: { verify: load("verify", rate("VERIFY_RPS")), reads: load("reads", rate("READ_RPS")) },
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
  // Correctness only. Latency targets are judged on the benchmark machine (docs/BENCHMARK_PLAN.md).
  thresholds: {
    checks: ["rate==1"],
    http_req_failed: ["rate<0.001"],
    dropped_iterations: ["count==0"],
    "http_req_duration{name:verify}": ["max>=0"], // listed so that the summary contains them
    "http_req_duration{name:reads}": ["max>=0"],
  },
};

export function verify() {
  const r = http.post(`${FACILITATOR}/verify`, body, {
    headers: { "content-type": "application/json" },
    tags: { name: "verify" },
  });
  check(r, { "the payment is valid": (x) => x.status === 200 && x.json("isValid") === true });
}

const READS = [
  [`${INDEXER}/v1/status`, "asOf"],
  [`${INDEXER}/v1/accounts?limit=50`, "accounts"],
  [`${INDEXER}/v1/jobs?limit=50`, "jobs"],
  [`${INDEXER}/v1/providers`, "providers"],
  [`${INDEXER}/v1/events?limit=50`, "events"],
  [`${API}/v1/catalog`, "routes"],
];

export function reads() {
  const [url, field] = READS[exec.scenario.iterationInTest % READS.length];
  const r = http.get(url, { tags: { name: "reads" } });
  check(r, { "the read has its data": (x) => x.status === 200 && x.json(field) !== undefined });
}

export function handleSummary(data) {
  const ms = (name) => data.metrics[`http_req_duration{name:${name}}`].values;
  const count = (name) => (data.metrics[name] ? data.metrics[name].values.count : 0);
  const out = {
    duration,
    offeredRps: { verify: rate("VERIFY_RPS"), reads: rate("READ_RPS") },
    requests: count("http_reqs"),
    droppedIterations: count("dropped_iterations"),
    failedRate: data.metrics.http_req_failed.values.rate,
    checksPassed: data.metrics.checks.values.rate,
    latencyMs: { verify: ms("verify"), reads: ms("reads") },
  };
  const text = JSON.stringify(out, null, 2) + "\n";
  return { stdout: text, [SUMMARY]: text };
}
