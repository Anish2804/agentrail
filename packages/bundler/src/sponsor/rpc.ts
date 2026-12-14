import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { getAddress, isAddress, numberToHex, type Address } from "viem";
import { InvalidUserOpError, parseRpcUserOp } from "./userop.js";
import { SponsorshipRefused, type PaymasterFields, type Sponsor, type SponsorContext } from "./sponsor.js";

/** JSON-RPC 2.0 error codes used here (ERC-7677 leaves them to the service). */
export const RPC_ERRORS = {
  parse: -32700,
  invalidRequest: -32600,
  methodNotFound: -32601,
  invalidParams: -32602,
  internal: -32603,
  refused: -32001,
} as const;

const MAX_BODY = 64 * 1024;

class RpcError extends Error {
  constructor(
    readonly code: number,
    message: string,
  ) {
    super(message);
  }
}

interface RpcRequest {
  readonly id: string | number | null;
  readonly method: string;
  readonly params: readonly unknown[];
}

function parseRequest(body: unknown): RpcRequest {
  if (typeof body !== "object" || body === null || Array.isArray(body))
    throw new RpcError(RPC_ERRORS.invalidRequest, "expected a JSON-RPC object");
  const o = body as Record<string, unknown>;
  const id = o.id;
  if (o.jsonrpc !== "2.0" || typeof o.method !== "string" || !Array.isArray(o.params)) {
    throw new RpcError(RPC_ERRORS.invalidRequest, "invalid JSON-RPC 2.0 request");
  }
  if (id !== null && typeof id !== "string" && typeof id !== "number")
    throw new RpcError(RPC_ERRORS.invalidRequest, "invalid id");
  return { id: id ?? null, method: o.method, params: o.params as unknown[] };
}

function parseContext(raw: unknown): SponsorContext {
  if (raw === undefined || raw === null) return { mode: "sponsored" };
  if (typeof raw !== "object" || Array.isArray(raw))
    throw new RpcError(RPC_ERRORS.invalidParams, "context must be an object");
  const o = raw as Record<string, unknown>;
  const mode = o.mode ?? "sponsored";
  if (mode !== "sponsored" && mode !== "token")
    throw new RpcError(RPC_ERRORS.invalidParams, 'context.mode must be "sponsored" or "token"');
  const signer = o.sessionSigner;
  if (signer === undefined) return { mode };
  if (typeof signer !== "string" || !isAddress(signer))
    throw new RpcError(RPC_ERRORS.invalidParams, "context.sessionSigner must be an address");
  return { mode, sessionSigner: getAddress(signer) };
}

function parseParams(params: readonly unknown[]): {
  op: ReturnType<typeof parseRpcUserOp>;
  entryPoint: Address;
  chainId: number;
  ctx: SponsorContext;
} {
  const [rawOp, ep, chain, ctx] = params;
  if (typeof ep !== "string" || !isAddress(ep))
    throw new RpcError(RPC_ERRORS.invalidParams, "params[1] must be the EntryPoint address");
  if (typeof chain !== "string" || !/^0x[0-9a-fA-F]{1,16}$/.test(chain))
    throw new RpcError(RPC_ERRORS.invalidParams, "params[2] must be a hex chain id");
  let op;
  try {
    op = parseRpcUserOp(rawOp);
  } catch (e) {
    if (e instanceof InvalidUserOpError) throw new RpcError(RPC_ERRORS.invalidParams, e.message);
    throw e;
  }
  return { op, entryPoint: getAddress(ep), chainId: Number(BigInt(chain)), ctx: parseContext(ctx) };
}

function toRpc(f: PaymasterFields, isFinal: boolean) {
  return {
    paymaster: f.paymaster,
    paymasterData: f.paymasterData,
    paymasterVerificationGasLimit: numberToHex(f.paymasterVerificationGasLimit),
    paymasterPostOpGasLimit: numberToHex(f.paymasterPostOpGasLimit),
    sponsor: { name: "AgentRail" },
    ...(isFinal ? {} : { isFinal: false }),
  };
}

export type Logger = (event: string, fields: Record<string, unknown>) => void;

/** Dispatches one JSON-RPC request. Exported for tests. */
export async function handle(sponsor: Sponsor, body: unknown, log: Logger): Promise<unknown> {
  let id: RpcRequest["id"] = null;
  try {
    const req = parseRequest(body);
    id = req.id;
    switch (req.method) {
      case "pm_getPaymasterStubData": {
        const p = parseParams(req.params);
        return {
          jsonrpc: "2.0",
          id,
          result: toRpc(await sponsor.stub(p.op, p.entryPoint, p.chainId, p.ctx), false),
        };
      }
      case "pm_getPaymasterData": {
        const p = parseParams(req.params);
        const result = toRpc(await sponsor.sponsor(p.op, p.entryPoint, p.chainId, p.ctx), true);
        log("sponsored", { sender: p.op.sender, nonce: p.op.nonce.toString(), mode: p.ctx.mode });
        return { jsonrpc: "2.0", id, result };
      }
      case "pm_sponsorAddress":
        return { jsonrpc: "2.0", id, result: sponsor.address };
      default:
        throw new RpcError(RPC_ERRORS.methodNotFound, `method ${req.method} not supported`);
    }
  } catch (e) {
    if (e instanceof SponsorshipRefused) {
      log("refused", { reason: e.message });
      return {
        jsonrpc: "2.0",
        id,
        error: { code: RPC_ERRORS.refused, message: `sponsorship refused: ${e.message}` },
      };
    }
    if (e instanceof RpcError) return { jsonrpc: "2.0", id, error: { code: e.code, message: e.message } };
    log("error", { message: e instanceof Error ? e.message : String(e) });
    return { jsonrpc: "2.0", id, error: { code: RPC_ERRORS.internal, message: "internal error" } };
  }
}

async function readBody(req: IncomingMessage): Promise<string> {
  let size = 0;
  const chunks: Buffer[] = [];
  for await (const chunk of req as AsyncIterable<Buffer>) {
    size += chunk.length;
    if (size > MAX_BODY) throw new RpcError(RPC_ERRORS.invalidRequest, "request too large");
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8");
}

function send(res: ServerResponse, status: number, payload: unknown): void {
  res.writeHead(status, { "content-type": "application/json" });
  res.end(JSON.stringify(payload));
}

export function createRpcServer(sponsor: Sponsor, log: Logger): Server {
  return createServer((req, res) => {
    if (req.method === "GET" && req.url === "/health") {
      send(res, 200, { ok: true, sponsor: sponsor.address });
      return;
    }
    if (req.method !== "POST") {
      send(res, 405, { error: "POST JSON-RPC only" });
      return;
    }
    void (async () => {
      let body: unknown;
      try {
        body = JSON.parse(await readBody(req)) as unknown;
      } catch (e) {
        const msg = e instanceof RpcError ? e.message : "invalid JSON";
        send(res, 200, { jsonrpc: "2.0", id: null, error: { code: RPC_ERRORS.parse, message: msg } });
        return;
      }
      send(res, 200, await handle(sponsor, body, log));
    })();
  });
}
