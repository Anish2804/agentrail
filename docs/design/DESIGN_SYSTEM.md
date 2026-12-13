# AgentRail Design System

Status: **foundation (Phase 0)**. Tokens are final enough to build on; components are built in Phase 8 against
this document. Source of truth for values: [`tokens.json`](./tokens.json). Never hard-code a color, size or duration.

## 1. Brand idea

**"Guardrails you can see."** AgentRail lets software spend money. The interface's job is to make every limit,
every decision and every transaction legible at a glance, and to make stopping things instant. The product should
feel like a precision instrument: a flight deck, not a casino.

**Personality:** calm, precise, trustworthy, slightly futuristic. Peers: Linear (density, keyboard-first), Stripe
(clarity of money), Mercury (restraint), Vercel (typographic confidence).

**What we avoid:** purple/blue "AI" gradients, glowing blobs, glassmorphism stacks, neon-on-black crypto style,
emoji as icons, stock illustration, lorem ipsum, fake numbers, celebratory animation on money movement.

**Signature motif: the rail.** A 1px line that carries state. Policy limits appear as a rail with a fill (spent vs cap);
transactions travel along a stepper rail (built -> simulated -> sponsored -> bundled -> confirmed); the kill switch
cuts the rail. It is used sparingly, only where something is flowing or bounded.

## 2. Color

Dark-first, with a fully designed light theme. All pairs used for text or UI boundaries are checked in CI (`make lint`):
body text ≥ 4.5:1, primary text ≥ 7:1, focus rings and input borders ≥ 3:1 (WCAG 2.2 SC 1.4.3, 1.4.11, 2.4.13).

| Role | Token | Dark | Light | Use |
|---|---|---|---|---|
| Canvas | `bg-canvas` | #0A0C0F | #F7F8F9 | page background |
| Surfaces | `bg-surface-1..3` | #101318 / #161A20 / #1D222A | #FFF / #F1F3F5 / #E8EBEE | cards, popovers, hover |
| Inset | `bg-inset` | #07090B | #ECEFF2 | code, JSON, terminals |
| Borders | `border-subtle/default/strong` | ... | ... | dividers / cards / inputs (strong ≥ 3:1) |
| Text | `text-primary/secondary/tertiary` | #E9ECF0 / #A7B0BC / #7D8896 | #0D1117 / #475261 / #5F6B7A | all three meet AA on canvas |
| Accent | `accent` | #5CC8B4 | #0B6E62 | the ONE primary action per screen, links, focus |
| Allow | `allow` | #4CC38A | #0A7346 | policy ALLOW, settled, healthy |
| Block | `block` | #FF6B6B | #C0262D | policy BLOCK, reverted, slashed |
| Pending | `pending` | #F0B54A | #8A5A00 | awaiting confirmation or approval |
| Info | `info` | #73A9FF | #1D5BC9 | neutral system notices |
| Danger solid | `danger-solid` | #D9363E | #C0262D | kill switch and destructive confirm only |

Rules:
- **Meaning is never color alone.** Every status pairs color with an icon and a word (`✓ Allowed` is drawn as an SVG check, not an emoji).
  ALLOW/BLOCK also differ in icon shape (check vs octagon), so they survive deuteranopia and protanopia.
- Accent is not a decoration color. If two things on a screen are accent, one of them is wrong.
- Each `*-subtle` token is the tinted background for its status pill or callout; the status color on it is checked to ≥ 4.5:1.
- **Data viz** uses the Okabe-Ito derived categorical palette (`viz-cat-1..8`) in fixed order; sequential data uses a single hue
  ramp; never red/green as the only contrast between series.

## 3. Typography

| Role | Family | Weights | Notes |
|---|---|---|---|
| Display | Geist | 600 | page titles, hero numbers; tracking `-0.02em` |
| UI | Inter (variable) | 400, 500 (600 rare) | everything else; `font-feature-settings: "tnum", "cv11"` on numeric cells |
| Mono | JetBrains Mono | 400 | addresses, hashes, calldata, JSON, terminal |

Self-hosted WOFF2, latin subset, `font-display: swap`. Only Inter is preloaded (≤ 2 weights on the critical path).
Scale (`text-*`): xs 12 · sm 13 · **base 14** · md 16 · lg 18 · xl 22 · 2xl 28 · 3xl 36 · 4xl 48 px. The dense console uses 14px
base; marketing/landing uses 16px. Money is always tabular, right-aligned in tables, with the token symbol in `text-secondary`.

## 4. Space, radius, elevation

