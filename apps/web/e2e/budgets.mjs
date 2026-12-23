// Budgets of the built console (scorecard F7 and visual regression), without any backend: script and style size of every
// route as a browser downloads it (gzip), and the design system page compared with committed pictures.
//   node e2e/budgets.mjs [--update]     after `pnpm build`; --update rewrites the pictures (look at them before committing)
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { chromium } from "playwright-core";

const KB = 1024;
const START = 150; // the start page
const ROUTE = 250; // any other
const CSS = 40;
// pixels that may differ in any 16x16 tile (font smoothing); a share of the page would hide a changed corner or icon
const PIXELS = 8;
const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const pictures = join(web, "e2e", "pictures");
const out = join(web, "..", "..", "e2e-out", "pictures");
mkdirSync(pictures, { recursive: true });
mkdirSync(out, { recursive: true });
const update = process.argv.includes("--update");
const base = "http://localhost:13008";
const A = `0x${"11".repeat(20)}`;
const manifest = JSON.parse(readFileSync(join(web, ".next", "app-path-routes-manifest.json"), "utf8"));
const params = { "[address]": A, "[marketplace]": A, "[jobId]": "1" };
const routes = Object.entries(manifest)
  .filter(([k]) => k.endsWith("/page"))
  .map(([, r]) => r.replace(/\[[^\]]+\]/g, (p) => params[p] ?? p))
  .filter((r) => !r.startsWith("/_"))
  .sort();

const server = spawn(
  process.execPath,
  ["node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", "13008"],
  { cwd: web, stdio: "ignore", env: { ...process.env, CONSOLE_ALLOWED_HOSTS: "localhost:13008" } },
);
let bad = 0;
const row = (ok, text) => {
  if (!ok) bad++;
  console.log(`${ok ? "ok  " : "FAIL"} ${text}`);
};
let browser;
try {
  for (let i = 0; i < 60; i++) {
    if (server.exitCode !== null) throw new Error("the console did not start (port 13008 in use?)");
    if (
      await fetch(`${base}/design-system`).then(
        (r) => r.ok,
        () => false,
      )
    )
      break;
    await new Promise((r) => setTimeout(r, 250));
  }
  const sizes = new Map();
  const size = async (path) => {
    if (!sizes.has(path)) {
      const res = await fetch(base + path);
      if (!res.ok) throw new Error(`${path}: ${res.status}`);
      sizes.set(path, gzipSync(Buffer.from(await res.arrayBuffer()), { level: 9 }).length);
    }
    return sizes.get(path);
  };
  const total = async (paths) =>
    (await Promise.all([...new Set(paths)].map(size))).reduce((a, b) => a + b, 0) / KB;
  if (!routes.includes("/") || routes.some((r) => r.includes("[")))
    throw new Error(`routes: ${routes.join(" ")}`);
  for (const route of routes) {
    const res = await fetch(base + route);
    const html = await res.text();
    if (!res.ok) throw new Error(`${route}: ${res.status}`);
    const tags = (html.match(/<script\b[^>]*>/g) ?? []).filter((t) => !/\bnomodule\b/i.test(t));
    const js = await total(tags.map((t) => /src="([^"]+)"/.exec(t)?.[1]).filter(Boolean));
    const css = await total([...html.matchAll(/<link rel="stylesheet" href="([^"]+)"/g)].map((x) => x[1]));
    const limit = route === "/" ? START : ROUTE;
    row(
      js > 0 && css > 0 && js <= limit && css <= CSS,
      `${route.replaceAll(A, "0x..").padEnd(24)} script ${js.toFixed(1).padStart(6)} of ${limit} KB, style ${css.toFixed(1)} of ${CSS} KB`,
    );
  }

  browser = await chromium.launch({ headless: true });
  for (const colorScheme of ["dark", "light"])
    for (const width of [1280, 375]) {
      const name = `design-system-${colorScheme}-${width}.png`;
      const page = await browser.newPage({
        viewport: { width, height: 900 },
        colorScheme,
        reducedMotion: "reduce",
      });
      // the status bar says whether an indexer answers; the picture must not depend on that
      await page.route("**/api/**", () => undefined);
      await page.goto(`${base}/design-system`, { waitUntil: "domcontentloaded" });
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(300);
      const now = await page.screenshot({ fullPage: true, animations: "disabled", caret: "hide" });
      const file = join(pictures, name);
      if (update) writeFileSync(file, now);
      else if (!existsSync(file)) row(false, `${name}: no picture to compare with (--update)`);
      else {
        // on an empty page: the console's script policy refuses data: requests
        const blank = await browser.newPage();
        const worst = await blank.evaluate(
          async ([a, b]) => {
            const load = async (x) =>
              createImageBitmap(await (await fetch(`data:image/png;base64,${x}`)).blob());
            const [p, q] = await Promise.all([load(a), load(b)]);
            if (p.width !== q.width || p.height !== q.height) return 256;
            const data = (img) => {
              const g = new OffscreenCanvas(img.width, img.height).getContext("2d");
              g.drawImage(img, 0, 0);
              return g.getImageData(0, 0, img.width, img.height).data;
            };
            const [x, y] = [data(p), data(q)];
            const tiles = new Map();
            for (let i = 0; i < x.length; i += 4)
              if (Math.max(...[0, 1, 2].map((k) => Math.abs(x[i + k] - y[i + k]))) > 12) {
                const n = i / 4;
                const tile = `${(n % p.width) >> 4},${Math.floor(n / p.width) >> 4}`;
                tiles.set(tile, (tiles.get(tile) ?? 0) + 1);
              }
            return Math.max(0, ...tiles.values());
          },
          [readFileSync(file).toString("base64"), now.toString("base64")],
        );
        await blank.close();
        if (worst > PIXELS) writeFileSync(join(out, name), now);
        row(worst <= PIXELS, `${name}: ${worst} of 256 pixels differ in the worst tile (limit ${PIXELS})`);
      }
      await page.close();
    }
} finally {
  await browser?.close();
  server.kill();
}
console.log(bad === 0 ? "budgets: OK" : `budgets: ${bad} over (new pictures: e2e-out/pictures)`);
process.exit(bad === 0 ? 0 : 1);
