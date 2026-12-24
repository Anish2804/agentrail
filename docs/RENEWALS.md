# What expires, and when to renew it

Checked on 2026-12-24. Times are India time (IST). Everything here is free. When you renew something, write its new date in this file.

## Calendar

| Do it by | What | Expires | If you miss it |
|---|---|---|---|
| **28 Dec 2026** | [Agent key and its two rule files](#1-agent-key-and-rule-files) | compute rules 29 Dec 2026, 20:29; payment rules 30 Dec 2026, 20:13; key 31 Dec 2026, 20:34 | The agent can't pay or buy jobs. Your money stays safe and the console still works |
| **20 Feb 2027** | [GitHub weekly security check](#2-github-weekly-security-check) | after 60 days without activity in the repository | Only the weekly automatic check stops |
| **15 Apr 2027** | [Node.js 22](#3-nodejs-22) (used for development and CI) | 30 Apr 2027 | Nothing stops that day, but there are no more security fixes. The live site already uses Node.js 26 |
| **15 Jun 2027** | [Tailscale login of the laptop](#4-tailscale-login) | 22 Jun 2027, 18:52 | The live site can't reach the laptop: no data, no payments |

## Check once a month

| What | On 2026-12-24 | Do something when |
|---|---|---|
| Test USDC in your account | 0.397 | below 0.10. One compute job costs up to 0.05. Free: https://faucet.circle.com (Base Sepolia) |
| Your account's fee deposit (compute jobs) | 0.000193 ETH | below 0.00005 ETH |
| Sponsor's fee deposit (paymaster) | 0.00098 ETH | below 0.0003 ETH |
| Facilitator wallet (API payments) | 0.0010 ETH, about 0.0000007 per payment | below 0.0002 ETH |
| Worker's relayer wallet | 0.0005 ETH | below 0.0001 ETH |
| Challenger wallet | 0.0003 ETH | below 0.0001 ETH |
| Bundler wallet | 0.0040 ETH | below 0.001 ETH |
| Vercel free limits (dashboard, Usage) | low | above 75%. Vercel pauses the site at the limit; it does not send a bill |

These are test coins with no value. The limits in the last column are our own safety margins.

## How to renew

### 1. Agent key and rule files
1. Open the console, open your account's policy page and press **Edit** on the agent's key.
2. Set **Valid for (days)**: 1 to 365. 90 is a good middle: a shorter time is safer if the key is ever stolen.
3. Check the other limits, press **Review**, and **sign with your passkey**. Nothing changes until you sign.
4. The agent's own rules have their own date. On the laptop, use one day less than in step 2 (here 89):

   ```bash
   cd ~/.local/share/agentrail-host/agent
   sed -i -E "s/\"expires_at\": [0-9]+/\"expires_at\": $(date -d '+89 days' +%s)/" mandate.json compute-mandate.json
   ```

### 2. GitHub weekly security check
Any push or merge restarts the 60 days. If GitHub switched the check off: repository, **Actions**, the security workflow, **Enable workflow**.

### 3. Node.js 22
Move development and CI to a newer supported version (24 is supported until April 2028). This is a code change with a full test run: the version is in
`.github/workflows` and in the version table of `CLAUDE.md`.

### 4. Tailscale login
Either run `sudo tailscale up --force-reauth` on the laptop and log in again, or open the Tailscale admin page, **Machines**, the laptop's menu,
**Disable key expiry**. With the second way it does not expire again, so protect that Tailscale account well.

## Renews by itself, or never expires
- **HTTPS certificate of the laptop's address:** valid until 24 Mar 2027; Tailscale should renew it by itself. If the site shows no data around then,
  check this first.
- **HTTPS and the `vercel.app` address of the console:** handled by Vercel.
- **Your passkey, account and the smart contracts:** no expiry date. Don't delete the passkey: it is the owner of the account.

## After a laptop restart
This is not an expiry, but it is the most common reason for the site being down. Open the Ubuntu terminal and wait two minutes. If the site is still
down, follow "UptimeRobot" in the [runbooks](RUNBOOKS.md).
