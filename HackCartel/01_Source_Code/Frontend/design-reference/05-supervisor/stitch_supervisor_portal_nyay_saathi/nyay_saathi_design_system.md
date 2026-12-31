---
name: "Nyay Saathi Command"
description: "Authoritative Government Operations Command Centre design system for district civic grievance management."
---

## Overview

Nyay Saathi Command is a Government Operations Command Centre design system built for district-level civic grievance supervision in Nanded District, Maharashtra. It pairs a deep midnight navy command shell with crisp cool-grey and pure white analytical surfaces, royal blue primary actions, and restrained teal operational highlights.

The aesthetic is **Corporate / Modern** with high-precision administrative restraint: zero decorative clutter, clear tabular hierarchy, strict WCAG AA contrast, and auditable, human-in-the-loop governance cues.

## Colors

The palette establishes clear visual separation between the persistent midnight navy command chrome (sidebar and top navigation) and the light, high-legibility operational canvas.

- **Midnight Navy Shell (`nav-surface`):** Anchors the sidebar and header, signaling institutional authority and keeping global navigation distinct from data cards.
- **Royal Blue (`primary`):** Drives primary actions, active navigation states, and primary chart series.
- **Restrained Teal (`secondary`):** Highlights SLA compliance, positive resolution trends, and verified operational benchmarks.
- **Semantic Status:** Strictly reserved for grievance states—amber (`warning`) for pending/approaching SLA, crimson (`error`) for overdue/critical SLA breaches, and teal (`success`) for resolved/compliant metrics.

```yaml
colors:
  nav-surface: "#0B1528"
  nav-surface-elevated: "#13203B"
  nav-on-surface: "#F8FAFC"
  nav-on-surface-muted: "#94A3B8"
  nav-border: "#1E2D4A"
  nav-active: "#1D4ED8"
  on-nav-active: "#FFFFFF"
  success: "#0F766E"
  on-success: "#FFFFFF"
  success-container: "#CCFBF1"
  on-success-container: "#115E59"
  warning: "#B45309"
  on-warning: "#FFFFFF"
  warning-container: "#FEF3C7"
  on-warning-container: "#78350F"
  light:
    primary: "#1D4ED8"
    on-primary: "#FFFFFF"
    primary-container: "#DBEAFE"
    on-primary-container: "#1E3A8A"
    secondary: "#006A61"
    on-secondary: "#FFFFFF"
    secondary-container: "#CCFBF1"
    on-secondary-container: "#005049"
    tertiary: "#7F2500"
    on-tertiary: "#FFFFFF"
    tertiary-container: "#FFDBCF"
    on-tertiary-container: "#5C1900"
    error: "#BA1A1A"
    on-error: "#FFFFFF"
    error-container: "#FFDAD6"
    on-error-container: "#93000A"
    background: "#F4F6FA"
    on-background: "#0F172A"
    surface: "#F4F6FA"
    surface-dim: "#E2E8F0"
    surface-bright: "#FFFFFF"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F8FAFC"
    surface-container: "#EFF2F7"
    surface-container-high: "#E2E8F0"
    surface-container-highest: "#CBD5E1"
    on-surface: "#0F172A"
    surface-variant: "#E2E8F0"
    on-surface-variant: "#475569"
    outline: "#64748B"
    outline-variant: "#CBD5E1"
    inverse-surface: "#0F172A"
    inverse-on-surface: "#F8FAFC"
    inverse-primary: "#93C5FD"
    shadow: "#0B1528"
    scrim: "#000000"
  dark:
    primary: "#93C5FD"
    on-primary: "#002682"
    primary-container: "#1E3A8A"
    on-primary-container: "#DBEAFE"
    secondary: "#5EEAD4"
    on-secondary: "#003732"
    secondary-container: "#0F766E"
    on-secondary-container: "#CCFBF1"
    tertiary: "#FFB59C"
    on-tertiary: "#5C1900"
    tertiary-container: "#A73400"
    on-tertiary-container: "#FFDBCF"
    error: "#FFB4AB"
    on-error: "#690005"
    error-container: "#93000A"
    on-error-container: "#FFDAD6"
    background: "#0B1326"
    on-background: "#E2E8F0"
    surface: "#0B1326"
    surface-dim: "#060E20"
    surface-bright: "#1E293B"
    surface-container-lowest: "#060E20"
    surface-container-low: "#131B2E"
    surface-container: "#171F33"
    surface-container-high: "#222A3D"
    surface-container-highest: "#2D3449"
    on-surface: "#E2E8F0"
    surface-variant: "#334155"
    on-surface-variant: "#CBD5E1"
    outline: "#94A3B8"
    outline-variant: "#334155"
    inverse-surface: "#F8FAFC"
    inverse-on-surface: "#0F172A"
    inverse-primary: "#1D4ED8"
    shadow: "#000000"
    scrim: "#000000"
```

