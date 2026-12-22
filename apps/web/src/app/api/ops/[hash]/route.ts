import type { Hex } from "viem";
import { fail, json } from "../../../../server/respond";
import { ownerRoute } from "../../../../server/context";

export const dynamic = "force-dynamic";

export function GET(req: Request, { params }: { params: Promise<{ hash: string }> }): Promise<Response> {
  return ownerRoute(req, false, async (ops) => {
    const { hash } = await params;
    if (!/^0x[0-9a-f]{64}$/.test(hash)) return fail(400, "bad_operation");
    return json(await ops.status(hash as Hex));
  });
}
