import {
  agentAccountAbi,
  computeMarketplaceAbi,
  passkeyValidatorAbi,
  sessionKeyValidatorAbi,
  getCounterfactualAddress,
  spendGuardHookAbi,
} from "@agentrail/sdk";
import {
  createPublicClient,
  erc20Abi,
  getAddress,
  http,
  isAddressEqual,
  zeroAddress,
  type Address,
  type Hex,
  type PublicClient,
} from "viem";
import type { AdminResponse, GrantScope, SetupResponse } from "../lib/types";
import { grantFromHandleOps, type Modules } from "../lib/policy";
import type { Deployment } from "./config";
import type { Account, AccountLive, TokenMeta } from "../lib/index-types";
import type { ChainFacts, OwnerResponse } from "../lib/types";

/** Reads the console needs from the chain (ADR-043). Every value shown on the page comes from here or the API. */
export class ChainReader {
  readonly client: PublicClient;
  private readonly assets = new Map<Address, { symbol: string; decimals: number }>();
  private chainId: number | undefined;

  constructor(rpcUrl: string) {
    this.client = createPublicClient({ transport: http(rpcUrl, { timeout: 5_000 }), cacheTime: 0 });
  }

  async getChainId(): Promise<number> {
    this.chainId ??= await this.client.getChainId();
    return this.chainId;
  }

  async facts(account: Address, asset: Address): Promise<ChainFacts> {
    const [owner, paused, meta] = await Promise.all([
      this.ownerValidator(account),
      this.client
        .readContract({ address: account, abi: agentAccountAbi, functionName: "isPaused" })
        .catch(() => null),
      this.asset(asset),
    ]);
    return { ownerValidator: owner, paused, asset: meta };
  }

  async owner(account: Address): Promise<OwnerResponse | null> {
    const validator = await this.ownerValidator(account);
    if (validator === null) return null;
    const pk = await this.client.readContract({
      address: validator,
      abi: passkeyValidatorAbi,
      functionName: "passkeyOf",
      args: [account],
    });
    return {
      chainId: await this.getChainId(),
      account: getAddress(account),
      ownerValidator: validator,
      passkey: { x: pk.x, y: pk.y, requireUV: pk.requireUV },
    };
  }

  private async ownerValidator(account: Address): Promise<Address | null> {
    try {
      return await this.client.readContract({
        address: account,
        abi: agentAccountAbi,
        functionName: "ownerValidator",
      });
    } catch {
      return null; // no code, or not an AgentRail account
    }
  }

  private async asset(asset: Address): Promise<{ symbol: string; decimals: number } | null> {
    const known = this.assets.get(asset);
    if (known !== undefined) return known;
    try {
      const [symbol, decimals] = await Promise.all([
        this.client.readContract({ address: asset, abi: erc20Abi, functionName: "symbol" }),
        this.client.readContract({ address: asset, abi: erc20Abi, functionName: "decimals" }),
      ]);
      const meta = { symbol, decimals };
      this.assets.set(asset, meta);
      return meta;
    } catch {
      return null;
    }
  }

  /** The token at `address`, or the one the marketplace at `address` is paid in. */
  async tokenOf(address: Address): Promise<TokenMeta | null> {
    const direct = await this.asset(address);
    if (direct !== null) return { address, ...direct };
    try {
      const token = await this.client.readContract({
        address,
        abi: computeMarketplaceAbi,
        functionName: "token",
      });
      const meta = await this.asset(token);
      return meta === null ? null : { address: token, ...meta };
    } catch {
      return null;
    }
  }

