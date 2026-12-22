import { json } from "../../../../server/respond";
import { ownerRoute } from "../../../../server/context";

export const dynamic = "force-dynamic";

/** Hands a signed owner change to the bundler. The account checks the passkey signature. */
export function POST(req: Request): Promise<Response> {
  return ownerRoute(req, true, async (ops) => json({ hash: await ops.send(await req.json()) }));
}