- 4px base grid (`space-1` = 4px). Common rhythm: 8 / 12 / 16 / 24 / 32.
- Radius: `xs 4` (badges) · `sm 6` (inputs, buttons) · `md 8` (cards) · `lg 12` (sheets, dialogs) · `full` (pills, avatars).
- Elevation is mostly **borders + surface steps**, not shadows. Shadows (`shadow-1..3`) only for floating layers
  (popover, dialog, command palette). In dark mode shadows carry a 1px inner highlight for edge definition.
- Touch targets ≥ 44px (`size-touch-target`); desktop controls 32/36px with ≥ 44px hit area on touch devices.

## 5. Motion

| Token | Value | Use |
|---|---|---|
| `duration-fast` | 120ms | hover, press, toggles |
| `duration-base` | 180ms | popovers, row highlight, tabs |
| `duration-slow` | 250ms | sheets, dialogs, stepper advances |
| `ease-standard / enter / exit` | cubic-bezier | standard / decelerate in / accelerate out |

- Animate only `transform` and `opacity`. No parallax, scroll-jacking, autoplay video, or Lottie on critical paths.
- `prefers-reduced-motion: reduce` sets every duration to 0ms in the generated CSS. Components must not depend on animation end events.
- New live-feed rows get a 180ms background fade from `accent-subtle`; no sliding or bouncing.
- **Never animate fake progress.** Steppers advance only on real events (simulation result, bundler hash, receipt).
- The kill switch has no animation delay: the state change renders on the next frame, with a clear "Paused" banner.

## 6. Iconography

Lucide-style 1.5px stroke SVG icons, tree-shaken per import, 16px in dense UI, 20px in navigation. Icons always
have an accessible name or `aria-hidden` next to visible text. No emoji, no filled/outline mixing, no brand logos except
chain/explorer marks where they link out.

## 7. Theming

- Dark is default. Light applies with `[data-theme=light]` on `<html>`, or follows `prefers-color-scheme` when no choice is stored.
- No flash on load: a tiny inline script in `<head>` (Phase 8) reads the stored choice before first paint and sets `data-theme`.
- Both themes define exactly the same token set (unit-tested).

## 8. Components (Phase 8 build list; each documented on `/design-system` with every state)

Button (primary, secondary, ghost, danger; sizes sm/md/lg; loading) · Input / Textarea / Select / Combobox · Dialog · Sheet ·
Tooltip · Toast (live region) · Tabs · virtualized Table (TanStack Virtual; collapses to cards on mobile) · Badge · **StatusPill**
(allow/block/pending/info + icon + label) · **TxStatus** (pending -> confirmed honestly, explorer link) · **AddressChip** (truncate
`0x1234…abcd`, copy, explorer, ENS-free) · **AmountCell** (bigint base units -> formatted, tabular) · StatCard with source tooltip ·
Chart wrappers (uPlot / SVG) · Code/JSON viewer · CopyButton · Skeleton · EmptyState · ErrorState (human message + retry + details) ·
Command palette (⌘K / Ctrl+K) · **PolicyRail** (spent vs cap) · **StepRail** (lifecycle stepper) · KillSwitch.

Accessibility contract for every component: keyboard operable, visible focus (`focus-ring`, 2px, offset 2px), correct ARIA roles,
labelled controls, 44px touch targets, works at 200% zoom and 320px width. axe-core has 0 violations on the `/design-system` page.

## 9. Voice and microcopy

- Plain English, active voice, short. Say what happened and what to do next. "Payment blocked: Example API is not on this agent's
  allowlist." Not "Error: 0x8baa579f".
- Raw revert data is never the headline; it sits in an expandable "Technical details" with the decoded custom error.
- Name the decider: "Blocked on-chain by SpendGuard", "Blocked locally by the agent's mandate", "Needs your approval".
- Money: `$4.50 USDC` in prose, `4.50` in tables with a `USDC` column header. Never round silently; show full precision on hover.
- Time: relative ("12s ago") with the absolute ISO time in a tooltip; durations in ms below 1 s.
- Every number shows its source on hover: "from on-chain event", "from facilitator", "from indexer (block 1234)".
- Every action shows who signed it: "Signed by you (passkey)" vs "Signed by Research Agent (session key)".
- No jargon on the main path ("session key" becomes "agent key" in onboarding, with a "How this works" drawer giving the precise term).
- Strings live in message catalogs (i18n-ready from the first component).

## 10. Layout

- App shell: 240px left nav (collapsible to 56px), top bar with network badge, account chip and ⌘K; content max-width 1280px.
- One primary action per screen, top right of the content header.
- Mobile-first for wallet creation and approvals; dense tables become stacked cards below 768px.
