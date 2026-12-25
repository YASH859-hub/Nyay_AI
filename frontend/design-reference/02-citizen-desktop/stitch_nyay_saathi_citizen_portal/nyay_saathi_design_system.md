---
name: "Nyay Saathi — Civic SaaS"
description: "A trustworthy, modern government-tech SaaS design system combining deep navy, royal blue, crisp white surfaces, and subtle teal accents across Citizen, Officer, and Supervisor portals."
---

## Overview

Nyay Saathi is an AI-powered grievance management platform connecting citizens, government officers, and supervisors. The design system conveys institutional trust, clarity, and civic responsiveness while avoiding dated government portal aesthetics.

- **Brand Personality:** Authoritative yet approachable, transparent, and efficient—built to feel like a modern enterprise SaaS product.
- **Target Audience:** Citizens filing and tracking public grievances, department officers triaging and resolving assigned cases, and supervisors monitoring taluka-wide SLA compliance and department analytics.
- **Design Style:** **Corporate / Modern** with subtle **Minimalism**—spacious desktop-first layouts, crisp white cards on cool off-white surfaces, deep navy navigation anchors, royal blue primary actions, and restrained teal accents for AI assistance and live status indicators.

## Colors

The palette pairs **Royal Blue** primary actions with a **Deep Navy** structural anchor (used for the persistent sidebar navigation and high-authority headers) and **Subtle Teal** accents for AI-powered summaries, assistant highlights, and positive progress cues. Surfaces remain clean, bright, and neutral-cool to maximize readability across dense tables, timelines, and analytics.

- **Primary (Royal Blue):** Reserved for primary calls to action, active navigation states, and key interactive controls.
- **Deep Navy (`navy`):** Grounds the desktop sidebar navigation and institutional headers without feeling heavy.
- **Tertiary / Teal (`teal`):** Highlights AI-generated grievance summaries, the AI complaint assistant, and active SLA health indicators.
- **Status Colors (`success`, `warning`, `error`):** Always paired with clear text labels or icons—never used as the sole indicator of grievance status.

```yaml
colors:
  navy: "#0F2547"
  teal: "#0F766E"
  success: "#15803D"
  warning: "#B45309"
  light:
    primary: "#00288E"
    on-primary: "#FFFFFF"
    primary-container: "#1E40AF"
    on-primary-container: "#A8B8FF"
    secondary: "#4B5E84"
    on-secondary: "#FFFFFF"
    secondary-container: "#E2E8F0"
    on-secondary-container: "#334155"
    tertiary: "#0F766E"
    on-tertiary: "#FFFFFF"
    tertiary-container: "#115E59"
    on-tertiary-container: "#CCFBF1"
    error: "#B91C1C"
    on-error: "#FFFFFF"
    error-container: "#FEF2F2"
    on-error-container: "#991B1B"
    background: "#F8FAFC"
    on-background: "#0F172A"
    surface: "#F8FAFC"
    surface-dim: "#E2E8F0"
    surface-bright: "#FFFFFF"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F1F5F9"
    surface-container: "#E2E8F0"
    surface-container-high: "#CBD5E1"
    surface-container-highest: "#CBD5E1"
    on-surface: "#0F172A"
    surface-variant: "#E2E8F0"
    on-surface-variant: "#475569"
    outline: "#64748B"
    outline-variant: "#CBD5E1"
    inverse-surface: "#1E293B"
    inverse-on-surface: "#F8FAFC"
    inverse-primary: "#B8C4FF"
    shadow: "#000000"
    scrim: "#000000"
  dark:
    primary: "#B8C4FF"
    on-primary: "#002584"
    primary-container: "#1E40AF"
    on-primary-container: "#A8B8FF"
    secondary: "#B3C7F1"
    on-secondary: "#1C3053"
    secondary-container: "#33476B"
    on-secondary-container: "#A2B5DF"
    tertiary: "#80D5CB"
    on-tertiary: "#003733"
    tertiary-container: "#00554F"
    on-tertiary-container: "#75CAC1"
    error: "#FFB4AB"
    on-error: "#690005"
    error-container: "#93000A"
    on-error-container: "#FFDAD6"
    background: "#12131A"
    on-background: "#E3E1EB"
    surface: "#12131A"
    surface-dim: "#12131A"
    surface-bright: "#383940"
    surface-container-lowest: "#0D0E14"
    surface-container-low: "#1A1B22"
    surface-container: "#1E1F26"
    surface-container-high: "#282A31"
    surface-container-highest: "#33343C"
    on-surface: "#E3E1EB"
    surface-variant: "#444653"
    on-surface-variant: "#C4C5D5"
    outline: "#8E909F"
    outline-variant: "#444653"
    inverse-surface: "#E3E1EB"
    inverse-on-surface: "#2F3037"
    inverse-primary: "#3755C3"
    shadow: "#000000"
    scrim: "#000000"
```

## Typography

The typography system pairs **Jost** for geometric, authoritative headings with **Instrument Sans** for highly legible body copy, form inputs, and dense grievance tables. **Source Code Pro** is used for tabular grievance IDs, SLA countdowns, and taluka/department codes.

- **Iconography:** Uses Material Symbols Outlined with minimal stroke weight for sidebar navigation, status indicators, and action controls.
- **Scale & Legibility:** Sizes follow a structured progression with generous line heights (near 1.5 for body copy, 1.2 for headings). Minimum body/caption size is `12px` (`label-sm`), ensuring legibility at 200% zoom and across multilingual portal views.

