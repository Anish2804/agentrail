import { context } from "../../../../server/context";
import { guard } from "../../../../server/guard";
import { fail, json } from "../../../../server/respond";
import { isRequestId, parseDecision, WireError } from "../../../../lib/wire";

export const dynamic = "force-dynamic";

/** Forwards the owner's decision to the API. The API (and then the agent) verifies the signature through the
 *  account's ERC-1271; this route only refuses what can never be valid. */
export async function POST(req: Request, { params }: { params: Promise<{ id: string }> }): Promise<Response> {
  let ctx;
  try {
    ctx = context();
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : "console_misconfigured");
  }
  const g = guard(req, ctx.config.allowedHosts, true);
  if (!g.ok) return fail(g.status, g.reason);
  const { id } = await params;
  if (!isRequestId(id)) return fail(404, "not_found");

  let decision;
  try {
    decision = parseDecision(await req.json());
  } catch (e) {
    return fail(400, e instanceof WireError ? e.message : "invalid_json");
  }

  let res: Response;
  try {
    res = await fetch(`${ctx.config.apiUrl}/v1/approvals/${id}`, {
      method: "POST",
      headers: { authorization: `Bearer ${ctx.config.operatorToken}`, "content-type": "application/json" },
      body: JSON.stringify(decision),
      cache: "no-store",
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    return fail(502, "api_unreachable");
  }
  if (res.ok) return json({ id, approved: decision.approved });
  let detail = "api_error";
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    // keep api_error
  }
  return fail(res.status === 401 ? 502 : res.status, res.status === 401 ? "operator_token_rejected" : detail);
}
