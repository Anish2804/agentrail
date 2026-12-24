import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import { contentSecurityPolicy } from "../src/lib/csp";
import { proxy } from "../src/proxy";

describe("script policy", () => {
  it("a production page allows no inline script, eval or foreign address", () => {
    const p = contentSecurityPolicy("abc", false);
    expect(p).toContain("script-src 'nonce-abc' 'strict-dynamic';");
    expect(p).not.toMatch(/unsafe-eval|https?:|\*/);
    expect(p.replace("style-src-attr 'unsafe-inline'", "")).not.toContain("unsafe-inline");
  });

  it("every response has its own nonce, and the page is told the same one", () => {
    const send = () =>
      proxy(new NextRequest("http://localhost:13000/start", { headers: { "x-nonce": "mine" } }));
    const nonce = (r: Response) =>
      /'nonce-([^']+)'/.exec(r.headers.get("content-security-policy") ?? "")?.[1] ?? "";
    const [a, b] = [send(), send()];
    expect(Buffer.from(nonce(a), "base64")).toHaveLength(16);
    expect(nonce(a)).not.toBe(nonce(b));
    // a nonce sent by the client is replaced
    expect(a.headers.get("x-middleware-request-x-nonce")).toBe(nonce(a));
  });
});
