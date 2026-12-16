import { describe, expect, it } from "vitest";
import { guard } from "../src/server/guard";

const hosts = ["localhost:13000", "127.0.0.1:13000"];
const req = (headers: Record<string, string>) =>
  new Request("http://localhost:13000/api/approvals/x", { method: "POST", headers });
const good = {
  host: "localhost:13000",
  origin: "http://localhost:13000",
  "content-type": "application/json",
};

describe("console route guard (ADR-043)", () => {
  it("lets the console's own page through", () => {
    expect(guard(req(good), hosts, true)).toEqual({ ok: true });
    expect(guard(req({ ...good, "sec-fetch-site": "same-origin" }), hosts, true)).toEqual({ ok: true });
    expect(guard(req({ ...good, "content-type": "application/json; charset=utf-8" }), hosts, true)).toEqual({
      ok: true,
    });
    expect(guard(req({ host: "127.0.0.1:13000" }), hosts, false)).toEqual({ ok: true });
  });

  it.each([
    ["DNS-rebound host", { ...good, host: "evil.example:13000" }, 403, "host_not_allowed"],
    ["no host", { origin: good.origin, "content-type": good["content-type"] }, 403, "host_not_allowed"],
    ["cross-site fetch", { ...good, "sec-fetch-site": "cross-site" }, 403, "cross_site_request"],
    ["same-site, other port", { ...good, "sec-fetch-site": "same-site" }, 403, "cross_site_request"],
    ["foreign origin", { ...good, origin: "http://evil.example" }, 403, "origin_not_allowed"],
    ["origin on another port", { ...good, origin: "http://localhost:3000" }, 403, "origin_not_allowed"],
    ["no origin", { host: good.host, "content-type": good["content-type"] }, 403, "origin_not_allowed"],
    ["null origin (sandboxed iframe)", { ...good, origin: "null" }, 403, "origin_not_allowed"],
    ["form post", { ...good, "content-type": "application/x-www-form-urlencoded" }, 415, "json_required"],
    ["text/plain (no-preflight fetch)", { ...good, "content-type": "text/plain" }, 415, "json_required"],
  ])("refuses %s", (_name, headers, status, reason) => {
    expect(guard(req(headers), hosts, true)).toEqual({ ok: false, status, reason });
  });

  it("refuses a cross-site read of the pending list", () => {
    expect(guard(req({ host: good.host, "sec-fetch-site": "cross-site" }), hosts, false)).toMatchObject({
      ok: false,
      status: 403,
    });
  });
});
