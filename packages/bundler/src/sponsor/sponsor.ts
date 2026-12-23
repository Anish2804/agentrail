import { isAddressEqual, type Address, type Hex, type LocalAccount, type PublicClient } from "viem";
import { entryPoint07Abi } from "viem/account-abstraction";
import {
  agentAccountAbi,
  agentPaymasterAbi,
  DUMMY_SPONSOR_SIGNATURE,
  encodePaymasterData,
  maxCostOf,
  mockUSDCAbi,
  PaymasterMode,
  sessionKeyValidatorAbi,
  sponsorshipTypedData,
  tokenCost,
  type Sponsorship,
  type UserOp,
} from "@agentrail/sdk";
import type { SponsorConfig } from "./config.js";
import {
  checkSender,
  decodeSessionCalls,
  evaluateSession,
  pendingTotals,
  recordSponsored,
  strike,
  tokenSpend,
  type Decision,
  type SenderState,
  type SessionState,
  type WindowState,
} from "./policy.js";
import type { SponsorStore } from "./store.js";

/** 0.2.0: deployed on Base Sepolia before owner recovery (ADR-055). */
export const ACCOUNT_IDS: readonly string[] = [
  "agentrail.agentaccount.0.3.0",
  "agentrail.agentaccount.0.2.0",
];

/** ERC-7677 context accepted by this sponsor. */
export interface SponsorContext {
  readonly mode: "sponsored" | "token";
  /** Session key address for agent (executeUserOp) ops: whose rolling window is mirrored (T10). */
  readonly sessionSigner?: Address;
}

/** ERC-7677 result for EntryPoint v0.7. */
export interface PaymasterFields {
  readonly paymaster: Address;
  readonly paymasterData: Hex;
  readonly paymasterVerificationGasLimit: bigint;
  readonly paymasterPostOpGasLimit: bigint;
}

export class SponsorshipRefused extends Error {}

/** What the chain says about the session of an agent op, all at one block. */
interface SessionOp {
  readonly signer: Address;
  readonly session: SessionState;
  readonly onChain: WindowState;
  readonly nextNonce: bigint;
  readonly spend: bigint;
}

function must(d: Decision): void {
  if (!d.ok) throw new SponsorshipRefused(d.reason);
}

/**
 * Signs AgentPaymaster sponsorships after its own checks (THREAT_MODEL T7, T10):
 * sender is an AgentRail account (or our factory deploys it), per-sender rate limits, a cooldown after a sponsored
 * op failed in execution, the paymaster's per-op cost cap and pause, and for agent (session) ops a mirror of the
 * session's rolling window so an op that would hit the daily cap in execution is never sponsored.
 */
export class Sponsor {
  readonly #knownAccounts = new Set<string>();

  constructor(
    private readonly cfg: SponsorConfig,
    private readonly client: PublicClient,
    private readonly signer: LocalAccount,
    private readonly store: SponsorStore,
    private readonly clock: () => Promise<number> = async () => Number((await client.getBlock()).timestamp),
  ) {}

  get address(): Address {
    return this.signer.address;
  }

  /** pm_getPaymasterStubData: same static checks, placeholder signature, no rate-limit charge. */
  async stub(
    op: UserOp,
    entryPoint: Address,
    chainId: number,
    ctx: SponsorContext,
  ): Promise<PaymasterFields> {
    this.#checkRequest(entryPoint, chainId);
    await this.#checkSender(op);
    const now = await this.clock();
    const s = this.#sponsorship(ctx, now);
    const fields = this.#gas(ctx);
    return {
      paymaster: this.cfg.paymaster,
      paymasterData: encodePaymasterData(s, DUMMY_SPONSOR_SIGNATURE),
      ...fields,
    };
  }

