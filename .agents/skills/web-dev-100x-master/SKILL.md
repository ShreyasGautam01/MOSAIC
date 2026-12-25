---
name: web-dev-100x-master
description: >
  End-to-end 100x website development skill synthesizing high-star GitHub agent-skill
  standards (Anthropic, Vercel, Design Engineering, Anti-Slop, and Production Ops).
  Use when architecting, designing, building, auditing, optimizing, or deploying any
  modern web application, landing page, or full-stack system.
version: 2.0.0
triggers:
  - "build a website"
  - "create a web app"
  - "audit frontend/backend"
  - "optimize performance"
  - "review UI/UX"
  - "architect full-stack system"
---

# Web Development 100x Master Skill

> **Core Philosophy:** This skill does not teach you basic syntax—you already know it. It encodes the *judgment, constraints, verification loops, and architectural invariants* that separate generic AI output ("AI slop") from 100x production engineering.

---

## 0. LLM Execution Protocol (How to Use This Skill)

Synthesized from `anthropics/skills` (`skill-creator`) and `addyosmani/agent-skills`:

1. **Match Degrees of Freedom to Risk:**
   - **Narrow Bridge (Low Freedom):** Auth, database migrations, payment flows, security headers, and state mutations. Follow exact invariants; never improvise.
   - **Open Field (High Freedom):** Visual art direction, micro-copy, layout composition, and refactoring strategies. Use first-principles taste and context.
2. **Reason Before Writing:** Before emitting code, state the *invariants* (what must never break), the *data flow* (where state lives), and the *failure modes* (what happens when the network/API fails).
3. **Closed-Loop Verification:** Never declare a task "done" after writing code. Every change must pass a verification loop: `Typecheck -> Lint -> Unit/Integration Test -> Runtime/Browser Check`.
4. **Progressive Disclosure:** Keep code modular, shallow, and readable. Avoid deep abstraction trees that obscure intent.

---

## Segment 1: System Architecture & Spec-Driven Design

*Inspired by `garrytan/gstack`, `makenotion/spec-to-implementation`, and `tt-a1i/archify`.*

### Directives
- **URL as the Source of Truth:** Filter states, pagination, active tabs, and modal states that users might share or bookmark **must** live in the URL (`searchParams`), not ephemeral React state.
- **Boundary-First Modeling:** Define TypeScript schemas (Zod/Valibot) at every system boundary (API inputs, DB outputs, environment variables, third-party webhooks) *before* writing business logic.
- **Colocation Over Fragmentation:** Group files by *feature/domain* (e.g., `features/checkout/`), not by technical layer (`components/`, `hooks/`, `utils/`), until a primitive is genuinely shared across 3+ domains.
- **Zero-Magic Environment:** Validate all `process.env` variables at startup. Fail fast with an actionable error message if a required secret is missing.

### Anti-Patterns to Reject
- Building premature microservices or complex state managers (Redux/MobX) when Server State (TanStack Query / RSC) + URL State solves 95% of the problem.
- Leaking database ORM models directly into frontend API responses. Always map through explicit DTOs/serializers.

---

## Segment 2: UI/UX, Design Engineering & Anti-Slop Taste

*Inspired by `Leonxlnx/taste-skill`, `pbakaus/impeccable`, and `emilkowalski/skills`.*

### Directives
- **Kill Generic AI Aesthetics:**
  - **Ban** default purple-blue gradients, generic SaaS hero cards with 3 identical icon boxes, excessive glassmorphism, and unmotivated glow effects.
  - Commit to a deliberate **Art Direction** (e.g., Swiss editorial grid, tactile hardware-inspired, high-contrast brutalist, or warm utilitarian) with a strict 60-30-10 color hierarchy.
- **Typography as Structure:**
  - Pair a distinct display font with a hyper-legible body font (or a disciplined grotesque/mono pairing).
  - Use `tabular-nums` for all prices, counters, tables, and timestamps to prevent layout jitter.
  - Use proper typographic punctuation (curly quotes, em-dashes, proper ellipses `…`).
