import { demoRoute } from "../../../server/context";
import { json } from "../../../server/respond";

export const dynamic = "force-dynamic";

/** Whether the local demo actions are on. */
export function GET(req: Request): Promise<Response> {
  return demoRoute(req, false, () => Promise.resolve(json({ on: true })));
}