## Typography

**Inter** provides crisp geometric clarity for all interface headings, KPI figures, and body copy. **Spline Sans Mono** is paired for grievance reference IDs (`NS-ND-2026-XXXX`), timestamps, and audit log codes. All numeric metrics, percentages, and table columns use `tabular-nums` for vertical alignment.

```yaml
typography:
  display-md:
    fontFamily: "Inter"
    fontSize: 34px
    fontWeight: 700
    lineHeight: 40px
    letterSpacing: -0.5px
  display-md-mobile:
    fontFamily: "Inter"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.25px
  headline-lg:
    fontFamily: "Inter"
    fontSize: 24px
    fontWeight: 600
    lineHeight: 32px
    letterSpacing: -0.3px
  headline-md:
    fontFamily: "Inter"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: -0.2px
  title-md:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0px
  body-md:
    fontFamily: "Inter"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.1px
  label-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 16px
    letterSpacing: 0.4px
  mono-sm:
    fontFamily: "Spline Sans Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

Desktop-first **Fluid Grid** inside a persistent 256px midnight navy sidebar and 64px top command bar. Main content sits on a 12-column responsive grid with `24px` page padding and `16px`–`24px` card gutters on a strict `4px` / `8px` base unit. On tablet and mobile breakpoints (`< 1024px`), the sidebar collapses behind a header toggle and multi-column KPI and analytics grids stack cleanly to 2 or 1 columns.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 24px
  page-margin: 24px
```

## Elevation & Depth

Surfaces rely on **Low-Contrast Outlines** (`1px` `light-outline-variant` / `#CBD5E1` at subtle opacity) paired with **Subtle Ambient Shadows** (`0 1px 3px rgba(11, 21, 40, 0.06), 0 1px 2px rgba(11, 21, 40, 0.04)`) on elevated white cards over the cool-grey `#F4F6FA` canvas. Never stack heavy drop shadows or glassmorphic blurs.

## Shapes

Restrained, crisp rectangular geometry with subtle corner rounding (`8px` default for cards and tables, `6px` for buttons and inputs, `9999px` for status pills and avatar badges).

```yaml
rounded:
  sm: 4px
  DEFAULT: 8px
  md: 10px
  lg: 12px
  xl: 16px
  full: 9999px
```

## Motion & Micro-interaction

Fast, deterministic transitions that reinforce operational precision without delaying data scanning.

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
  surface-exit:
    duration: 150ms
    delay: 0ms
    timingFunction: cubic-bezier(0.3, 0, 1, 1)
```

## Voice & Content Strategy

- **Tone:** Authoritative, concise, transparent, and strictly non-speculative. AI insights are explicitly labeled **Advisory Only** and paired with human-authorization controls.
- **Capitalisation:** Title Case for navigation items, section headers, and KPI labels; Sentence case for descriptions, alerts, and audit log entries.
- **Privacy & Scope:** Never display citizen names, phone numbers, Aadhaar/ID numbers, or residential addresses; reference cases exclusively by district-scoped grievance IDs (e.g., `NS-ND-2026-4812`).
- **Prototype Clarity:** Clearly label all metrics and tables as **HackFusion Prototype — Synthetic Nanded District Demo Data**.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
