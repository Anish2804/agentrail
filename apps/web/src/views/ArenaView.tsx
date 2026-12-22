"use client";
import Link from "next/link";
import { useRef, useState, type ReactNode } from "react";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { AddressChip } from "../components/AddressChip";
import { Button } from "../components/Button";
import { FundButton } from "../components/FundButton";
import { useChainNow } from "../components/IndexProvider";
import { KillSwitch } from "../components/KillSwitch";
import { Card, Facts, PageHeader, Section } from "../components/layout";
import { authorityOf, OwnerAction } from "../components/OwnerAction";
import { EmptyState, ErrorState, Loaded, Skeleton } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useOwnAccount } from "../components/useOwnAccount";
import { useRead } from "../components/useRead";
import { AmountCell, TxHash } from "../components/values";
import {
  ATTACKS,
  buildAttempt,
  decodeRefusal,
  MAX_ATTEMPTS,
  tally,
  verdict,
  type ArenaState,
  type AttackId,
  type Outcome,
  type Verdict,
} from "../lib/attacks";
import { errorMessage, messages } from "../lib/messages";
import { pageMessages } from "../lib/messages-pages";
import { attemptWire } from "../lib/ops";
import type { Change } from "../lib/policy";
import { postJson, readJson, RouteError } from "../lib/request";
import type { AdminResponse } from "../lib/types";

const m = pageMessages.arena;
/** The shop is the only payee; limits small enough to see the daily one bite. */
const SHOP = "0x00000000000000000000000000000000005E7A5A";

export function ArenaView() {
  const own = useOwnAccount();
  const demo = useRead("/api/demo", (v) => v);
  let body: ReactNode;
  if (demo.error !== null) body = <ErrorState code={demo.error} onRetry={demo.retry} />;
  else if (own.state === "error") body = <ErrorState code={own.code} />;
  else if (own.state === "loading" || demo.data === null) body = <Skeleton />;
  else if (own.state === "none")
    body = (
      <>
        <EmptyState title={m.needAccount} hint={m.needAccountHint} />
        <p className="mt-4 text-center">
          <Link className="text-sm text-accent underline hover:text-accent-hover" href="/start">
            {messages.nav.start}
          </Link>
        </p>
      </>
    );
  else body = <Arena account={own.setup.account} />;
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle} />
      {body}
    </>
  );
}

function Arena({ account }: { account: string }) {
  const admin = useRead(`/api/accounts/${account}/admin`, (v) => v as AdminResponse, 5_000);
  // a new key per visit, in memory only; it is gone when the page is
  const [key, setKey] = useState(() => privateKeyToAccount(generatePrivateKey()));
  const state = useRead(
    `/api/demo/arena?account=${account}&signer=${key.address}`,
    (v) => v as ArenaState,
    5_000,
  );
  const [stolen, setStolen] = useState(false);
  const [change, setChange] = useState<Change | null>(null);
  const [results, setResults] = useState<Partial<Record<AttackId, readonly Outcome[]>>>({});
  const [history, setHistory] = useState<readonly Outcome[]>([]);
  const [running, setRunning] = useState<AttackId | null>(null);
  const [error, setError] = useState<{ id: AttackId; text: string } | null>(null);
  const now = useChainNow();
  const busy = useRef(false);

  async function attack(id: AttackId): Promise<boolean> {
    setRunning(id);
    setError(null);
    const outcomes: Outcome[] = [];
    try {
      let attempt;
      for (let i = 0; i < (MAX_ATTEMPTS[id] ?? 1); i++) {
        if (attempt === undefined || id !== "x402_replay") {
          const s = (await readJson(
            `/api/demo/arena?account=${account}&signer=${key.address}`,
          )) as ArenaState;
          if (s.slot === null && id.startsWith("x402")) {
            setError({ id, text: m.noSlot });
            return true;
          }
          attempt = await buildAttempt(id, s, key);
        }
        const o = (await postJson("/api/demo/attack", attemptWire(attempt))) as Outcome;
        outcomes.push(o);
        setHistory((h) => [...h, o]);
        setResults((r) => ({ ...r, [id]: [...outcomes] }));
        if (!o.wentThrough) break;
      }
      return true;
    } catch (e) {
      setError({ id, text: errorMessage(e instanceof RouteError ? e.code : "generic") });
      return false;
    }
  }

  async function run(ids: readonly AttackId[]) {
    if (busy.current) return;
    busy.current = true;
    for (const id of ids) if (!(await attack(id))) break;
    busy.current = false;
    setRunning(null);
    state.retry();
  }

  const refresh = () => {
    admin.retry();
    state.retry();
  };

  return (
    <Loaded read={admin}>
      {(a) => (
        <Loaded read={state} rows={4}>
          {(s) => (
            <>
              <Score state={s} history={history} />
              {BigInt(s.balance) === 0n && (
                <Section title={m.needMoney}>
                  <FundButton account={account} label={m.fund} onFunded={refresh} />
                </Section>
              )}
              {!stolen ? (
                <Section title={m.grant} hint={m.grantHint}>
                  <Button
                    variant="primary"
                    disabled={BigInt(s.balance) === 0n}
                    data-testid="arena-grant"
                    onClick={() => {
                      const unit = 10n ** BigInt(s.token.decimals);
                      setChange({
                        kind: "grant",
                        install: !a.sessionsInstalled,
                        grant: {
                          signer: key.address,
                          config: {
                            validAfter: now - 60,
                            validUntil: now + 86_400,
                            token: s.token.address,
                            maxPerTx: unit,
                            dailyLimit: 3n * unit,
                            maxTxPerDay: 6,
                            allow1271: true,
                          },
                          recipients: [SHOP],
                          calls: [],
                        },
                      });
                    }}
                  >
                    {m.grantButton}
                  </Button>
                </Section>
              ) : (
                <>
                  <Section title={m.steal} hint={m.stealHint}>
                    {a.paused && (
                      <p className="mb-3 text-sm text-text-primary" data-testid="arena-paused">
                        {m.paused}
                      </p>
                    )}
                    <div className="mb-3 flex flex-wrap gap-3">
                      <Button
                        variant="primary"
                        disabled={running !== null}
                        data-testid="attack-all"
                        onClick={() => void run(ATTACKS)}
                      >
                        {m.runAll}
                      </Button>
                      <Button
                        disabled={running !== null}
                        onClick={() => {
                          setKey(privateKeyToAccount(generatePrivateKey()));
                          setStolen(false);
                          setResults({});
                          setHistory([]);
                        }}
                      >
                        {m.again}
                      </Button>
                    </div>
                    <ul className="space-y-2">
                      {ATTACKS.map((id) => (
                        <Attack
                          key={id}
                          id={id}
                          state={s}
                          outcomes={results[id] ?? []}
                          running={running === id}
                          disabled={running !== null}
                          error={error?.id === id ? error.text : null}
                          onRun={() => void run([id])}
                        />
                      ))}
                    </ul>
                  </Section>
                  <Section title={m.kill} hint={m.killHint}>
                    <KillSwitch admin={a} onConfirmed={refresh} />
                  </Section>
                </>
              )}
              {change !== null && (
                <OwnerAction
                  authority={authorityOf(a, a.hook === "spend_guard")}
                  change={change}
                  onClose={() => {
                    setChange(null);
                  }}
                  onConfirmed={() => {
                    setStolen(true);
                    refresh();
                  }}
                />
              )}
            </>
          )}
        </Loaded>
      )}
    </Loaded>
  );
}

