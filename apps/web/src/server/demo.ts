import { agentAccountAbi, ENTRYPOINT_V07, mockUSDCAbi, sessionKeyValidatorAbi } from "@agentrail/sdk";
import {
  encodeFunctionData,
  getAddress,
  isAddressEqual,
  parseEventLogs,
  toHex,
  type Address,
  type Hex,
  type PublicClient,
} from "viem";
import { entryPoint07Abi, toPackedUserOperation } from "viem/account-abstraction";
import type { ArenaState, Attempt, Outcome } from "../lib/attacks";
import type { TokenMeta } from "../lib/index-types";
import type { Deployment } from "./config";
import { modulesOf } from "./chain";
import { rpc, RpcFailure } from "./rpc";

/** Where a demo agent may pay: nobody's key, the same payee the local x402 demo uses. */
export const SHOP: Address = "0x00000000000000000000000000000000005E7A5A";
const FUND = 20_000_000n;
const GAS = 4_000_000n;
const ANVIL = 31337;

/** Local demo actions (ADR-053): test money and the attacker's transactions. They use accounts that only Anvil has
 *  unlocked, so this class holds no key and can do nothing on any other chain. */
export class Demo {
  private constructor(
    private readonly client: PublicClient,
    private readonly rpcUrl: string,
    private readonly d: Deployment,
    private readonly attacker: Address,
  ) {}

  /** Null unless the node is Anvil on the local chain id. */
  static async open(client: PublicClient, rpcUrl: string, d: Deployment): Promise<Demo | null> {
    if (d.chainId !== ANVIL) return null;
    const [version, accounts] = await Promise.all([
      rpc<string>(rpcUrl, "web3_clientVersion", []),
      rpc<Address[]>(rpcUrl, "eth_accounts", []),
    ]);
    const attacker = accounts.at(-1); // the first ones deploy, bundle, sponsor and settle
    if (!version.startsWith("anvil/") || attacker === undefined) return null;
    return new Demo(client, rpcUrl, d, getAddress(attacker));
  }

  private send(from: Address, to: Address, data: Hex): Promise<Hex> {
    // explicit gas: an attack that will revert must still be mined
    return rpc<Hex>(this.rpcUrl, "eth_sendTransaction", [{ from, to, data, gas: toHex(GAS) }]);
  }

  /** Tops the account up to 20 test USDC. */
  async fund(account: Address): Promise<{ balance: string }> {
    const token = { address: this.d.token, abi: mockUSDCAbi } as const;
    const [balance, minter] = await Promise.all([
      this.client.readContract({ ...token, functionName: "balanceOf", args: [account] }),
      this.client.readContract({ ...token, functionName: "owner" }),
    ]);
    if (balance >= FUND) return { balance: balance.toString() };
    const data = encodeFunctionData({
      abi: mockUSDCAbi,
      functionName: "mint",
      args: [account, FUND - balance],
    });
    const hash = await this.send(minter, this.d.token, data);
    const r = await this.client.waitForTransactionReceipt({ hash, pollingInterval: 100 });
    if (r.status !== "success") throw new Error("mint reverted");
    return { balance: FUND.toString() };
  }

