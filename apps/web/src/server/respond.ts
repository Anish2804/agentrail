import type { ErrorBody } from "../lib/types";

export function json(body: unknown, status = 200): Response {
  return Response.json(body, { status, headers: { "cache-control": "no-store" } });
}

export function fail(status: number, error: string, detail = ""): Response {
  const body: ErrorBody = detail === "" ? { error } : { error, detail };
  return json(body, status);
}
