import { parsePayments } from "../../../lib/index-wire";
import { context } from "../../../server/context";
import { gatewayHeaders } from "../../../server/gateway";
import { guard } from "../../../server/guard";
import { fail, json } from "../../../server/respond";

export const dynamic = "force-dynamic";

/** The newest x402 payments, from the facilitator (operator token added here). */
export async function GET(req: Request): Promise<Response> {
  let ctx;
  try {
    ctx = context();
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : "console_misconfigured");
  }
  const g = guard(req, ctx.config.allowedHosts, false);
  if (!g.ok) return fail(g.status, g.reason);
  let res: Response;
  try {
    res = await fetch(`${ctx.config.facilitatorUrl}/payments?limit=100`, {
      headers: {
        authorization: `Bearer ${ctx.config.operatorToken}`,
        ...gatewayHeaders(ctx.config.facilitatorUrl),
      },
      cache: "no-store",
      signal: AbortSignal.timeout(5_000),
    });
  } catch {
    return fail(502, "facilitator_unreachable");
  }
  if (res.status === 401) return fail(502, "operator_token_rejected");
  if (res.status === 404) return fail(502, "payments_not_enabled");
  if (!res.ok) return fail(502, "facilitator_error");
  try {
    return json({ payments: parsePayments(await res.json()) });
  } catch {
    return fail(502, "facilitator_error");
  }
}
