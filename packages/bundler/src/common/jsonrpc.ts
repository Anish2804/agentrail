import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";

/** Standard JSON-RPC 2.0 error codes; services add their own (ERC-4337 -325xx, sponsor -32001). */
export const JSONRPC_ERRORS = {
  parse: -32700,
  invalidRequest: -32600,
  methodNotFound: -32601,
  invalidParams: -32602,
  internal: -32603,
} as const;

/** An error that is returned to the caller as-is (code, message, optional data). Anything else becomes "internal error". */
export class RpcError extends Error {
  constructor(
    readonly code: number,
    message: string,
    readonly data?: unknown,
  ) {
    super(message);
  }
}

export interface RpcRequest {
  readonly id: string | number | null;
  readonly method: string;
  readonly params: readonly unknown[];
}

export type Logger = (event: string, fields: Record<string, unknown>) => void;

export function parseRequest(body: unknown): RpcRequest {
  if (typeof body !== "object" || body === null || Array.isArray(body))
    throw new RpcError(JSONRPC_ERRORS.invalidRequest, "expected a JSON-RPC object");
  const o = body as Record<string, unknown>;
  const id = o.id;
  const params = o.params ?? [];
  if (o.jsonrpc !== "2.0" || typeof o.method !== "string" || !Array.isArray(params)) {
    throw new RpcError(JSONRPC_ERRORS.invalidRequest, "invalid JSON-RPC 2.0 request");
  }
  if (id !== undefined && id !== null && typeof id !== "string" && typeof id !== "number")
    throw new RpcError(JSONRPC_ERRORS.invalidRequest, "invalid id");
  return { id: id ?? null, method: o.method, params: params as unknown[] };
}

export type MethodHandler = (
  params: readonly unknown[],
  ctx: { readonly remote: string },
) => Promise<unknown>;

export interface DispatchOptions {
  readonly methods: Readonly<Record<string, MethodHandler>>;
  readonly log: Logger;
  /** Maps a service-specific exception to an RpcError (e.g. a sponsor refusal). Return undefined to fall through. */
  readonly mapError?: (e: unknown) => RpcError | undefined;
}

/** Dispatches one JSON-RPC request object to its handler and builds the response envelope. Never throws. */
export async function dispatch(body: unknown, opts: DispatchOptions, remote = "local"): Promise<unknown> {
  let id: RpcRequest["id"] = null;
  try {
    const req = parseRequest(body);
    id = req.id;
    const handler = Object.hasOwn(opts.methods, req.method) ? opts.methods[req.method] : undefined;
    if (handler === undefined)
      throw new RpcError(JSONRPC_ERRORS.methodNotFound, `method ${req.method} not supported`);
    return { jsonrpc: "2.0", id, result: await handler(req.params, { remote }) };
  } catch (e) {
    const mapped = opts.mapError?.(e) ?? (e instanceof RpcError ? e : undefined);
    if (mapped !== undefined) {
      const error =
        mapped.data === undefined
          ? { code: mapped.code, message: mapped.message }
          : { code: mapped.code, message: mapped.message, data: mapped.data };
      return { jsonrpc: "2.0", id, error };
    }
    opts.log("error", { message: e instanceof Error ? e.message : String(e) });
    return { jsonrpc: "2.0", id, error: { code: JSONRPC_ERRORS.internal, message: "internal error" } };
  }
}

async function readBody(req: IncomingMessage, maxBody: number): Promise<string> {
  let size = 0;
  const chunks: Buffer[] = [];
  for await (const chunk of req as AsyncIterable<Buffer>) {
    size += chunk.length;
    if (size > maxBody) throw new RpcError(JSONRPC_ERRORS.invalidRequest, "request too large");
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8");
}

function send(res: ServerResponse, status: number, payload: unknown, contentType = "application/json"): void {
  res.writeHead(status, { "content-type": contentType });
  res.end(typeof payload === "string" ? payload : JSON.stringify(payload, bigintReplacer));
}

function bigintReplacer(_k: string, v: unknown): unknown {
  return typeof v === "bigint" ? `0x${v.toString(16)}` : v;
}

export interface ServerOptions extends DispatchOptions {
  readonly maxBody?: number;
  /** GET /health payload. */
  readonly health: () => unknown;
  /** GET /metrics (Prometheus text), if the service exposes one. */
  readonly metrics?: () => string;
  /** Batch requests (arrays) are rejected unless enabled; each element counts against the body limit only. */
  readonly allowBatch?: boolean;
}

/** HTTP server: POST JSON-RPC (body-size limited), GET /health, optional GET /metrics. */
export function createJsonRpcServer(opts: ServerOptions): Server {
  const maxBody = opts.maxBody ?? 64 * 1024;
  return createServer((req, res) => {
    if (req.method === "GET" && req.url === "/health") {
      send(res, 200, opts.health());
      return;
    }
    if (req.method === "GET" && req.url === "/metrics" && opts.metrics !== undefined) {
      send(res, 200, opts.metrics(), "text/plain; version=0.0.4");
      return;
    }
    if (req.method !== "POST") {
      send(res, 405, { error: "POST JSON-RPC only" });
      return;
    }
    const remote = req.socket.remoteAddress ?? "unknown";
    void (async () => {
      let body: unknown;
      try {
        body = JSON.parse(await readBody(req, maxBody)) as unknown;
      } catch (e) {
        const msg = e instanceof RpcError ? e.message : "invalid JSON";
        send(res, 200, { jsonrpc: "2.0", id: null, error: { code: JSONRPC_ERRORS.parse, message: msg } });
        return;
      }
      if (Array.isArray(body) && opts.allowBatch === true && body.length > 0 && body.length <= 20) {
        send(res, 200, await Promise.all(body.map((b) => dispatch(b, opts, remote))));
        return;
      }
      send(res, 200, await dispatch(body, opts, remote));
    })();
  });
}
