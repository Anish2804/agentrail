/**
 * Request guard for the console's API routes (ADR-043). The routes act with the operator token, so a request must
 * come from the console's own page:
 *  - the Host header is one the console was configured for (a DNS-rebound name is refused);
 *  - a state-changing request carries an Origin equal to that host and a JSON body (a cross-site form or fetch
 *    without a CORS preflight cannot produce both);
 *  - browsers' Sec-Fetch-Site, when sent, says same-origin (or none: typed into the address bar).
 */
export type GuardResult = { ok: true } | { ok: false; status: 403 | 415; reason: string };

export function guard(req: Request, allowedHosts: readonly string[], mutating: boolean): GuardResult {
  const host = (req.headers.get("host") ?? "").toLowerCase();
  if (!allowedHosts.includes(host)) return { ok: false, status: 403, reason: "host_not_allowed" };
  const site = req.headers.get("sec-fetch-site");
  if (site !== null && site !== "same-origin" && site !== "none") {
    return { ok: false, status: 403, reason: "cross_site_request" };
  }
  if (!mutating) return { ok: true };
  const origin = req.headers.get("origin");
  if (origin === null || !["http://", "https://"].some((p) => origin.toLowerCase() === p + host)) {
    return { ok: false, status: 403, reason: "origin_not_allowed" };
  }
  const type = (req.headers.get("content-type") ?? "").split(";")[0]?.trim().toLowerCase();
  if (type !== "application/json") return { ok: false, status: 415, reason: "json_required" };
  return { ok: true };
}