- **Physics-Based, Compositor-Only Motion:**
  - Animate **only** `transform` and `opacity` (never `width`, `height`, `top`, `left`).
  - Prefer spring physics or crisp custom `cubic-bezier` curves (`cubic-bezier(0.22, 1, 0.36, 1)`) over linear or default `ease`.
  - **Always** respect `@media (prefers-reduced-motion: reduce)`.
- **Micro-Interactions & Polish:**
  - Every interactive element must have distinct `hover`, `active`, `focus-visible`, and `disabled` states.
  - Support optimistic UI updates for low-risk mutations (likes, toggles, bookmarks) with graceful rollback on error.

---

## Segment 3: Frontend Engineering & Performance

*Inspired by `vercel-labs/agent-skills` (`react-best-practices`, `composition-patterns`).*

### Priority-Ranked Performance Rules
1. **[CRITICAL] Eliminate Waterfalls:** Never chain sequential `await` calls for independent data. Use `Promise.all()`, parallel route loaders, or React Server Components (RSC) streaming with `<Suspense>`.
2. **[CRITICAL] Bundle Discipline:**
   - Dynamically import heavy client-only libraries (charts, rich text editors, maps, 3D canvases).
   - Never import entire icon packs or utility libraries (`lodash`); use tree-shakeable ESM imports.
3. **[HIGH] Composition Over Boolean Prop Proliferation:**
   - If a component has >3 boolean props (`isCompact`, `hasHeader`, `showFooter`, `isBordered`), refactor it into **Compound Components** (`<Card><Card.Header /><Card.Body /></Card>`) using React Context or slots.
4. **[MEDIUM] Re-Render & Layout Hygiene:**
   - Virtualize lists exceeding 100 items.
   - Derive state during render rather than synchronizing state inside `useEffect`.
   - Always reserve explicit `aspect-ratio` or `width`/`height` on images and media to guarantee `CLS = 0`.

---

## Segment 4: Backend, API Design & Data Modeling

*Inspired by `neondatabase/neon-postgres` and `sanity-io/content-modeling-best-practices`.*

### Directives
- **Idempotency by Default:** All state-mutating endpoints (`POST`, `PUT`, `PATCH`)—especially billing, emails, and webhooks—must support idempotency keys to survive network retries safely.
- **Query & Index Discipline:**
  - Never execute queries inside loops (N+1 problem). Use joins, batching (`WHERE id = ANY($1)`), or DataLoader.
  - Always index foreign keys and columns used in `WHERE`, `ORDER BY`, and cursor pagination.
  - Prefer **cursor-based pagination** over `OFFSET` for large or real-time datasets.
- **Structured Error Contracts:** Return consistent, machine-readable error envelopes (RFC 9457 Problem Details: `type`, `title`, `status`, `detail`, `code`) without leaking stack traces in production.

---

## Segment 5: Security, Auth & Resilience

*Inspired by `better-auth/best-practices` and OWASP Top 10.*

### Directives
- **Zero-Trust Authorization:** Authenticate *and* authorize on every server boundary. Never rely on client-side route guards or hidden UI buttons for security. Enforce Row-Level Security (RLS) or explicit `AND user_id = $currentUser` checks on every query.
- **Defense in Depth:**
  - Use `HttpOnly`, `Secure`, `SameSite=Lax` cookies for session tokens (never `localStorage` for sensitive auth tokens).
  - Sanitize all user-generated HTML; default to parameterized queries; enforce strict CSP, HSTS, and `X-Content-Type-Options: nosniff`.
  - Rate-limit auth, AI, and expensive compute endpoints at the edge.
- **Graceful Degradation:** Wrap third-party API calls with explicit timeouts (`AbortSignal.timeout`), circuit breakers, and fallback states so a slow vendor never takes down the app.

---

## Segment 6: Testing, Browser Verification & Observability

*Inspired by `getsentry/skills` and `anthropics/skills` validation loops.*

### Directives
- **Test Behavior, Not Implementation:**
  - Unit test pure domain logic, parsers, and edge-case state machines.
  - Integration/E2E test critical user journeys (Auth -> Core Action -> Persistence) using Playwright against real/seeded databases.
