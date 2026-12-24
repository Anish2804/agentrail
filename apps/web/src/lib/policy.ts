import {
  decodeAbiParameters,
  decodeFunctionData,
  getAbiItem,
  isAddress,
  isAddressEqual,
  type Address,
  type Hex,
} from "viem";
import { entryPoint07Abi } from "viem/account-abstraction";
import {
  agentAccountAbi,
  AmountFormatError,
  encodeEnableSession,
  encodeInstallSessionValidator,
  encodeInstallSpendGuard,
  encodeRevokeSession,
  encodeSetCap,
  encodeSetPaused,
  parseUnits,
  sessionKeyValidatorAbi,
  spendGuardHookAbi,
  type AssetCap,
  type SessionGrant,
} from "@agentrail/sdk";

/** The contracts the console may configure. */
export interface Modules {
  readonly factory: Address;
  readonly passkeyValidator: Address;
  readonly sessionValidator: Address;
  readonly spendGuardHook: Address;
}

/** Every owner change the console can make. Nothing else is encoded by the page or relayed by its server. */
export type Change =
  | { readonly kind: "pause" }
  | { readonly kind: "unpause" }
  | { readonly kind: "install_caps"; readonly caps: readonly AssetCap[] }
  | { readonly kind: "set_cap"; readonly cap: AssetCap }
  /** `install`: the account has no agent keys yet, so the validator is installed with this first one. */
  | { readonly kind: "grant"; readonly install: boolean; readonly grant: SessionGrant }
  | { readonly kind: "revoke"; readonly signer: Address };

export function encodeChange(c: Change, m: Modules): Hex {
  switch (c.kind) {
    case "pause":
      return encodeSetPaused(true);
    case "unpause":
      return encodeSetPaused(false);
    case "install_caps":
      return encodeInstallSpendGuard(m.spendGuardHook, c.caps);
    case "set_cap":
      return encodeSetCap(m.spendGuardHook, c.cap);
    case "grant":
      return c.install
        ? encodeInstallSessionValidator(m.sessionValidator, c.grant)
        : encodeEnableSession(m.sessionValidator, c.grant);
    case "revoke":
      return encodeRevokeSession(m.sessionValidator, c.signer);
  }
}

const grantInputs = getAbiItem({ abi: sessionKeyValidatorAbi, name: "enableSession" }).inputs;

function parseChange(callData: Hex, m: Modules): Change | null {
  const outer = decodeFunctionData({ abi: agentAccountAbi, data: callData });
  if (outer.functionName === "setPaused") return { kind: outer.args[0] ? "pause" : "unpause" };
  if (outer.functionName === "installModule") {
    const [type, module, init] = outer.args;
    if (type === 4n && isAddressEqual(module, m.spendGuardHook)) {
      const [assets, caps] = decodeAbiParameters([{ type: "address[]" }, { type: "uint128[]" }], init);
      return { kind: "install_caps", caps: assets.map((asset, i) => ({ asset, cap: caps[i] ?? 0n })) };
    }
    if (type === 1n && isAddressEqual(module, m.sessionValidator)) {
      const [signer, config, recipients, calls] = decodeAbiParameters(grantInputs, init);
      return { kind: "grant", install: true, grant: { signer, config, recipients, calls } };
    }
    return null;
  }
  if (outer.functionName !== "configureModule") return null;
  const [module, data] = outer.args;
  if (isAddressEqual(module, m.spendGuardHook)) {
    const inner = decodeFunctionData({ abi: spendGuardHookAbi, data });
    return inner.functionName === "setCap"
      ? { kind: "set_cap", cap: { asset: inner.args[0], cap: inner.args[1] } }
      : null;
  }
  if (!isAddressEqual(module, m.sessionValidator)) return null;
  const inner = decodeFunctionData({ abi: sessionKeyValidatorAbi, data });
  if (inner.functionName === "revokeSession") return { kind: "revoke", signer: inner.args[0] };
  if (inner.functionName !== "enableSession") return null;
  const [signer, config, recipients, calls] = inner.args;
  return { kind: "grant", install: false, grant: { signer, config, recipients, calls } };
}

