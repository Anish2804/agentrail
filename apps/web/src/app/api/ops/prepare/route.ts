import { json } from "../../../../server/respond";
import { ownerRoute } from "../../../../server/context";
import { parseOpRequest, toWire } from "../../../../lib/ops";

export const dynamic = "force-dynamic";

/** Prices and sponsors an owner change. Nothing is sent: the page checks the result and the passkey signs it. */
export function POST(req: Request): Promise<Response> {
  return ownerRoute(req, true, async (ops) =>
    json({ chainId: ops.chainId, op: toWire(await ops.prepare(parseOpRequest(await req.json()))) }),
  );
}
