// Is a running console the one this source tree builds (ADR-059)? Builds are reproducible, so every script and style file
// must be equal byte by byte, and every page and its script policy equal apart from the nonce and the build id.
//   pnpm build && node e2e/verify.mjs http://localhost:13000      (a production console, not `next dev`)
// It says what the server sends to this program now; a server could send something else to somebody else.
import { spawn } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const A = `0x${"11".repeat(20)}`;
const params = { "[address]": A, "[marketplace]": A, "[jobId]": "1" };

/** Every page of the build, with a value for each parameter. */
export function pages() {
  const manifest = JSON.parse(readFileSync(join(web, ".next", "app-path-routes-manifest.json"), "utf8"));
  return Object.entries(manifest)
    .filter(([k]) => k.endsWith("/page"))
    .map(([, r]) => r.replace(/\[[^\]]+\]/g, (p) => params[p] ?? p))
    .filter((r) => !r.startsWith("/_"))
    .sort();
}

/** Starts the built console and waits until it answers. */
export async function serve(port) {
  const server = spawn(
    process.execPath,
    ["node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", String(port)],
    { cwd: web, stdio: "ignore", env: { ...process.env, CONSOLE_ALLOWED_HOSTS: `localhost:${port}` } },
  );
  const answers = () =>
    fetch(`http://localhost:${port}/design-system`).then(
      (r) => r.ok,
      () => false,
    );
  for (let i = 0; i < 60; i++) {
    if (server.exitCode !== null) break;
    if (await answers()) return server;
    await new Promise((r) => setTimeout(r, 250));
  }
  server.kill();
  throw new Error(`the console did not start (port ${port} in use?)`);
}

const get = (url) => fetch(url, { redirect: "manual", signal: AbortSignal.timeout(10_000) });

async function page(base, route) {
  const res = await get(base + route);
  const policy = res.headers.get("content-security-policy") ?? "";
  const nonce = /'nonce-([^']+)'/.exec(policy)?.[1];
  let html = await res.text();
  const build = /"b":"([\w-]+)"/.exec(html.replaceAll('\\"', '"'))?.[1];
  if (build !== undefined) html = html.replaceAll(build, "BUILD");
  const plain = (s) => (nonce === undefined ? s : s.replaceAll(nonce, "NONCE"));
  return { status: res.status, policy: plain(policy), html: plain(html), nonce };
}

/** Differences between the console at `base` and the local build served at `reference`; empty if there are none. */
export async function differences(base, reference) {
  const found = [];
  const root = join(web, ".next", "static");
  const files = readdirSync(root, { recursive: true, withFileTypes: true })
    .filter((f) => f.isFile())
    .map((f) => join(f.parentPath, f.name).slice(root.length + 1))
    .filter((f) => !/^[^/]+\/_\w+\.js$/.test(f)); // three manifests under the random build id; pages do not load them
  if (files.length < 10) throw new Error("no build here (pnpm build)");
  await Promise.all(
    files.map(async (f) => {
      const res = await get(`${base}/_next/static/${f}`);
      const same = res.ok && Buffer.from(await res.arrayBuffer()).equals(readFileSync(join(root, f)));
      if (!same) found.push(`file ${f}`);
    }),
  );
  const nonces = new Set();
  const routes = [...pages(), "/no-such-page"];
  for (const route of routes) {
    const [theirs, ours] = await Promise.all([page(base, route), page(reference, route)]);
    if (theirs.status !== ours.status) found.push(`page ${route}: status ${theirs.status}`);
    if (theirs.policy !== ours.policy) found.push(`page ${route}: script policy`);
    if (theirs.html !== ours.html) found.push(`page ${route}: content`);
    nonces.add(theirs.nonce);
  }
  if (nonces.size !== routes.length) found.push("a nonce was used twice");
  return { found: found.sort(), files: files.length, pages: routes.length };
}

if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const base = (process.argv[2] ?? "").replace(/\/$/, "");
  if (!/^https?:\/\/[^/]+$/.test(base)) throw new Error("usage: node e2e/verify.mjs http://localhost:13000");
  const reference = await serve(13011);
  let result;
  try {
    result = await differences(base, "http://localhost:13011");
  } finally {
    reference.kill();
  }
  for (const f of result.found) console.log(`DIFFERENT ${f}`);
  console.log(
    result.found.length === 0
      ? `verify: ${base} serves this build (${result.files} files, ${result.pages} pages)`
      : `verify: ${base} does NOT serve this build: ${result.found.length} differences`,
  );
  process.exit(result.found.length === 0 ? 0 : 1);
}
