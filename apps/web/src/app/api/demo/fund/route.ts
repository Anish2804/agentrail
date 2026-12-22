import { demoRoute } from "../../../../server/context";
import { json } from "../../../../server/respond";
import { addr, obj } from "../../../../lib/wire";

export const dynamic = "force-dynamic";

/** Test USDC for an account on the local chain. */
export function POST(req: Request): Promise<Response> {
  return demoRoute(req, true, async (demo) =>
    json(await demo.fund(addr(obj(await req.json(), "body"), "account"))),
  );
}