  /** Pause state, balances and trailing-24h spending of an account, all read at one block. */
  async live(a: Account): Promise<AccountLive> {
    const blockNumber = await this.client.getBlockNumber();
    const assets = [...new Set([...a.caps.map((c) => c.asset), ...a.sessions.map((s) => s.token)])];
    const [paused, tokens, capSpent, sessionSpent] = await Promise.all([
      this.client.readContract({
        address: a.account,
        abi: agentAccountAbi,
        functionName: "isPaused",
        blockNumber,
      }),
      Promise.all(
        assets.map(async (address) => {
          const meta = await this.asset(address);
          if (meta === null) return null; // native ETH (address 0) or not a token
          const balance = await this.client.readContract({
            address,
            abi: erc20Abi,
            functionName: "balanceOf",
            args: [a.account],
            blockNumber,
          });
          return { address, ...meta, balance: balance.toString() };
        }),
      ),
      Promise.all(
        a.caps.map((c) =>
          this.client
            .readContract({
              address: c.hook,
              abi: spendGuardHookAbi,
              functionName: "spentInWindow",
              args: [a.account, c.asset],
              blockNumber,
            })
            .then(([sum]) => sum.toString())
            .catch(() => null),
        ),
      ),
      Promise.all(
        a.sessions.map((s) =>
          this.client
            .readContract({
              address: s.validator,
              abi: sessionKeyValidatorAbi,
              functionName: "spentInWindow",
              args: [a.account, s.signer],
              blockNumber,
            })
            .then(([sum, count]) => ({ amount: sum.toString(), count: Number(count) }))
            .catch(() => null),
        ),
      ),
    ]);
    return {
      block: Number(blockNumber),
      paused,
      tokens: tokens.filter((t) => t !== null),
      capSpent,
      sessionSpent,
    };
  }

  /** Null: not an AgentRail account with this deployment's owner validator, so the console can't change it. */
  async admin(account: Address, d: Deployment): Promise<AdminResponse | null> {
    const validator = await this.ownerValidator(account);
    if (validator === null || !isAddressEqual(validator, d.passkeyValidator)) return null;
    const at = { address: account, abi: agentAccountAbi } as const;
    const [pk, paused, hook, sessionsInstalled, token] = await Promise.all([
      this.client.readContract({
        address: validator,
        abi: passkeyValidatorAbi,
        functionName: "passkeyOf",
        args: [account],
      }),
      this.client.readContract({ ...at, functionName: "isPaused" }),
      this.client.readContract({ ...at, functionName: "hook" }),
      this.client.readContract({
        ...at,
        functionName: "isModuleInstalled",
        args: [1n, d.sessionValidator, "0x"],
      }),
      this.token(d),
    ]);
    return {
      chainId: d.chainId,
      account: getAddress(account),
      modules: modulesOf(d),
      marketplace: d.marketplace,
      token,
      owner: { x: pk.x, y: pk.y },
      paused,
      hook: isAddressEqual(hook, zeroAddress)
        ? "none"
        : isAddressEqual(hook, d.spendGuardHook)
          ? "spend_guard"
          : "other",
      sessionsInstalled,
    };
  }

  async setup(ownerInitData: Hex, d: Deployment): Promise<SetupResponse> {
    const account = await getCounterfactualAddress(this.client, d.factory, ownerInitData, 0n);
    const [code, token] = await Promise.all([this.client.getCode({ address: account }), this.token(d)]);
    return { chainId: d.chainId, modules: modulesOf(d), token, account, deployed: (code ?? "0x") !== "0x" };
  }

  /** Payees and calls of each live key. Left out when the grant can't be found or the contract disagrees with it. */
  async scopes(a: Account, d: Deployment): Promise<GrantScope[]> {
    const found = await Promise.all(
      a.sessions
        .filter((s) => s.state !== "revoked" && isAddressEqual(s.validator, d.sessionValidator))
        .map(async (s) => {
          const tx = await this.client.getTransaction({ hash: s.enabledTx });
          const g = grantFromHandleOps(tx.input, a.account, s.signer, d);
          if (g === null) return null;
          const at = { address: s.validator, abi: sessionKeyValidatorAbi } as const;
          const allowed = await Promise.all([
            ...g.recipients.map((r) =>
              this.client.readContract({
                ...at,
                functionName: "isRecipientAllowed",
                args: [a.account, s.signer, r],
              }),
            ),
            ...g.calls.map((c) =>
              this.client.readContract({
                ...at,
                functionName: "isCallAllowed",
                args: [a.account, s.signer, c.target, c.selector],
              }),
            ),
          ]);
          return allowed.every(Boolean)
            ? { signer: s.signer, recipients: g.recipients, calls: g.calls }
            : null;
        }),
    );
    return found.filter((g) => g !== null);
  }

  async token(d: Deployment): Promise<TokenMeta> {
    const meta = await this.asset(d.token);
    if (meta === null) throw new Error("deployment token is not readable");
    return { address: d.token, ...meta };
  }
}

export const modulesOf = (d: Deployment): Modules => ({
  factory: d.factory,
  passkeyValidator: d.passkeyValidator,
  sessionValidator: d.sessionValidator,
  spendGuardHook: d.spendGuardHook,
});
