"use client";
import Link from "next/link";
import type { TokenMeta } from "../lib/index-types";
import { explorerTx, formatMoney, relativeTime, shortAddress } from "../lib/format";
import { messages } from "../lib/messages";
import { CopyButton } from "./CopyButton";
import { LinkIcon } from "./icons";
import { useChainNow, useIndex } from "./IndexProvider";
import { useToken } from "./useRead";

/** Base units -> exact, grouped, tabular amount with its symbol. Unknown token: the raw base units, and it says so. */
export function AmountCell({ value, token }: { value: string; token: TokenMeta | null | undefined }) {
  // as wide as a usual amount: in a wrapping row, a placeholder that grows would move the lines below it
  if (token === undefined) return <span className="inline-block min-w-20 text-text-tertiary">…</span>;
  const [shown, unit] =
    token === null
      ? [value, messages.common.unknownToken]
      : [formatMoney(value, token.decimals), token.symbol];
  return (
    <span className="numeric whitespace-nowrap" title={`${value} base units`}>
      <span className="text-text-primary">{shown}</span> <span className="text-text-secondary">{unit}</span>
    </span>
  );
}

/** Amount in the token known from `of` (a token or marketplace address). */
export function TokenAmount({ value, of }: { value: string; of: string }) {
  return <AmountCell value={value} token={useToken(of)} />;
}

export function RelativeTime({ at }: { at: number }) {
  const now = useChainNow();
  const iso = new Date(at * 1000).toISOString();
  return (
    <time dateTime={iso} title={iso} className="numeric whitespace-nowrap text-text-secondary">
      {now === 0 ? iso.slice(0, 16).replace("T", " ") : relativeTime(at, now)}
    </time>
  );
}

export function TxHash({ tx }: { tx: string }) {
  const { chainId } = useIndex();
  const href = explorerTx(chainId, tx);
  return (
    <span className="inline-flex items-center gap-1">
      {href === null ? (
        <span className="font-mono text-sm text-text-secondary" title={tx}>
          {shortAddress(tx)}
        </span>
      ) : (
        <a
          className="inline-flex items-center gap-1 font-mono text-sm text-accent hover:text-accent-hover"
          href={href}
          target="_blank"
          rel="noreferrer"
          title={tx}
        >
          {shortAddress(tx)}
          <LinkIcon />
        </a>
      )}
      <CopyButton text={tx} label={`transaction ${shortAddress(tx)}`} />
    </span>
  );
}

export function AccountLink({ address }: { address: string }) {
  return (
    <Link
      className="font-mono text-sm text-accent hover:text-accent-hover"
      href={`/accounts/${address}`}
      title={address}
    >
      {shortAddress(address)}
    </Link>
  );
}
