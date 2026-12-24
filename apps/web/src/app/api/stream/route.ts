import { guardedRead } from "../../../server/context";
import { gatewayHeaders } from "../../../server/gateway";
import { fail } from "../../../server/respond";

export const dynamic = "force-dynamic";
/** Seconds until Vercel ends the stream (ADR-065); the page then reconnects and continues after its last event. */
export const maxDuration = 300;

/** The indexer's live stream, passed through unchanged. Ends when the browser goes away. */
export async function GET(req: Request): Promise<Response> {
  const ctx = guardedRead(req);
  if (ctx instanceof Response) return ctx;
  const after = new URL(req.url).searchParams.get("after");
  const last = req.headers.get("last-event-id");
  if ([after, last].some((v) => v !== null && !/^[0-9]{1,19}$/.test(v))) return fail(400, "bad_query");
  let res: Response;
  try {
    res = await fetch(`${ctx.config.indexerUrl}/v1/stream${after === null ? "" : `?after=${after}`}`, {
      headers: {
        ...gatewayHeaders(ctx.config.indexerUrl),
        ...(last === null ? {} : { "last-event-id": last }),
      },
      cache: "no-store",
      signal: req.signal,
    });
  } catch {
    return fail(502, "indexer_unreachable");
  }
  if (!res.ok || res.body === null) return fail(502, "indexer_error");
  return new Response(res.body, {
    // no-transform: compression would hold messages back
    headers: { "content-type": "text/event-stream", "cache-control": "no-store, no-transform" },
  });
}
