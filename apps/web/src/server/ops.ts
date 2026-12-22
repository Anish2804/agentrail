import {
  agentAccountAbi,
  agentAccountFactoryAbi,
  dummyPasskeySignature,
  ENTRYPOINT_V07,
  maxCostOf,
  type UserOp,
} from "@agentrail/sdk";
import {
  decodeFunctionData,
  encodeFunctionData,
  parseEventLogs,
  type Address,
  type Hex,
  type PublicClient,
} from "viem";
import { entryPoint07Abi, formatUserOperationRequest } from "viem/account-abstraction";
import { decodeChange } from "../lib/policy";
import { parseUserOp, type OpRequest, type OpStatus } from "../lib/ops";
import type { Deployment } from "./config";

/** A refusal with a stable code and, when there is one, the service's own words for the technical details. */
export class OpError extends Error {
  override name = "OpError";
  constructor(
    readonly status: number,
    readonly code: string,
    readonly detail = "",
  ) {
    super(code);
  }
}

class RpcFailure extends Error {
  constructor(
    readonly rpcCode: number,
    message: string,
  ) {
    super(message);
  }
}

async function rpc<T>(url: string, method: string, params: unknown[]): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
    cache: "no-store",
    signal: AbortSignal.timeout(20_000),
  });
  const body = (await res.json()) as { result?: T; error?: { code: number; message: string } };
  if (body.error !== undefined) throw new RpcFailure(body.error.code, body.error.message);
  return body.result as T;
}

/** The console relays only its own owner changes, to its own contracts: never an `execute`, an upgrade or a module
 *  removal, whoever asks. */
export function relayable(r: OpRequest, d: Deployment): boolean {
  if (decodeChange(r.callData, d) === null) return false;
  if (r.factoryData === null) return true;
  try {
    const f = decodeFunctionData({ abi: agentAccountFactoryAbi, data: r.factoryData });
    return (
      f.functionName === "createAccount" &&
      encodeFunctionData({ abi: agentAccountFactoryAbi, functionName: "createAccount", args: f.args }) ===
        r.factoryData.toLowerCase()
    );
  } catch {
    return false;
  }
}

function bundlerError(e: unknown): OpError {
  if (!(e instanceof RpcFailure)) return new OpError(502, "bundler_unreachable");
  const m = e.message;
  if (/AA24|account signature check failed/i.test(m)) return new OpError(400, "not_owner", m);
  if (/AA25/.test(m)) return new OpError(409, "nonce_changed", m);
  if (/AA21|AA31/.test(m)) return new OpError(400, "no_gas_money", m);
  if (/revert/i.test(m)) return new OpError(400, "would_fail", m);
  return new OpError(400, "bundler_refused", m);
}

const pct = (v: string, percent: bigint, plus = 0n) => (BigInt(v) * percent) / 100n + plus;

interface Paymaster {
  paymaster: Address;
  paymasterData: Hex;
  paymasterVerificationGasLimit: Hex;
  paymasterPostOpGasLimit: Hex;
}

export class OwnerOps {
  constructor(
    private readonly client: PublicClient,
    readonly chainId: number,
    private readonly d: Deployment,
    private readonly bundlerUrl: string,
    private readonly sponsorUrl: string,
  ) {}

  /** Prices the change and asks the sponsor to pay. If it won't and the account has ETH, the account pays: the kill
   *  switch must not depend on the sponsor. */
  async prepare(r: OpRequest): Promise<UserOp> {
    if (!relayable(r, this.d)) throw new OpError(400, "change_not_allowed");
    const [nonce, block, tip, validator] = await Promise.all([
      this.client.readContract({
        address: ENTRYPOINT_V07,
        abi: entryPoint07Abi,
        functionName: "getNonce",
        args: [r.sender, 0n],
      }),
      this.client.getBlock(),
      this.client.estimateMaxPriorityFeePerGas(),
      r.factoryData !== null
        ? this.d.passkeyValidator
        : this.client.readContract({
            address: r.sender,
            abi: agentAccountAbi,
            functionName: "ownerValidator",
          }),
    ]);
    const base: UserOp = {
      sender: r.sender,
      nonce,
      callData: r.callData,
      ...(r.factoryData === null ? {} : { factory: this.d.factory, factoryData: r.factoryData }),
      callGasLimit: 0n,
      verificationGasLimit: 0n,
      preVerificationGas: 0n,
      maxFeePerGas: (block.baseFeePerGas ?? 0n) * 2n + tip,
      maxPriorityFeePerGas: tip,
      signature: dummyPasskeySignature(validator),
    };
    try {
      const stub = await this.sponsor("pm_getPaymasterStubData", base);
      const priced = await this.estimate({ ...base, ...stub });
      return { ...priced, ...(await this.sponsor("pm_getPaymasterData", priced)), signature: "0x" };
    } catch (e) {
      if (!(e instanceof OpError) || !["sponsor_refused", "sponsor_unreachable"].includes(e.code)) throw e;
      return this.selfPaid(base, e);
    }
  }

