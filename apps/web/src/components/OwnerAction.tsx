"use client";
import { useEffect, useRef, useState } from "react";
import type { Address, Hex } from "viem";
import type { TokenMeta } from "../lib/index-types";
import { errorMessage, messages } from "../lib/messages";
import { pageMessages } from "../lib/messages-pages";
import { checkPrepared, opRequest, parseOpStatus, parseUserOp, toWire, type OpTarget } from "../lib/ops";
import { PasskeyError, signWithPasskey, storedPasskey } from "../lib/passkey";
import { decodeChange, type Change } from "../lib/policy";
import { postJson, readJson, RouteError } from "../lib/request";
import { reviewChange } from "../lib/review";
import type { AdminResponse } from "../lib/types";
import { int, obj, str, WireError } from "../lib/parse";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { CheckIcon, ClockIcon, OctagonIcon } from "./icons";
import { TxHash } from "./values";

const m = pageMessages.change;
const POLL_MS = 700;

/** Who signs what, for which account. */
export interface Authority {
  readonly target: OpTarget;
  /** The passkey to ask for; undefined: this device has no stored one for the account, the browser offers its own. */
  readonly credentialId: Hex | undefined;
  readonly token: TokenMeta;
  readonly marketplace: Address | null;
  readonly hasCap: boolean;
}

export const authorityOf = (a: AdminResponse, hasCap: boolean): Authority => {
  const k = storedPasskey();
  const mine = k !== null && k.x.toLowerCase() === a.owner.x && k.y.toLowerCase() === a.owner.y;
  return {
    target: { chainId: a.chainId, account: a.account, modules: a.modules, create: null },
    credentialId: mine ? k.credentialId : undefined,
    token: a.token,
    marketplace: a.marketplace,
    hasCap,
  };
};

type Phase = "review" | "preparing" | "signing" | "sending" | "waiting" | "confirmed";
const ORDER: readonly Phase[] = ["preparing", "signing", "sending", "waiting", "confirmed"];
const STEPS = [
  [m.steps.prepare, m.preparing],
  [m.steps.sign, m.signing],
  [m.steps.send, m.sending],
  [m.steps.confirm, m.waiting],
] as const;

class Stop extends Error {
  constructor(
    readonly code: string,
    readonly detail = "",
  ) {
    super(code);
  }
}

