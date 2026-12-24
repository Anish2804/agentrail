import type { SessionGrant } from "@agentrail/sdk";
import type { Address } from "viem";
import type { TokenMeta } from "./index-types";
import { formatMoney } from "./format";
import { messages } from "./messages";
import { pageMessages } from "./messages-pages";
import { buysCompute, x402Budget, type Change } from "./policy";

const m = pageMessages.change;

export interface Review {
  readonly title: string;
  readonly lines: readonly {
    readonly label: string;
    readonly values: readonly string[];
    readonly mono: boolean;
  }[];
  readonly warnings: readonly string[];
  readonly danger: boolean;
}

/** What a decoded change does, in plain words. Addresses are shown in full: the owner compares them. */
export function reviewChange(
  c: Change,
  ctx: {
    readonly account: string;
    readonly token: TokenMeta;
    readonly marketplace: Address | null;
    readonly creates: boolean;
    readonly hasCap: boolean;
    readonly replacesKey: boolean;
  },
): Review {
  const text = (label: string, ...values: string[]) => ({ label, values, mono: false });
  const mono = (label: string, ...values: string[]) => ({ label, values, mono: true });
  const account = mono(m.account, ctx.account);
  const amount = (v: bigint, asset: string) =>
    asset.toLowerCase() === ctx.token.address.toLowerCase()
      ? `${formatMoney(v.toString(), ctx.token.decimals)} ${ctx.token.symbol}`
      : `${v} ${messages.common.unknownToken} (${asset})`;
  const x402 = (cfg: SessionGrant["config"]) => {
    const b = x402Budget(cfg.maxPerTx, cfg.dailyLimit, cfg.maxTxPerDay);
    const shown = (v: bigint) => formatMoney(v.toString(), ctx.token.decimals);
    return pageMessages.grant.x402Budget(shown(b.each), cfg.maxTxPerDay, shown(b.day), ctx.token.symbol);
  };
  switch (c.kind) {
    case "pause":
      return { title: m.pause, lines: [account, text(m.effect, m.pauseEffect)], warnings: [], danger: true };
    case "unpause":
      return {
        title: m.unpause,
        lines: [account, text(m.effect, m.unpauseEffect)],
        warnings: [],
        danger: false,
      };
    case "install_caps":
      return {
        title: ctx.creates ? m.create : m.cap,
        lines: [account, text(m.newCap, ...c.caps.map((x) => amount(x.cap, x.asset)))],
        warnings: [],
        danger: false,
      };
    case "set_cap":
      return c.cap.cap === 0n
        ? { title: m.removeCap, lines: [account], warnings: [m.warnRemoveCap], danger: true }
        : {
            title: m.cap,
            lines: [account, text(m.newCap, amount(c.cap.cap, c.cap.asset))],
            warnings: [],
            danger: false,
          };
    case "revoke":
      return {
        title: m.revoke,
        lines: [account, mono(m.key, c.signer), text(m.effect, m.revokeEffect)],
        warnings: [],
        danger: true,
      };
    case "grant": {
      const g = c.grant;
      return {
        title: ctx.replacesKey ? m.replace : m.grant,
        lines: [
          account,
          mono(m.key, g.signer),
          text(pageMessages.grant.perPayment, amount(g.config.maxPerTx, g.config.token)),
          text(pageMessages.grant.daily, amount(g.config.dailyLimit, g.config.token)),
          text(pageMessages.grant.count, String(g.config.maxTxPerDay)),
          mono(pageMessages.policy.canPay, ...g.recipients),
          g.calls.length === 0
            ? text(pageMessages.policy.canCall, m.noCalls)
            : mono(pageMessages.policy.canCall, ...g.calls.map((x) => `${x.target} ${x.selector}`)),
          ...(ctx.marketplace === null
            ? []
            : [
                text(
                  pageMessages.grant.compute,
                  buysCompute(g, ctx.marketplace)
                    ? pageMessages.grant.computeOn(ctx.marketplace)
                    : pageMessages.accounts.no,
                ),
              ]),
          text(pageMessages.grant.x402, g.config.allow1271 ? x402(g.config) : pageMessages.accounts.no),
          text(
            m.until,
            new Date(g.config.validUntil * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC",
          ),
        ],
        warnings: [...(ctx.replacesKey ? [m.warnReplace] : []), ...(ctx.hasCap ? [] : [m.warnNoCap])],
        danger: false,
      };
    }
  }
}