  /** pm_getPaymasterData: every check, then the signed sponsorship over the final op. */
  async sponsor(
    op: UserOp,
    entryPoint: Address,
    chainId: number,
    ctx: SponsorContext,
  ): Promise<PaymasterFields> {
    this.#checkRequest(entryPoint, chainId);
    await this.#checkSender(op);
    const now = await this.clock();
    must(checkSender(await this.store.read(op.sender), this.cfg, now)); // cheap refusal; decided again below

    const gas = this.#gas(ctx);
    const full: UserOp = { ...op, paymaster: this.cfg.paymaster, ...gas };
    const [cfgOnChain, paused] = await Promise.all([
      this.client.readContract({
        address: this.cfg.paymaster,
        abi: agentPaymasterAbi,
        functionName: "config",
      }),
      this.client.readContract({
        address: this.cfg.paymaster,
        abi: agentPaymasterAbi,
        functionName: "paused",
      }),
    ]);
    if (paused) throw new SponsorshipRefused("paymaster is paused");
    const maxCost = maxCostOf(full);
    if (maxCost > cfgOnChain.maxCostPerOp)
      throw new SponsorshipRefused(`maxCost ${maxCost} wei above the per-op cap ${cfgOnChain.maxCostPerOp}`);

    const agentOp = await this.#readSession(full, ctx);
    const s = this.#sponsorship(ctx, now);
    if (s.mode === PaymasterMode.Token) await this.#checkTokenFunds(full, s, cfgOnChain.postOpOverheadGas);

    // Checked and recorded in one step and before the signature exists: neither a second request at the same time nor
    // a crash can hand out a sponsorship that is not counted.
    await this.store.update(op.sender, (state) => ({
      state: this.#admit(state, op.nonce, agentOp, now, s.validUntil),
      result: undefined,
    }));
    const signature = await this.signer.signTypedData(
      sponsorshipTypedData({
        op: full,
        paymaster: this.cfg.paymaster,
        chainId: this.cfg.chainId,
        sponsorship: s,
      }),
    );
    return { paymaster: this.cfg.paymaster, paymasterData: encodePaymasterData(s, signature), ...gas };
  }

  /** Called by the event watcher when one of our sponsored ops failed in execution (T10 residual). */
  async strike(sender: Address, at: number): Promise<void> {
    await this.store.update(sender, (state) => ({
      state: strike(state, at, this.cfg.strikeCooldownSeconds),
      result: undefined,
    }));
  }