  private async selfPaid(base: UserOp, refusal: OpError): Promise<UserOp> {
    const [deposit, balance] = await Promise.all([
      this.client.readContract({
        address: ENTRYPOINT_V07,
        abi: entryPoint07Abi,
        functionName: "balanceOf",
        args: [base.sender],
      }),
      this.client.getBalance({ address: base.sender }),
    ]);
    if (deposit + balance === 0n) throw refusal;
    const op = await this.estimate(base);
    if (deposit + balance < maxCostOf(op)) throw refusal;
    return { ...op, signature: "0x" };
  }

  private async sponsor(method: string, op: UserOp) {
    try {
      const p = await rpc<Paymaster>(this.sponsorUrl, method, [
        formatUserOperationRequest(op),
        ENTRYPOINT_V07,
        `0x${this.chainId.toString(16)}`,
        { mode: "sponsored" },
      ]);
      return {
        paymaster: p.paymaster,
        paymasterData: p.paymasterData,
        paymasterVerificationGasLimit: BigInt(p.paymasterVerificationGasLimit),
        paymasterPostOpGasLimit: BigInt(p.paymasterPostOpGasLimit),
      };
    } catch (e) {
      if (e instanceof RpcFailure) throw new OpError(400, "sponsor_refused", e.message);
      throw new OpError(502, "sponsor_unreachable");
    }
  }

  private async estimate(op: UserOp): Promise<UserOp> {
    try {
      const e = await rpc<{ callGasLimit: Hex; verificationGasLimit: Hex; preVerificationGas: Hex }>(
        this.bundlerUrl,
        "eth_estimateUserOperationGas",
        [formatUserOperationRequest(op), ENTRYPOINT_V07],
      );
      // The placeholder signature fails before the P-256 check, so verification is under-measured. The margin covers
      // the Solidity verifier; unused verification gas is not charged in v0.7.
      return {
        ...op,
        callGasLimit: pct(e.callGasLimit, 120n),
        verificationGasLimit: pct(e.verificationGasLimit, 150n, 400_000n),
        preVerificationGas: pct(e.preVerificationGas, 110n),
      };
    } catch (e) {
      throw bundlerError(e);
    }
  }

  async send(v: unknown): Promise<Hex> {
    const op = parseUserOp(v);
    if (op.factory !== undefined && op.factory.toLowerCase() !== this.d.factory.toLowerCase())
      throw new OpError(400, "change_not_allowed");
    if (!relayable({ sender: op.sender, callData: op.callData, factoryData: op.factoryData ?? null }, this.d))
      throw new OpError(400, "change_not_allowed");
    try {
      return await rpc<Hex>(this.bundlerUrl, "eth_sendUserOperation", [
        formatUserOperationRequest(op),
        ENTRYPOINT_V07,
      ]);
    } catch (e) {
      throw bundlerError(e);
    }
  }

  /** The outcome from the chain's own receipt; the bundler only says which transaction to look at. */
  async status(hash: Hex): Promise<OpStatus> {
    let found;
    try {
      found = await rpc<{ receipt: { transactionHash: Hex } } | null>(
        this.bundlerUrl,
        "eth_getUserOperationReceipt",
        [hash],
      );
    } catch (e) {
      throw bundlerError(e);
    }
    if (found === null) return { state: "pending" };
    const receipt = await this.client.getTransactionReceipt({ hash: found.receipt.transactionHash });
    const ev = parseEventLogs({
      abi: entryPoint07Abi,
      eventName: "UserOperationEvent",
      logs: receipt.logs,
    }).find((l) => l.args.userOpHash === hash && l.address.toLowerCase() === ENTRYPOINT_V07.toLowerCase());
    if (ev === undefined) return { state: "pending" };
    return {
      state: ev.args.success ? "confirmed" : "reverted",
      tx: receipt.transactionHash,
      block: Number(receipt.blockNumber),
    };
  }
}