  async state(account: Address, signer: Address, token: TokenMeta): Promise<ArenaState> {
    const usdc = { address: this.d.token, abi: mockUSDCAbi } as const;
    const v = { address: this.d.sessionValidator, abi: sessionKeyValidatorAbi } as const;
    const block = await this.client.getBlock();
    const at = { blockNumber: block.number };
    const [nonce, balance, session, spent, x402Max, x402Domain, live, paused] = await Promise.all([
      this.client.readContract({
        ...at,
        address: ENTRYPOINT_V07,
        abi: entryPoint07Abi,
        functionName: "getNonce",
        args: [account, 0n],
      }),
      this.client.readContract({ ...at, ...usdc, functionName: "balanceOf", args: [account] }),
      this.client.readContract({ ...at, ...v, functionName: "sessionOf", args: [account, signer] }),
      this.client.readContract({ ...at, ...v, functionName: "spentInWindow", args: [account, signer] }),
      this.client.readContract({ ...at, ...v, functionName: "x402PerPaymentCap", args: [account, signer] }),
      this.client.readContract({ ...at, ...usdc, functionName: "DOMAIN_SEPARATOR" }),
      this.client.readContract({ ...at, ...v, functionName: "isSessionActive", args: [account, signer] }),
      this.client.readContract({ ...at, address: account, abi: agentAccountAbi, functionName: "isPaused" }),
    ]);
    const slots = await Promise.all(
      Array.from({ length: Math.min(session.maxTxPerDay, 16) }, async (_, index) => {
        const n = await this.client.readContract({
          ...at,
          ...v,
          functionName: "x402Nonce",
          args: [account, signer, block.timestamp / 86_400n, BigInt(index)],
        });
        const used = await this.client.readContract({
          ...at,
          ...usdc,
          functionName: "authorizationState",
          args: [account, n],
        });
        return used ? null : { index, nonce: n };
      }),
    );
    return {
      chainId: this.d.chainId,
      modules: modulesOf(this.d),
      token,
      account,
      signer,
      shop: SHOP,
      attacker: this.attacker,
      time: Number(block.timestamp),
      nonce: nonce.toString(),
      balance: balance.toString(),
      maxPerTx: session.maxPerTx.toString(),
      dailyLimit: session.dailyLimit.toString(),
      spent: spent[0].toString(),
      x402Max: x402Max.toString(),
      x402Domain,
      slot: slots.find((s) => s !== null) ?? null,
      active: live && !paused,
    };
  }

  /** Sends the attempt as the attacker would: their own transaction, straight to the contract. */
  async attack(a: Attempt): Promise<Outcome> {
    const [to, data] =
      a.kind === "op"
        ? [
            ENTRYPOINT_V07,
            encodeFunctionData({
              abi: entryPoint07Abi,
              functionName: "handleOps",
              args: [[toPackedUserOperation(a.op)], this.attacker],
            }),
          ]
        : [
            this.d.token,
            encodeFunctionData({
              abi: mockUSDCAbi,
              functionName: "transferWithAuthorization",
              args: [
                a.authorization.from,
                a.authorization.to,
                a.authorization.value,
                a.authorization.validAfter,
                a.authorization.validBefore,
                a.authorization.nonce,
                a.signature,
              ],
            }),
          ];
    const victim = a.kind === "op" ? a.op.sender : a.authorization.from;
    const hash = await this.send(this.attacker, to, data);
    const receipt = await this.client.waitForTransactionReceipt({ hash, pollingInterval: 100 });
    const ops = parseEventLogs({
      abi: entryPoint07Abi,
      eventName: ["UserOperationEvent", "UserOperationRevertReason"],
      logs: receipt.logs.filter((l) => isAddressEqual(l.address, ENTRYPOINT_V07)),
    });
    const inner = ops.find((e) => e.eventName === "UserOperationEvent");
    const reason = ops.find((e) => e.eventName === "UserOperationRevertReason");
    const mined = receipt.status === "success";
    const wentThrough = mined && (a.kind === "x402" || inner?.args.success === true);
    const moved = parseEventLogs({ abi: mockUSDCAbi, eventName: "Transfer", logs: receipt.logs }).filter(
      (l) => isAddressEqual(l.address, this.d.token) && isAddressEqual(l.args.from, victim),
    );
    const sum = (to_: Address) =>
      moved
        .filter((l) => isAddressEqual(l.args.to, to_))
        .reduce((n, l) => n + l.args.value, 0n)
        .toString();
    return {
      tx: hash,
      block: Number(receipt.blockNumber),
      wentThrough,
      toShop: sum(SHOP),
      // everything that left for anyone but the shop counts as stolen
      toAttacker: moved
        .filter((l) => !isAddressEqual(l.args.to, SHOP))
        .reduce((n, l) => n + l.args.value, 0n)
        .toString(),
      revert: wentThrough
        ? null
        : mined
          ? (reason?.args.revertReason ?? "0x")
          : await this.reason(to, data, receipt.blockNumber),
    };
  }

  /** A receipt has no revert data: the same call on the state right before it does. */
  private async reason(to: Address, data: Hex, block: bigint): Promise<Hex> {
    try {
      await rpc(this.rpcUrl, "eth_call", [
        { from: this.attacker, to, data, gas: toHex(GAS) },
        toHex(block - 1n),
      ]);
      return "0x";
    } catch (e) {
      if (!(e instanceof RpcFailure)) throw e;
      return typeof e.data === "string" && /^0x([0-9a-f]{2})*$/i.test(e.data) ? (e.data as Hex) : "0x";
    }
  }
}