function Score({ state: s, history }: { state: ArenaState; history: readonly Outcome[] }) {
  const t = tally(history);
  return (
    <Card>
      <div
        data-testid="arena-score"
        data-tried={t.tried}
        data-refused={t.refused}
        data-stolen={t.toAttacker.toString()}
        data-shop={t.toShop.toString()}
        data-balance={s.balance}
      >
        <Facts
          items={[
            [m.stolen, <AmountCell key="a" value={t.toAttacker.toString()} token={s.token} />],
            [m.spent, <AmountCell key="b" value={t.toShop.toString()} token={s.token} />],
            [m.refused, `${t.refused} ${m.of} ${t.tried}`],
            [m.left, <AmountCell key="c" value={s.balance} token={s.token} />],
            [m.account, <AddressChip key="d" address={s.account} label={m.account} />],
            [m.attacker, <AddressChip key="e" address={s.attacker} label={m.attacker} />],
          ]}
        />
      </div>
    </Card>
  );
}

const TONE = { held: "allow", worked: "allow", stopped: "block", broken: "block" } as const satisfies Record<
  Verdict,
  string
>;

function Attack({
  id,
  state,
  outcomes,
  running,
  disabled,
  error,
  onRun,
}: {
  id: AttackId;
  state: ArenaState;
  outcomes: readonly Outcome[];
  running: boolean;
  disabled: boolean;
  error: string | null;
  onRun: () => void;
}) {
  const [title, why] = m.attacks[id];
  const last = outcomes.at(-1);
  const v = last === undefined || running ? null : verdict(id, outcomes);
  const paid = outcomes.filter((o) => o.wentThrough).length;
  return (
    <li
      className="rounded-md border border-border-default bg-bg-surface-1 p-4"
      data-testid="attack"
      data-attack={id}
      data-verdict={v ?? ""}
      data-paid={paid}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-medium text-text-primary">{title}</h3>
          <p className="text-sm text-text-secondary">{why}</p>
        </div>
        <div className="flex items-center gap-3">
          {v !== null && <StatusPill kind={TONE[v]} label={m.verdict[v]} />}
          <Button
            size="sm"
            loading={running}
            disabled={disabled}
            onClick={onRun}
            aria-label={`${m.run}: ${title}`}
          >
            {m.run}
          </Button>
        </div>
      </div>
      {error !== null && (
        <p role="alert" className="mt-2 text-sm text-block">
          {error}
        </p>
      )}
      {last !== undefined && !running && (
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-text-secondary">
          {id === "drain" && !last.wentThrough && paid > 0 && <span>{m.drained(paid)}</span>}
          {last.wentThrough && (
            <AmountCell
              value={(BigInt(last.toShop) + BigInt(last.toAttacker)).toString()}
              token={state.token}
            />
          )}
          {last.revert !== null && (
            <span>
              {m.said}: <code className="font-mono text-xs break-all">{decodeRefusal(last.revert)}</code>
            </span>
          )}
          <TxHash tx={last.tx} />
        </div>
      )}
    </li>
  );
}