/** What `callData` does, or null when it is not exactly one of the console's changes. The page shows this, never the
 *  form's values, so what the owner reads is what the passkey signs. */
export function decodeChange(callData: Hex, m: Modules): Change | null {
  try {
    const c = parseChange(callData, m);
    // canonical only: no trailing or oddly encoded bytes that the review would not show
    return c !== null && encodeChange(c, m).toLowerCase() === callData.toLowerCase() ? c : null;
  } catch {
    return null;
  }
}

/** The grant of `signer` in a `handleOps` transaction (recipients and calls are not enumerable on-chain). */
export function grantFromHandleOps(
  input: Hex,
  account: Address,
  signer: Address,
  m: Modules,
): SessionGrant | null {
  try {
    const tx = decodeFunctionData({ abi: entryPoint07Abi, data: input });
    if (tx.functionName !== "handleOps") return null;
    const grants = tx.args[0]
      .filter((op) => isAddressEqual(op.sender, account))
      .map((op) => decodeChange(op.callData, m))
      .flatMap((c) => (c?.kind === "grant" && isAddressEqual(c.grant.signer, signer) ? [c.grant] : []));
    return grants.at(-1) ?? null;
  } catch {
    return null;
  }
}

// ------------------------------------------------------------------ form

export interface GrantForm {
  readonly signer: string;
  readonly perPayment: string;
  readonly daily: string;
  readonly count: string;
  readonly days: string;
  /** One address per line (commas work too). */
  readonly recipients: string;
  readonly x402: boolean;
  /** Buy jobs on the compute marketplace: it becomes a payee and `createJob` an allowed call, always both. */
  readonly compute: boolean;
}

export type FieldError =
  | "address"
  | "own_address"
  | "amount"
  | "amount_too_large"
  | "daily_below_payment"
  | "count_range"
  | "days_range"
  | "recipients_needed"
  | "recipients_too_many"
  | "marketplace_payee"
  | "too_small_for_x402";

export type Errors<T> = Partial<Record<keyof T, FieldError>>;

const MAX_UINT128 = 2n ** 128n - 1n;
const MAX_RECIPIENTS = 64;
const DAY = 86_400;

export function parseAmount(text: string, decimals: number): bigint | FieldError {
  try {
    const v = parseUnits(text.trim(), decimals);
    if (v <= 0n) return "amount";
    return v > MAX_UINT128 ? "amount_too_large" : v;
  } catch (e) {
    if (e instanceof AmountFormatError) return "amount";
    throw e;
  }
}

function wholeNumber(text: string, max: number): number | null {
  const n = /^[0-9]{1,4}$/.test(text.trim()) ? Number(text.trim()) : 0;
  return n >= 1 && n <= max ? n : null;
}

/** Mixed case must carry the right checksum: that is how a mistyped address is noticed. */
const usable = (a: string): a is Address => isAddress(a) && !/^0x0{40}$/i.test(a);

/** Most one x402 payment can be: the contract splits the daily limit over the payment count (ADR-036). */
export function x402PaymentLimit(perPayment: bigint, daily: bigint, count: number): bigint {
  const share = daily / BigInt(count);
  return share < perPayment ? share : perPayment;
}

/** What x402 adds to a key's spending: its own budget, which neither the key's window nor the account cap counts. */
export function x402Budget(perPayment: bigint, daily: bigint, count: number): { each: bigint; day: bigint } {
  const each = x402PaymentLimit(perPayment, daily, count);
  return { each, day: each * BigInt(count) };
}

/** `ComputeMarketplace.createJob(Quote,bytes)`; the test derives it from the signature. */
export const CREATE_JOB: Hex = "0xa534ac5c";

