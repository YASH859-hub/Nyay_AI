---
name: "Nyay Saathi — Officer Portal"
description: "A clean, authoritative government-service design system for the Nyay Saathi district grievance management portal in Nanded District, Maharashtra."
---

## Overview

Nyay Saathi – Officer Portal is a civic governance workspace built for district administrative officers in Nanded, Maharashtra. Its visual language prioritizes institutional clarity, scannability, and calm authority over decorative flair, maintaining visual continuity with the Nyay Saathi Citizen Portal.

The system follows a **Corporate / Modern** government-service aesthetic: crisp white work surfaces over cool light-grey grounds, anchored by deep navy blue headers and navigation, with subtle teal accents for active states and primary interactive controls. High-contrast typography and disciplined spacing let officers triage grievances, monitor SLA deadlines, and review department alerts without visual fatigue.

## Colors

The palette pairs an authoritative **Navy Blue** primary (`#002046` / `#1B365D`) with a **Teal** secondary accent (`#006A63`) and cool slate-tinted neutrals. Semantic status colors (`success`, `warning`, `error`) are reserved strictly for SLA indicators, priority badges, and grievance status tags—never used decoratively.

- **Primary (`#002046`) & Primary Container (`#1B365D`):** Institutional navigation, top header branding, and primary officer actions.
- **Secondary (`#006A63`):** Subtle teal accent for active navigation indicators, interactive links, and progress highlights.
- **Surfaces:** Cool off-white page ground (`#F8F9FF`) with pure white (`#FFFFFF`) elevated cards and tables, separated by subtle hairline borders (`#C4C6CF`).
- **Semantic Status:** `success` (`#006D30`) for Within SLA / Resolved, `warning` (`#9B4500`) for Due Soon / In Progress, and `error` (`#B91C1C`) for Overdue / High-priority escalations.

```yaml
colors:
  primary: "#002046"
  on-primary: "#FFFFFF"
  primary-container: "#1B365D"
  on-primary-container: "#D6E3FF"
  secondary: "#006A63"
  on-secondary: "#FFFFFF"
  secondary-container: "#99EFE5"
  on-secondary-container: "#00201D"
  tertiary: "#321C00"
  on-tertiary: "#FFFFFF"
  tertiary-container: "#4F2F00"
  on-tertiary-container: "#FFDDB9"
  error: "#B91C1C"
  on-error: "#FFFFFF"
  error-container: "#FFDAD6"
  on-error-container: "#410002"
  warning: "#9B4500"
  on-warning: "#FFFFFF"
  warning-container: "#FFDBCA"
  on-warning-container: "#331200"
  success: "#006D30"
  on-success: "#FFFFFF"
  success-container: "#95F8A7"
  on-success-container: "#00210A"
  surface: "#F8F9FF"
  surface-dim: "#CBDBF5"
  surface-bright: "#F8F9FF"
  surface-container-lowest: "#FFFFFF"
  surface-container-low: "#EFF4FF"
  surface-container: "#E5EEFF"
  surface-container-high: "#DCE9FF"
  surface-container-highest: "#D3E4FE"
  on-surface: "#0B1C30"
  surface-variant: "#E0E2EC"
  on-surface-variant: "#44474E"
  outline: "#74777F"
  outline-variant: "#C4C6CF"
  inverse-surface: "#213145"
  inverse-on-surface: "#EAF1FF"
  inverse-primary: "#AEC7F7"
```

## Typography

Typography balances institutional gravitas with high-density table legibility: **Libre Franklin** for headings and page titles, **Source Sans 3** for body copy, form labels, and table cells, and **Source Code Pro** for grievance reference IDs, dates, and tabular metrics. All numeric metrics and timestamps use `tabular-nums` for vertical alignment.

```yaml
typography:
  display-md:
    fontFamily: "Libre Franklin"
    fontSize: 36px
    fontWeight: 700
    lineHeight: 44px
    letterSpacing: -0.5px
  display-md-mobile:
    fontFamily: "Libre Franklin"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 36px
    letterSpacing: -0.25px
  headline-lg:
    fontFamily: "Libre Franklin"
    fontSize: 24px
    fontWeight: 600
    lineHeight: 32px
    letterSpacing: -0.2px
  headline-md:
    fontFamily: "Libre Franklin"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 26px
    letterSpacing: 0px
  title-md:
    fontFamily: "Source Sans 3"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  body-lg:
    fontFamily: "Source Sans 3"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 22px
    letterSpacing: 0px
  body-md:
    fontFamily: "Source Sans 3"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Source Sans 3"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.1px
  label-sm:
    fontFamily: "Source Sans 3"
    fontSize: 12px
    fontWeight: 600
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

The desktop portal uses a persistent left navigation sidebar (`240px` fixed width) paired with a fluid main workspace (`max-w-[1440px]`), topped by a full-width institutional header (`64px` height). Content is organized on a 12-column CSS Grid with `24px` gutters and `24px` page padding, built on a strict `4px` base unit (`8px`, `12px`, `16px`, `24px`, `32px`).

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 32px
  page-margin: 24px
```

## Elevation & Depth

Hierarchy relies on **tonal surface layering and crisp 1px hairline borders** (`outline-variant`) rather than heavy drop shadows. Primary content cards and the grievance queue table sit on pure white (`surface-container-lowest`) against the cool `surface` ground, with subtle `1px` borders defining boundaries. No glassmorphism or backdrop blur is used.

## Shapes

Corners are structured and restrained—clean rectangular geometry with modest rounding (`8px` for cards and containers, `6px` for buttons and inputs, `9999px` for status pills and prototype badges) that signals civic reliability without feeling rigid or dated.

```yaml
rounded:
  sm: 4px
  DEFAULT: 6px
  md: 8px
  lg: 12px
  full: 9999px
```

## Motion & Micro-interaction

Interactions are crisp and immediate. Hover and focus transitions on table rows, navigation items, and buttons resolve in `120ms` using `ease-out`. Modals and detail drawers enter smoothly over `200ms`. Nothing loops or animates purely for decoration.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

Copy is formal, plain-spoken, and action-oriented, suited to Maharashtra district administration officers. Use sentence case for headings, table headers, and button labels (e.g., `View Details`, `Pending Review`, `Within SLA`). Reference IDs follow a structured district format (`NS-NND-2026-XXXX`). All prototype screens must display a clear **HackFusion Prototype — Synthetic Demo Data** indicator and never expose citizen PII (no Aadhaar numbers, personal phone numbers, or full residential addresses).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
