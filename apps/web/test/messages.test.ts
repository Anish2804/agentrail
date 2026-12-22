import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { errorMessage, messages } from "../src/lib/messages";
import { pageErrors } from "../src/lib/messages-pages";

const files = readdirSync("src", { recursive: true, encoding: "utf8" })
  .filter((f) => /\.tsx?$/.test(f))
  .map((f) => ({ f, text: readFileSync(join("src", f), "utf8") }));

describe("error texts", () => {
  it("has words for every code the server answers with", () => {
    const codes = files
      .filter(({ f }) => /^(app\/api|server)\//.test(f))
      .flatMap(({ text }) => [...text.matchAll(/fail\([^,]+,\s*"([a-z_]+)"/g)].map((m) => m[1] ?? ""));
    expect(codes.length).toBeGreaterThan(20);
    expect([...new Set(codes)].filter((c) => errorMessage(c).endsWith(`(${c})`))).toEqual([]);
  });

  it("keeps an unknown code visible and does not read inherited names", () => {
    for (const c of ["new_code", "toString", "constructor"])
      expect(errorMessage(c)).toBe(`${messages.errors.generic} (${c})`);
  });

  it("a page that can show a page-only error loads its text", () => {
    // everything that acts for the owner, answers approvals or runs the demo
    const users = files.filter(({ text }) => /errorMessage\(|<ErrorState/.test(text)).map(({ f }) => f);
    const pages = users.filter((f) => /^views\/(Arena|Theater|Demo|Start|Policy|Account)View/.test(f));
    expect(pages.length).toBeGreaterThanOrEqual(4);
    for (const f of pages) expect(files.find((x) => x.f === f)?.text).toContain("messages-pages");
    expect(Object.keys(pageErrors).filter((k) => k in messages.errors)).toEqual([]);
  });
});