type Calls = SessionGrant["calls"];

const isJobCall = (c: Calls[number], marketplace: Address) =>
  isAddressEqual(c.target, marketplace) && c.selector.toLowerCase() === CREATE_JOB;

/** Buying a job is a transfer to the marketplace and `createJob` in one operation (ADR-044), so a key needs both. */
export const buysCompute = (
  g: { readonly recipients: readonly Address[]; readonly calls: Calls },
  marketplace: Address | null,
): boolean =>
  marketplace !== null &&
  g.recipients.some((r) => isAddressEqual(r, marketplace)) &&
  g.calls.some((c) => isJobCall(c, marketplace));

/** The grant the form describes, or what is wrong with it. Other `calls` are kept from the key being edited. */
export function parseGrant(
  f: GrantForm,
  ctx: {
    readonly account: Address;
    readonly token: { readonly address: Address; readonly decimals: number };
    readonly now: number;
    readonly marketplace: Address | null;
    readonly calls: Calls;
  },
): { ok: true; grant: SessionGrant } | { ok: false; errors: Errors<GrantForm> } {
  const errors: Errors<GrantForm> = {};
  const signer = f.signer.trim();
  if (!usable(signer)) errors.signer = "address";
  else if (isAddressEqual(signer, ctx.account)) errors.signer = "own_address";
  const perPayment = parseAmount(f.perPayment, ctx.token.decimals);
  if (typeof perPayment === "string") errors.perPayment = perPayment;
  const daily = parseAmount(f.daily, ctx.token.decimals);
  if (typeof daily === "string") errors.daily = daily;
  else if (typeof perPayment === "bigint" && daily < perPayment) errors.daily = "daily_below_payment";
  const count = wholeNumber(f.count, 256);
  if (count === null) errors.count = "count_range";
  const days = wholeNumber(f.days, 365);
  if (days === null) errors.days = "days_range";
  const recipients = [
    ...new Map(
      f.recipients
        .split(/[\s,]+/)
        .filter((r) => r !== "")
        .map((r) => [r.toLowerCase(), r]),
    ).values(),
  ];
  const { marketplace } = ctx;
  const market = f.compute ? marketplace : null;
  if (!recipients.every(usable)) errors.recipients = "address";
  else if (recipients.some((r) => isAddressEqual(r, ctx.account))) errors.recipients = "own_address";
  // money sent there without a job is lost to the next caller, so the box is the only way to allow it
  else if (marketplace !== null && recipients.some((r) => isAddressEqual(r, marketplace)))
    errors.recipients = "marketplace_payee";
  else if (recipients.length === 0 && market === null) errors.recipients = "recipients_needed";
  else if (recipients.length + (market === null ? 0 : 1) > MAX_RECIPIENTS)
    errors.recipients = "recipients_too_many";
  if (
    f.x402 &&
    typeof perPayment === "bigint" &&
    typeof daily === "bigint" &&
    count !== null &&
    x402PaymentLimit(perPayment, daily, count) === 0n
  )
    errors.count = "too_small_for_x402";
  if (
    Object.keys(errors).length > 0 ||
    typeof perPayment === "string" ||
    typeof daily === "string" ||
    count === null ||
    days === null
  )
    return { ok: false, errors };
  return {
    ok: true,
    grant: {
      signer: signer as Address,
      config: {
        validAfter: ctx.now - 60, // the block that includes it may carry a slightly older time
        validUntil: ctx.now + days * DAY,
        token: ctx.token.address,
        maxPerTx: perPayment,
        dailyLimit: daily,
        maxTxPerDay: count,
        allow1271: f.x402,
      },
      recipients: [...(recipients as Address[]), ...(market === null ? [] : [market])],
      calls: [
        ...ctx.calls.filter((c) => marketplace === null || !isJobCall(c, marketplace)),
        ...(market === null ? [] : [{ target: market, selector: CREATE_JOB }]),
      ],
    },
  };
}
