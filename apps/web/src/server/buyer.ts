import type { ReadConfig } from "./config";
import { fail, json } from "./respond";

/** The demo buyer (scripts/demo_buyer.py): a real agent runtime that buys compute when asked to. */
export async function askBuyer(config: ReadConfig, path: string, body?: unknown): Promise<Response> {
  if (config.demo === null) return fail(404, "demo_off");
  let res: Response;
  try {
    res = await fetch(config.demo.buyerUrl + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { authorization: `Bearer ${config.demo.token}`, "content-type": "application/json" },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      cache: "no-store",
      signal: AbortSignal.timeout(20_000),
    });
  } catch {
    return fail(502, "buyer_unreachable");
  }
  if (res.status === 409) return fail(409, "buyer_busy");
  if (!res.ok) return fail(502, "buyer_error");
  return json(await res.json());
}
