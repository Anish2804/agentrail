import { askBuyer } from "../../../../server/buyer";
import { demoRoute } from "../../../../server/context";
import { fail } from "../../../../server/respond";
import { obj, str } from "../../../../lib/wire";

export const dynamic = "force-dynamic";

/** The demo buyer's setup (no query), or how a purchase is going (`?id=`). */
export function GET(req: Request): Promise<Response> {
  return demoRoute(req, false, (_demo, _d, ctx) => {
    const id = new URL(req.url).searchParams.get("id");
    if (id !== null && !/^[0-9a-f]{16}$/.test(id)) return Promise.resolve(fail(400, "bad_query"));
    return askBuyer(ctx.config, id === null ? "/v1/setup" : `/v1/buys/${id}`);
  });
}

/** Has the agent buy one job. The page picks the provider and the text; the agent's mandate decides the rest. */
export function POST(req: Request): Promise<Response> {
  return demoRoute(req, true, async (_demo, _d, ctx) => {
    const o = obj(await req.json(), "body");
    const [provider, input] = [str(o, "provider"), str(o, "input")];
    if (!["honest", "cheater"].includes(provider) || input.trim() === "" || input.length > 500)
      return fail(400, "bad_query");
    return askBuyer(ctx.config, "/v1/buys", { provider, input });
  });
}