```yaml
typography:
  display-lg:
    fontFamily: "Jost"
    fontSize: 40px
    fontWeight: 700
    lineHeight: 44px
    letterSpacing: -0.5px
  display-lg-mobile:
    fontFamily: "Jost"
    fontSize: 30px
    fontWeight: 700
    lineHeight: 36px
    letterSpacing: -0.25px
  headline-lg:
    fontFamily: "Jost"
    fontSize: 28px
    fontWeight: 600
    lineHeight: 34px
    letterSpacing: -0.25px
  headline-md:
    fontFamily: "Jost"
    fontSize: 22px
    fontWeight: 600
    lineHeight: 28px
    letterSpacing: 0px
  headline-sm:
    fontFamily: "Jost"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  title-md:
    fontFamily: "Instrument Sans"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  body-lg:
    fontFamily: "Instrument Sans"
    fontSize: 16px
    fontWeight: 400
    lineHeight: 24px
    letterSpacing: 0px
  body-md:
    fontFamily: "Instrument Sans"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 21px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Instrument Sans"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0.1px
  label-md:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 16px
    letterSpacing: 0.2px
  label-sm:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.2px
  mono-md:
    fontFamily: "Source Code Pro"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
```

## Layout & Spacing

Nyay Saathi is a **desktop-first** SaaS application built around a persistent `260px` deep-navy sidebar and a **12-column Fluid Grid** (`max-width: 1440px`) for the main workspace.

- **Spacing Rhythm:** Built on a strict `4px` / `8px` base scale. Component internals (`gutter-xs`, `gutter-sm`, `gutter-md`) remain distinct from page-level section gaps (`section`, `page-margin`) to preserve breathing room.
- **Responsive Adaptation:**
  - `>= 1024px` (Desktop): Persistent left sidebar + multi-column dashboard cards, side-by-side grievance detail & AI summary panels.
  - `768px – 1023px` (Tablet): Collapsible drawer sidebar + 2-column metric grids.
  - `< 768px` (Mobile): Top bar with slide-over navigation + single-column stacked cards and responsive grievance timeline.
- **Density:** Citizen Portal uses **comfortable** spacing (`24px` card padding); Officer and Supervisor portals support **compact** table rows (`12px` vertical cell padding) for rapid triage.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 48px
  page-margin: 32px
```

## Elevation & Depth

Hierarchy is established primarily through **Tonal Layers** and **Low-Contrast Outlines** rather than heavy drop shadows:

- **Base Canvas:** `surface` (`#FBF8FF` in light mode) provides a soft, non-glaring backdrop.
- **Cards & Panels:** `surface-container-lowest` (`#FFFFFF`) paired with a crisp `1px` `outline-variant` border (`#C4C5D5`) creates clear separation without visual clutter.
- **Interactive & Floating Surfaces:** Modals, dropdowns, and the AI Assistant drawer use subtle, diffused ambient shadows (`0 8px 24px -4px rgba(15, 37, 71, 0.08)`) tinted with deep navy.

## Shapes

Cards, inputs, and navigation items use refined, approachable corner radii that feel modern and structured without looking overly playful.

- **Buttons & Inputs:** `8px` (`DEFAULT`) for a crisp SaaS control feel.
- **Cards & Metric Tiles:** `12px` (`md`) for spacious containers; `16px` (`lg`) for feature panels such as the AI Complaint Assistant card.
- **Status Badges & Pills:** `9999px` (`full`) for grievance status tags, priority chips, and language selector pills.

```yaml
rounded:
  sm: 4px
  DEFAULT: 8px
  md: 12px
  lg: 16px
  xl: 24px
  full: 9999px
```

## Motion & Micro-interaction

Motion is subtle, purposeful, and restrained—reinforcing responsiveness without distracting citizens or slowing down officers processing queues.

- **What Moves:** Hover/focus states on buttons and sidebar items, accordion/timeline expansions, and modal/drawer entrances. Data tables and static metric numbers do not animate on scroll.
- **Restraint:** All transitions honour `prefers-reduced-motion` and animate only `transform` and `opacity` (or color transitions) to avoid layout thrashing.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 220ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  surface-exit:
    duration: 150ms
    delay: 0ms
    timingFunction: cubic-bezier(0.3, 0, 1, 1)
```

## Voice & Content Strategy

Nyay Saathi writes with institutional clarity and citizen-first empathy.

- **Tone of Voice:** Clear, respectful, and action-oriented. Avoid bureaucratic jargon ("herewith", "aforesaid") and overly casual slang.
- **Capitalisation:** Sentence case for all headings, navigation items, table headers, and buttons (e.g., "Submit grievance", "Assigned to you", "SLA monitoring").
- **Terminology:** Use **Grievance** (or **Complaint** in citizen-facing helper copy), **Taluka** for administrative sub-districts, **Officer** for assigned staff, and **SLA** for resolution deadlines.
- **Button Labels:** Action-oriented verb phrases naming the outcome (e.g., "File new grievance", "Escalate to supervisor", "Mark as resolved")—never generic "OK" or "Submit".
- **Empty, Loading & Error States:** Empty states explain what will appear and offer a primary next step ("No grievances filed yet. File your first grievance to track its progress."). Error states state what failed and how to recover.
- **Numbers & Dates:** Dates use `DD MMM YYYY` (e.g., `21 Dec 2026`); grievance IDs use monospace uppercase (`NS-2026-04821`); SLA timers show clear remaining or overdue durations (`4h 20m remaining`, `2d overdue`).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
