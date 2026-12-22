import { parseAttempt } from "../../../../lib/ops";
import { demoRoute } from "../../../../server/context";
import { json } from "../../../../server/respond";

export const dynamic = "force-dynamic";

/** Sends one attempt as a real transaction and returns what the chain did with it. */
export function POST(req: Request): Promise<Response> {
  return demoRoute(req, true, async (demo) => json(await demo.attack(parseAttempt(await req.json()))));
}
