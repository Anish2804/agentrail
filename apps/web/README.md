# web console

**Status:** Phase 5 slice: owner approvals with a browser passkey (ADR-043). The full console (onboarding, policy
editor, live feeds, design-system page) is Phase 8.

## Try it locally

```bash
make up            # lite stack (Anvil, Postgres, Redis)
make console-up    # fresh demo account, x402 services, agent whose mandate needs the owner's approval above 500
make console       # http://localhost:13000
```

1. Open `http://localhost:13000/owner?account=<account printed by console-up>` and create a passkey.
2. Run the `make console-owner X=… Y=… CRED=…` command the page shows (Anvil only: the demo owner signs the change),
   then press **Check owner**.
3. `make console-request` in another terminal: the agent asks to pay 0.001 USDC and waits.
4. Approve or deny on `http://localhost:13000/approvals`.

`make e2e-console` runs the same flow in headless Chromium with a virtual authenticator and checks the chain.

## Layout

- `src/app/api/*`: console routes (the only thing the browser calls); `src/server/*`: config, route guard, chain reads.
- `src/lib/approve.ts`: checks before signing (intent hash recomputed from the shown fields, chain, pause, expiry).
- `src/lib/passkey.ts`: WebAuthn create/get; `src/lib/messages.ts`: all strings.
- Styles: `src/styles/tokens.css` (generated from docs/design/tokens.json) and `theme.css` (Tailwind v4 bridge).
