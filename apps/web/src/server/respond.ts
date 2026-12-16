import type { ErrorBody } from "../lib/types";

export function json(body: unknown, status = 200): Response {
  return Response.json(body, { status, headers: { "cache-control": "no-store" } });
}

export function fail(status: number, error: string): Response {
  const body: ErrorBody = { error };
  return json(body, status);
}
