import type { Server } from "node:http";
import { getAddress, isAddress, numberToHex, type Address } from "viem";
import {
  createJsonRpcServer,
  dispatch,
  JSONRPC_ERRORS,
  RpcError,
  type DispatchOptions,
  type Logger,
} from "../common/jsonrpc.js";
import { InvalidUserOpError, parseRpcUserOp } from "../common/userop.js";
import { SponsorshipRefused, type PaymasterFields, type Sponsor, type SponsorContext } from "./sponsor.js";

export type { Logger } from "../common/jsonrpc.js";

/** JSON-RPC error codes used here (ERC-7677 leaves them to the service). */
export const RPC_ERRORS = { ...JSONRPC_ERRORS, refused: -32001 } as const;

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

function options(sponsor: Sponsor, log: Logger): DispatchOptions {
  return {
    log,
    methods: {
      pm_getPaymasterStubData: async (params) => {
        const p = parseParams(params);
        return toRpc(await sponsor.stub(p.op, p.entryPoint, p.chainId, p.ctx), false);
      },
      pm_getPaymasterData: async (params) => {
        const p = parseParams(params);
        const result = toRpc(await sponsor.sponsor(p.op, p.entryPoint, p.chainId, p.ctx), true);
        log("sponsored", { sender: p.op.sender, nonce: p.op.nonce.toString(), mode: p.ctx.mode });
        return result;
      },
      pm_sponsorAddress: () => Promise.resolve(sponsor.address),
    },
    mapError: (e) => {
      if (!(e instanceof SponsorshipRefused)) return undefined;
      log("refused", { reason: e.message });
      return new RpcError(RPC_ERRORS.refused, `sponsorship refused: ${e.message}`);
    },
  };
}

/** Dispatches one JSON-RPC request. Exported for tests. */
export function handle(sponsor: Sponsor, body: unknown, log: Logger): Promise<unknown> {
  return dispatch(body, options(sponsor, log));
}

export function createRpcServer(sponsor: Sponsor, log: Logger): Server {
  return createJsonRpcServer({
    ...options(sponsor, log),
    health: () => ({ ok: true, sponsor: sponsor.address }),
  });
}
