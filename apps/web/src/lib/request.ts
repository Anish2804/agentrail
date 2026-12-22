import type { ErrorBody } from "./types";

/** A console route's refusal: `code` maps to a message in the catalog. */
export class RouteError extends Error {
  override name = "RouteError";
  constructor(readonly code: string) {
    super(code);
  }
}

export async function readJson(path: string, signal?: AbortSignal): Promise<unknown> {
  let res: Response;
  try {
    res = await fetch(path, { cache: "no-store", ...(signal === undefined ? {} : { signal }) });
  } catch {
    throw new RouteError("generic");
  }
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) throw new RouteError((body as ErrorBody | null)?.error ?? "generic");
  return body;
}
