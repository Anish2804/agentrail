"use client";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useId, useState, type KeyboardEvent } from "react";
import { isAddress } from "viem";
import { list, parseAccountRow } from "../lib/index-wire";
import { messages } from "../lib/messages";
import { matchCommands, type Command } from "../lib/palette";
import { readJson } from "../lib/request";
import { applyTheme, THEMES } from "../lib/theme";
import { Button } from "./Button";
import { Dialog } from "./Dialog";

const m = messages.palette;
const PAGES = [
  ["/", messages.nav.overview],
  ["/approvals", messages.nav.approvals],
  ["/accounts", messages.nav.accounts],
  ["/payments", messages.nav.payments],
  ["/jobs", messages.nav.jobs],
  ["/providers", messages.nav.providers],
  ["/demo", messages.nav.demo],
  ["/arena", messages.nav.arena],
  ["/theater", messages.nav.theater],
  ["/start", messages.nav.start],
  ["/owner", messages.nav.owner],
  ["/design-system", messages.nav.designSystem],
] as const;

export function CommandPalette() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        // never on top of another dialog: an owner may be about to sign something there
        setOpen((o) => o || document.querySelector("dialog[open]") === null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, []);
  return (
    <>
      <Button
        size="sm"
        className="mr-auto"
        data-testid="palette-open"
        onClick={() => {
          setOpen(true);
        }}
      >
        {m.open}
        <kbd aria-hidden="true" className="hidden font-mono text-xs text-text-tertiary sm:inline">
          Ctrl K
        </kbd>
      </Button>
      {open && (
        <Palette
          onClose={() => {
            setOpen(false);
          }}
        />
      )}
    </>
  );
}

function Palette({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const path = usePathname();
  const id = useId();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [accounts, setAccounts] = useState<readonly string[]>([]);

  useEffect(() => {
    const stop = new AbortController();
    readJson("/api/index/accounts?limit=100", stop.signal)
      .then((v) => {
        setAccounts(list(v, "accounts", parseAccountRow).map((a) => a.account));
      })
      .catch(() => undefined); // the palette works without the indexer: pages, actions, pasted addresses
    return () => {
      stop.abort();
    };
  }, []);

  const go = (href: string) => () => {
    router.push(href);
  };
  const here = /^\/accounts\/(0x[0-9a-fA-F]{40})/.exec(path)?.[1];
  const commands: Command[] = [
    ...(here === undefined
      ? []
      : [
          // the account page decides between pause and unpause from the chain's current state
          {
            id: "kill",
            label: `${messages.change.pause} / ${messages.change.unpause}`,
            run: go(`/accounts/${here}?kill=1`),
          },
          { id: "policy", label: messages.policy.link, run: go(`/accounts/${here}/policy`) },
        ]),
    ...PAGES.map(([href, label]) => ({ id: href, label: `${m.goTo} ${label}`, run: go(href) })),
    ...THEMES.map((t) => ({
      id: `theme-${t}`,
      label: `${m.theme}: ${messages.theme[t]}`,
      run: () => {
        applyTheme(t);
      },
    })),
    ...accounts.map((a) => ({ id: a, label: `${m.account} ${a}`, run: go(`/accounts/${a}`) })),
  ];
  const pasted = query.trim();
  const shown = matchCommands(commands, query);
  if (isAddress(pasted) && shown.length === 0)
    shown.push({ id: "pasted", label: `${m.openAddress} ${pasted}`, run: go(`/accounts/${pasted}`) });
  const current = Math.min(active, shown.length - 1);

  const choose = (c: Command | undefined) => {
    if (c === undefined) return;
    onClose();
    c.run();
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "ArrowDown") setActive(shown.length === 0 ? 0 : (current + 1) % shown.length);
    else if (e.key === "ArrowUp")
      setActive(shown.length === 0 ? 0 : (current - 1 + shown.length) % shown.length);
    else if (e.key === "Enter") choose(shown[current]);
    else return;
    e.preventDefault();
  };

  return (
    <Dialog title={m.label} onClose={onClose}>
      <input
        role="combobox"
        aria-label={m.placeholder}
        aria-expanded="true"
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        {...(current >= 0 ? { "aria-activedescendant": `${id}-${current}` } : {})}
        autoFocus
        autoComplete="off"
        spellCheck={false}
        placeholder={m.placeholder}
        value={query}
        data-testid="palette-input"
        className="mt-4 min-h-11 w-full rounded-sm border border-border-strong bg-bg-inset px-3 text-sm text-text-primary"
        onChange={(e) => {
          setQuery(e.target.value);
          setActive(0);
        }}
        onKeyDown={onKeyDown}
      />
      <ul id={`${id}-list`} role="listbox" aria-label={m.label} className="mt-3">
        {shown.map((c, i) => (
          <li
            key={c.id}
            id={`${id}-${i}`}
            role="option"
            aria-selected={i === current}
            ref={(el) => {
              if (i === current) el?.scrollIntoView({ block: "nearest" });
            }}
            className={`flex min-h-9 cursor-pointer items-center rounded-sm px-3 text-sm break-all pointer-coarse:min-h-11 ${i === current ? "bg-bg-surface-3 text-text-primary" : "text-text-secondary"}`}
            onClick={() => {
              choose(c);
            }}
            onMouseMove={() => {
              setActive(i);
            }}
          >
            {c.label}
          </li>
        ))}
      </ul>
      <p role="status" className="px-3 text-sm text-text-secondary">
        {shown.length === 0 ? m.none : ""}
      </p>
    </Dialog>
  );
}
