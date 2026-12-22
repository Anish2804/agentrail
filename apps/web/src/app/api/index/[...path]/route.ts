import { guardedRead } from "../../../../server/context";
import { askIndexer, indexerPath } from "../../../../server/indexer";
import { fail, json } from "../../../../server/respond";

export const dynamic = "force-dynamic";

/** Read-only pass-through to the indexer, for the paths the pages use. */
export async function GET(
  req: Request,
  { params }: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  const ctx = guardedRead(req);
  if (ctx instanceof Response) return ctx;
  const path = indexerPath((await params).path.join("/"), new URL(req.url).searchParams);
  if (path === null) return fail(404, "not_found_here");
  const res = await askIndexer(ctx.config, path);
  if (!res.ok) return res;
  try {
    return json(await res.json());
  } catch {
    return fail(502, "indexer_error");
  }
}