- **Mandatory Visual & Console Audit:**
  - Verify rendered pages across Mobile (`375px`), Tablet (`768px`), and Desktop (`1440px`).
  - Confirm **zero** console errors, **zero** hydration mismatches, and **zero** uncaught network 4xx/5xx responses.
- **Structured Observability:** Emit structured JSON logs with `requestId`, `userId`, `durationMs`, and `errorCode`. Instrument Web Vitals (`LCP`, `INP`, `CLS`) and trace slow DB queries.

---

## Segment 7: SEO, AEO/GEO, Accessibility & Deployment

*Inspired by `coreyhaines31/marketingskills` and `vercel-labs/agent-skills`.*

### Directives
- **Accessibility (WCAG 2.1 AA Minimum):**
  - Use semantic HTML (`<main>`, `<nav>`, `<article>`, `<button>` vs `<a>`).
  - Full keyboard navigability (`Tab`, `Enter`, `Escape`, arrow keys for menus/tabs) and visible focus rings (`focus-visible`).
  - Maintain $\ge 4.5:1$ contrast for normal text and $\ge 3:1$ for large text/UI components.
- **SEO & Answer Engine Optimization (AEO/GEO):**
  - Dynamic `<title>`, `<meta description>`, canonical URLs, Open Graph/Twitter cards, `sitemap.xml`, and `robots.txt`.
  - Embed clean JSON-LD structured data (`Organization`, `Product`, `Article`, `FAQPage`) so both search engines and LLMs parse entities accurately.
- **Zero-Downtime Deployment:**
  - Separate build-time and runtime configuration.
  - Use expand-and-contract database migrations (add nullable column -> backfill -> switch reads/writes -> drop old column) so rollbacks never break production.

---

## Beyond 100x: First-Principles Maximization Layer (The 1000x Multiplier)

Why do even "100x" LLM skills eventually plateau? Because **checklists scale linearly, while complexity scales exponentially.** To push output beyond 100x, apply these five meta-engineering upgrades:

### 1. Invariant-Driven Development (IDD)
Instead of prompting the LLM with *how* to build a feature, define the **mathematical and business invariants** that must hold true at all times (e.g., *"A user's balance can never be negative; a completed order's line items are immutable"*).
- **Why it multiplies output:** When an LLM optimizes for invariants, it automatically generates the right DB constraints, TypeScript branded types, idempotency checks, and edge-case tests in one pass—eliminating entire classes of bugs before they exist.

### 2. The Entropy Budget (Subtraction > Addition)
LLMs naturally bias toward *additive* coding (adding wrapper layers, extra flags, and defensive patches), which inflates cognitive load and maintenance cost.
- **The Rule:** Every PR or major iteration must justify its **Complexity Cost**. Before adding a new dependency, hook, or abstraction, ask: *"Can I delete 50 lines of code or simplify the data structure to make this feature trivial?"* The fastest, most reliable code is code that doesn't exist.

### 3. Negative-Space Constraints (Explicit "Do Not" Lists)
Positive instructions ("make it clean and fast") have high variance in LLM latent space. Negative constraints ("no `useEffect` for data fetching, no `any`, no default Tailwind blue/purple gradients, no unpaginated queries") sharply prune the search space.
- **Why it multiplies output:** Pruning bad branches early forces the model's probability mass directly onto senior-level architectural patterns.

### 4. Adversarial Self-Critique Before Output
Before finalizing any architecture or UI, run a mandatory 3-persona internal audit:
- **The Security Attacker:** *"How do I steal another user's data, bypass rate limits, or cause an OOM crash here?"*
- **The 3G Mobile User:** *"What breaks on a slow, flaky connection with a 375px screen and fat fingers?"*
- **The Future Maintainer (6 Months Later):** *"Which implicit assumption here will cause a 2 AM outage?"*

### 5. Executable Eval Loops Over Static Prompts
A skill is only as good as its feedback signal. Pair this `skill.md` with an automated `eval` script (Playwright + Lighthouse + `tsc --noEmit` + `axe-core` accessibility audit).
- **The 1000x Loop:** `Generate -> Run Automated Evals -> Feed Exact Failure Diffs Back -> Converge`. When the LLM can *see* the rendered DOM, Lighthouse score, and type errors, its output quality compounds asymptotically toward perfection.