import type { ErrorBody } from "./types";

/** A console route's refusal: `code` maps to a message in the catalog. */
export class RouteError extends Error {
  override name = "RouteError";
  constructor(
    readonly code: string,
    readonly detail = "",
  ) {
    super(code);
  }
}

export function readJson(path: string, signal?: AbortSignal): Promise<unknown> {
  return ask(path, signal === undefined ? {} : { signal });
}

export function postJson(path: string, body: unknown): Promise<unknown> {
  return ask(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

async function ask(path: string, init: RequestInit): Promise<unknown> {
  let res: Response;
  try {
    res = await fetch(path, { cache: "no-store", ...init });
  } catch {
    throw new RouteError("generic");
  }
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const e = body as ErrorBody | null;
    throw new RouteError(e?.error ?? "generic", e?.detail);
  }
  return body;
}