  /** The sender's record with this op added; throws if the op must not be sponsored. */
  #admit(
    state: SenderState,
    nonce: bigint,
    agentOp: SessionOp | undefined,
    now: number,
    expiresAt: number,
  ): SenderState {
    must(checkSender(state, this.cfg, now));
    if (agentOp === undefined) return recordSponsored(state, now);
    const { signer, session, onChain, nextNonce, spend } = agentOp;
    const pending = pendingTotals(state, signer, now, nextNonce);
    must(evaluateSession({ session, onChain, pending, spend, now }));
    return recordSponsored(state, now, { session: signer.toLowerCase(), nonce, spend, expiresAt });
  }

  #checkRequest(entryPoint: Address, chainId: number): void {
    if (!isAddressEqual(entryPoint, this.cfg.entryPoint))
      throw new SponsorshipRefused(`unsupported EntryPoint ${entryPoint}`);
    if (chainId !== this.cfg.chainId) throw new SponsorshipRefused(`unsupported chain ${chainId}`);
  }

  async #checkSender(op: UserOp): Promise<void> {
    if (op.factory !== undefined) {
      if (!isAddressEqual(op.factory, this.cfg.factory))
        throw new SponsorshipRefused("initCode must use the AgentRail factory");
      return;
    }
    const key = op.sender.toLowerCase();
    if (this.#knownAccounts.has(key)) return;
    let id: string;
    try {
      id = await this.client.readContract({
        address: op.sender,
        abi: agentAccountAbi,
        functionName: "accountId",
      });
    } catch {
      throw new SponsorshipRefused("sender is not a deployed AgentRail account");
    }
    if (!ACCOUNT_IDS.includes(id)) throw new SponsorshipRefused(`sender is not an AgentRail account (${id})`);
    this.#knownAccounts.add(key);
  }

  async #readSession(op: UserOp, ctx: SponsorContext): Promise<SessionOp | undefined> {
    const calls = decodeSessionCalls(op.callData);
    if (calls === null) return undefined; // owner op (execute / admin): not a session op
    if (ctx.sessionSigner === undefined)
      throw new SponsorshipRefused("agent ops need context.sessionSigner (T10 mirror)");
    const account = op.sender;
    const signer = ctx.sessionSigner;
    const v = this.cfg.sessionValidator;
    // One block for all reads: an op mined between two of them would be neither pending nor in the window.
    const blockNumber = await this.client.getBlockNumber({ cacheTime: 0 });
    const [s, active, win, nextNonce] = await Promise.all([
      this.client.readContract({
        address: v,
        abi: sessionKeyValidatorAbi,
        functionName: "sessionOf",
        args: [account, signer],
        blockNumber,
      }),
      this.client.readContract({
        address: v,
        abi: sessionKeyValidatorAbi,
        functionName: "isSessionActive",
        args: [account, signer],
        blockNumber,
      }),
      this.client.readContract({
        address: v,
        abi: sessionKeyValidatorAbi,
        functionName: "spentInWindow",
        args: [account, signer],
        blockNumber,
      }),
      this.client.readContract({
        address: this.cfg.entryPoint,
        abi: entryPoint07Abi,
        functionName: "getNonce",
        args: [account, op.nonce >> 64n],
        blockNumber,
      }),
    ]);
    return {
      signer,
      session: {
        active,
        validAfter: s.validAfter,
        validUntil: s.validUntil,
        dailyLimit: s.dailyLimit,
        maxTxPerDay: s.maxTxPerDay,
      },
      onChain: { sum: win[0], count: Number(win[1]) },
      nextNonce,
      spend: tokenSpend(calls, s.token),
    };
  }

  async #checkTokenFunds(op: UserOp, s: Sponsorship, postOpOverheadGas: number): Promise<void> {
    const extraGas = BigInt(postOpOverheadGas) + (op.callGasLimit + (op.paymasterPostOpGasLimit ?? 0n)) / 10n;
    const prefund = tokenCost(maxCostOf(op) + extraGas * op.maxFeePerGas, s.tokenPerNative);
    const [allowance, balance] = await Promise.all([
      this.client.readContract({
        address: this.cfg.token,
        abi: mockUSDCAbi,
        functionName: "allowance",
        args: [op.sender, this.cfg.paymaster],
      }),
      this.client.readContract({
        address: this.cfg.token,
        abi: mockUSDCAbi,
        functionName: "balanceOf",
        args: [op.sender],
      }),
    ]);
    if (allowance < prefund)
      throw new SponsorshipRefused(`token allowance ${allowance} below the prefund ${prefund}`);
    if (balance < prefund)
      throw new SponsorshipRefused(`token balance ${balance} below the prefund ${prefund}`);
  }

  #sponsorship(ctx: SponsorContext, now: number): Sponsorship {
    const token = ctx.mode === "token";
    return {
      mode: token ? PaymasterMode.Token : PaymasterMode.Sponsored,
      tokenPerNative: token ? this.cfg.tokenPerNative : 0n,
      validAfter: 0,
      validUntil: now + this.cfg.ttlSeconds,
    };
  }

  #gas(
    ctx: SponsorContext,
  ): Pick<PaymasterFields, "paymasterVerificationGasLimit" | "paymasterPostOpGasLimit"> {
    return ctx.mode === "token"
      ? {
          paymasterVerificationGasLimit: this.cfg.pmVerificationGasToken,
          paymasterPostOpGasLimit: this.cfg.pmPostOpGasToken,
        }
      : { paymasterVerificationGasLimit: this.cfg.pmVerificationGasSponsored, paymasterPostOpGasLimit: 0n };
  }
}
