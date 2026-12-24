import type { ReadConfig } from "./config";
import { gatewayHeaders } from "./gateway";
import { fail } from "./respond";

const ADDRESS = "0x[0-9a-fA-F]{40}";

/** The indexer reads a page may ask for, and the query parameters each one takes. Anything else is refused, so the
 *  console cannot be used to reach other paths of the indexer. */
const READS: readonly { path: RegExp; params: readonly string[] }[] = [
  { path: /^status$/, params: [] },
  { path: /^accounts$/, params: ["limit"] },
  { path: /^jobs$/, params: ["limit", "status", "buyer", "provider", "marketplace"] },
  { path: new RegExp(`^jobs/${ADDRESS}/[0-9]{1,78}$`), params: [] },
  { path: /^providers$/, params: ["limit"] },
  { path: /^events$/, params: ["limit", "party", "contract"] },
];

export function indexerPath(path: string, query: URLSearchParams): string | null {
  const read = READS.find((r) => r.path.test(path));
  if (read === undefined) return null;
  const kept = new URLSearchParams();
  for (const [k, v] of query) {
    if (!read.params.includes(k)) return null;
    kept.set(k, v);
  }
  const q = kept.toString();
  return `/v1/${path}${q === "" ? "" : `?${q}`}`;
}

export async function askIndexer(config: ReadConfig, path: string): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(config.indexerUrl + path, {
      headers: gatewayHeaders(config.indexerUrl),
      cache: "no-store",
      signal: AbortSignal.timeout(5_000),
    });
  } catch {
    return fail(502, "indexer_unreachable");
  }
  if (res.status === 404) return fail(404, "not_indexed");
  if (res.status === 503) return fail(502, "indexer_not_ready");
  if (res.status === 400 || res.status === 422) return fail(400, "bad_query");
  if (!res.ok) return fail(502, "indexer_error");
  return res;
}