/** Review, sign, send, wait. Each step is marked done only by its real result (DESIGN_SYSTEM.md section 5). */
export function OwnerAction({
  authority,
  change,
  replacesKey = false,
  onClose,
  onConfirmed,
}: {
  authority: Authority;
  change: Change;
  replacesKey?: boolean;
  onClose: () => void;
  onConfirmed: () => void;
}) {
  const { target, token } = authority;
  // fixed when the dialog opens: a refresh of the page behind it must not change what is being signed
  const [request] = useState(() => opRequest(target, change));
  const [phase, setPhase] = useState<Phase>("review");
  const [error, setError] = useState<{ code: string; detail: string; tx: Hex | null } | null>(null);
  const [sponsored, setSponsored] = useState<boolean | null>(null);
  const [tx, setTx] = useState<Hex | null>(null);
  const open = useRef(true);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);

  const decoded = decodeChange(request.callData, target.modules);
  const [review] = useState(() =>
    decoded === null
      ? null
      : reviewChange(decoded, {
          account: target.account,
          token,
          marketplace: authority.marketplace,
          creates: target.create !== null,
          hasCap: authority.hasCap,
          replacesKey,
        }),
  );

  const isOpen = () => open.current;

  async function run() {
    setError(null);
    setSponsored(null);
    setTx(null);
    try {
      setPhase("preparing");
      const prepared = obj(await postJson("/api/ops/prepare", request), "prepared");
      const op = parseUserOp(prepared.op);
      const checked = checkPrepared(target, request, op, int(prepared, "chainId"));
      if (!checked.ok) throw new Stop(checked.reason);
      if (!isOpen()) return;
      setSponsored(checked.sponsored);
      setPhase("signing");
      const signature = await signWithPasskey(
        checked.hash,
        target.modules.passkeyValidator,
        authority.credentialId,
      );
      if (!isOpen()) return; // closed during the prompt: treated as "don't"
      setPhase("sending");
      const hash = str(obj(await postJson("/api/ops/send", toWire({ ...op, signature })), "sent"), "hash");
      if (hash !== checked.hash) throw new Stop("bundler_refused", "the bundler returned another operation");
      setPhase("waiting");
      for (;;) {
        await new Promise((r) => setTimeout(r, POLL_MS));
        let s;
        try {
          s = parseOpStatus(await readJson(`/api/ops/${hash}`));
        } catch (e) {
          // already sent: a failed look says nothing about the outcome, so keep looking
          if (e instanceof RouteError || e instanceof WireError) s = { state: "pending" } as const;
          else throw e;
        }
        if (s.state === "pending") {
          if (isOpen()) continue;
          return;
        }
        if (s.state === "reverted") {
          setError({ code: "reverted", detail: "", tx: s.tx });
          return;
        }
        setTx(s.tx);
        setPhase("confirmed");
        onConfirmed();
        return;
      }
    } catch (e) {
      setError(describeError(e));
    }
  }

  const at = ORDER.indexOf(phase);
  const busy = phase !== "review" && phase !== "confirmed" && error === null;
  return (
    <Dialog title={review?.title ?? messages.errors.generic} onClose={onClose}>
      {review === null ? (
        <p role="alert" className="mt-4 text-sm text-block">
          {m.unreadable}
        </p>
      ) : (
        <dl className="mt-4 space-y-3" data-testid="review">
          {review.lines.map((l) => (
            <div key={l.label}>
              <dt className="text-xs text-text-tertiary">{l.label}</dt>
              {l.values.map((v) => (
                <dd key={v} className={`text-sm break-all ${l.mono ? "font-mono" : "break-words"}`}>
                  {v}
                </dd>
              ))}
            </div>
          ))}
        </dl>
      )}
      {review?.warnings.map((w) => (
        <p key={w} className="mt-3 rounded-sm bg-pending-subtle p-3 text-sm text-text-primary">
          {w}
        </p>
      ))}

      {phase !== "review" && (
        <ol className="mt-5 space-y-2 border-t border-border-subtle pt-4" aria-live="polite">
          {STEPS.map(([done, doing], i) => {
            const state = at > i ? "done" : at < i ? "todo" : error === null ? "doing" : "failed";
            return (
              <li
                key={done}
                data-state={state}
                className={`flex items-center gap-2 text-sm ${state === "todo" ? "text-text-tertiary" : "text-text-primary"}`}
              >
                <span className="flex size-4 items-center justify-center">
                  {state === "done" ? (
                    <CheckIcon />
                  ) : state === "doing" ? (
                    <ClockIcon />
                  ) : state === "failed" ? (
                    <OctagonIcon />
                  ) : null}
                </span>
                {state === "doing" ? doing : done}
              </li>
            );
          })}
          {sponsored !== null && (
            <li className="text-xs text-text-tertiary" data-testid="gas-payer" data-sponsored={sponsored}>
              {sponsored ? m.sponsored : m.ownGas}
            </li>
          )}
          {tx !== null && (
            <li data-testid="action-tx" data-tx={tx}>
              <TxHash tx={tx} />
            </li>
          )}
        </ol>
      )}

      {error !== null && (
        <div
          role="alert"
          data-testid="action-error"
          data-code={error.code}
          className="mt-4 rounded-sm bg-block-subtle p-3 text-sm text-block"
        >
          {errorMessage(error.code)}
          {error.tx !== null && <TxHash tx={error.tx} />}
          {error.detail !== "" && (
            <details className="mt-2 text-text-secondary">
              <summary className="cursor-pointer">{messages.common.details}</summary>
              <p className="mt-1 font-mono text-xs break-all">{error.detail}</p>
            </details>
          )}
        </div>
      )}

      <div className="mt-6 flex flex-wrap justify-end gap-3">
        <Button onClick={onClose} data-testid="action-close">
          {phase === "confirmed" ? m.done : phase === "waiting" || error !== null ? m.close : m.cancel}
        </Button>
        {phase !== "confirmed" && review !== null && error?.code !== "reverted" && (
          <Button
            variant={review.danger ? "danger" : "primary"}
            loading={busy}
            onClick={() => void run()}
            data-testid="action-sign"
          >
            {error === null ? m.sign : messages.common.retry}
          </Button>
        )}
      </div>
    </Dialog>
  );
}

function describeError(e: unknown): { code: string; detail: string; tx: null } {
  if (e instanceof Stop || e instanceof RouteError) return { code: e.code, detail: e.detail, tx: null };
  if (e instanceof PasskeyError)
    return { code: e.code === "cancelled" ? "owner_cancelled" : e.code, detail: "", tx: null };
  return { code: "bad_operation", detail: e instanceof Error ? e.message : "", tx: null };
}
