"use client";
import { useState } from "react";
import type { SessionGrant } from "@agentrail/sdk";
import type { Address } from "viem";
import { formatMoney } from "../lib/format";
import type { TokenMeta } from "../lib/index-types";
import { pageMessages } from "../lib/messages-pages";
import { parseAmount, parseGrant, x402Budget, type Errors, type GrantForm } from "../lib/policy";
import { Button } from "./Button";
import { Checkbox, Input, Textarea } from "./Field";
import { useChainNow } from "./IndexProvider";

const m = pageMessages.grant;

export const NEW_GRANT: GrantForm = {
  signer: "",
  perPayment: "1",
  daily: "10",
  count: "20",
  days: "30",
  recipients: "",
  x402: true,
  compute: false,
};

/** The limits of one agent key. Calls other than buying compute jobs are not editable here and are kept as they are. */
export function GrantFields({
  account,
  token,
  marketplace,
  initial,
  calls,
  lockSigner,
  onReview,
}: {
  account: Address;
  token: TokenMeta;
  marketplace: Address | null;
  initial: GrantForm;
  calls: SessionGrant["calls"];
  lockSigner: boolean;
  onReview: (g: SessionGrant) => void;
}) {
  const [form, setForm] = useState(initial);
  const [errors, setErrors] = useState<Errors<GrantForm>>({});
  const now = useChainNow();

  const text = (k: Exclude<keyof GrantForm, "x402" | "compute">) => {
    const e = errors[k];
    return {
      name: k,
      value: form[k],
      onChange: (ev: { target: { value: string } }) => {
        setForm({ ...form, [k]: ev.target.value });
      },
      ...(e === undefined ? {} : { error: pageMessages.fieldErrors[e] }),
    };
  };

  const per = parseAmount(form.perPayment, token.decimals);
  const daily = parseAmount(form.daily, token.decimals);
  const count = Number(form.count);
  const limit =
    form.x402 && typeof per === "bigint" && typeof daily === "bigint" && Number.isInteger(count) && count > 0
      ? x402Budget(per, daily, count)
      : null;

  return (
    <form
      noValidate
      data-testid="grant-form"
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        const r = parseGrant(form, { account, token, marketplace, now, calls });
        setErrors(r.ok ? {} : r.errors);
        if (r.ok) onReview(r.grant);
      }}
    >
      <Input
        label={m.signer}
        hint={m.signerHint}
        readOnly={lockSigner}
        spellCheck={false}
        autoComplete="off"
        {...text("signer")}
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <Input label={`${m.perPayment} (${token.symbol})`} inputMode="decimal" {...text("perPayment")} />
        <Input label={`${m.daily} (${token.symbol})`} inputMode="decimal" {...text("daily")} />
        <Input label={m.count} inputMode="numeric" {...text("count")} />
        <Input label={m.days} inputMode="numeric" {...text("days")} />
      </div>
      <Textarea label={m.recipients} hint={m.recipientsHint} {...text("recipients")} />
      <div>
        <Checkbox
          label={m.x402}
          name="x402"
          checked={form.x402}
          onChange={(e) => {
            setForm({ ...form, x402: e.target.checked });
          }}
        />
        {limit !== null && (
          <p className="text-xs text-text-tertiary" data-testid="x402-limit">
            {m.x402Budget(
              formatMoney(limit.each.toString(), token.decimals),
              count,
              formatMoney(limit.day.toString(), token.decimals),
              token.symbol,
            )}
          </p>
        )}
      </div>
      {marketplace !== null && (
        <div>
          <Checkbox
            label={m.compute}
            name="compute"
            checked={form.compute}
            onChange={(e) => {
              setForm({ ...form, compute: e.target.checked });
            }}
          />
          <p className="text-xs text-text-tertiary">{m.computeHint}</p>
        </div>
      )}
      <Button type="submit" variant="primary" data-testid="review-grant">
        {pageMessages.policy.review}
      </Button>
    </form>
  );
}
