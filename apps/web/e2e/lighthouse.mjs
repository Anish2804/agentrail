// Lighthouse (mobile, simulated slow 4G) on the main pages of a running console with real data (scorecard F5, F6).
//   node apps/web/e2e/lighthouse.mjs <console url> <report.json>
// Accessibility, best practices and SEO must meet their targets everywhere. Performance depends on the machine: the floor
// here only catches regressions; scorecard numbers come from the benchmark machine (docs/BENCHMARK_PLAN.md).
import { writeFileSync } from "node:fs";
import lighthouse from "lighthouse";
import { chromium } from "playwright-core";

const [base, report] = process.argv.slice(2);
const FLOOR = { performance: 0.8, accessibility: 1, "best-practices": 0.95, seo: 0.9 };
const PAGES = ["/", "/payments", "/jobs"];
const PORT = 13009;
const browser = await chromium.launch({ headless: true, args: [`--remote-debugging-port=${PORT}`] });
const rows = [];
let bad = 0;
const once = async (path) => {
  const r = await lighthouse(base + path, {
    port: PORT,
    logLevel: "error",
    maxWaitForLoad: 20_000,
    onlyCategories: Object.keys(FLOOR),
    // the console tells search engines to stay away on purpose (robots noindex in layout.tsx)
    skipAudits: ["is-crawlable"],
  });
  if (r === undefined || r.lhr.runtimeError !== undefined)
    throw new Error(`${path}: ${r?.lhr.runtimeError?.message ?? "no result"}`);
  const { categories, audits } = r.lhr;
  const failed = Object.entries(categories).flatMap(([k, c]) =>
    k === "performance"
      ? []
      : c.auditRefs.filter((a) => a.weight > 0 && (audits[a.id]?.score ?? 1) < 1).map((a) => a.id),
  );
  return {
    path,
    scores: Object.fromEntries(Object.entries(categories).map(([k, c]) => [k, c.score])),
    lcpMs: Math.round(audits["largest-contentful-paint"].numericValue),
    fcpMs: Math.round(audits["first-contentful-paint"].numericValue),
    tbtMs: Math.round(audits["total-blocking-time"].numericValue),
    cls: Number(audits["cumulative-layout-shift"].numericValue.toFixed(3)),
    failed,
  };
};
try {
  for (const path of PAGES) {
    let row = await once(path);
    // a busy machine can spoil one measurement, so a low one is measured twice more and the middle one counts, for
    // each number by itself: the run with the middle performance can still be the one with the worst layout shift
    if (row.scores.performance < FLOOR.performance || row.cls > 0.02) {
      const runs = [row, await once(path), await once(path)];
      const middle = (of) => [...runs].sort((a, b) => of(a) - of(b))[1];
      row = { ...middle((r) => r.scores.performance), cls: middle((r) => r.cls).cls };
    }
    const ok = Object.entries(FLOOR).every(([k, min]) => (row.scores[k] ?? 0) >= min) && row.cls <= 0.02;
    if (!ok) bad++;
    rows.push({ ...row, ok });
    const s = Object.values(row.scores).map((x) => Math.round((x ?? 0) * 100));
    console.log(
      `lighthouse ${path.padEnd(35)} ${ok ? "ok  " : "FAIL"} ${s.join(" / ")}, CLS ${row.cls}${row.failed.length > 0 ? ` (${row.failed.join(", ")})` : ""}`,
    );
  }
} finally {
  await browser.close();
}
writeFileSync(report, JSON.stringify({ date: new Date().toISOString(), floor: FLOOR, rows }, null, 2));
process.exit(bad === 0 ? 0 : 1);
