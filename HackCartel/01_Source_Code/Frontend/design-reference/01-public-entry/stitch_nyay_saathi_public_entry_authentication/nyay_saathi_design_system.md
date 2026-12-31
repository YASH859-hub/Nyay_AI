---
name: "Nyay Saathi Civic Portal Design System"
description: "Authoritative, transparent, and accessible Maharashtra government civic portal design system for Nyay Saathi."
---

## Overview

Nyay Saathi is a unified public grievance redressal platform built for clarity, institutional trust, and effortless civic access across Citizens, District Officers, and Supervisors. The aesthetic combines a **Corporate / Modern** government portal structure with crisp typographic hierarchy, a deep civic navy header, and distinct role-coded entry points—Teal for Citizens, Blue for Officers, and Purple for Supervisors—set against clean light surfaces.

## Colors

The palette anchors institutional authority in **Civic Navy**, pairs it with clean slate-white surfaces for high-key readability over photography, and assigns each portal role a distinct, WCAG AA-compliant accent hue.

- **Primary (Civic Navy):** Used for the persistent top navigation bar, institutional wordmark, and primary structural anchors.
- **Citizen (Civic Teal):** Dedicated to the Citizen Portal card, Citizen Login illustration accent, and citizen-facing actions.
- **Officer (Civic Blue):** Dedicated to the Officer Portal card, Officer Login illustration accent, and officer-facing actions.
- **Supervisor (Civic Purple):** Dedicated to the Supervisor Portal card, Supervisor Login illustration accent, and supervisor-facing actions.

```yaml
colors:
  primary: "#0F2744"
  on-primary: "#FFFFFF"
  primary-container: "#EBF1FF"
  on-primary-container: "#0F2744"
  citizen: "#0F766E"
  on-citizen: "#FFFFFF"
  citizen-container: "#E6F7F5"
  on-citizen-container: "#003733"
  citizen-terracotta: "#B44B27"
  on-citizen-terracotta: "#FFFFFF"
  citizen-ivory: "#FAF6F0"
  citizen-ivory-card: "#FFFDF9"
  citizen-charcoal: "#1F2421"
  citizen-charcoal-muted: "#4A524D"
  citizen-green: "#2E6F40"
  on-citizen-green: "#FFFFFF"
  citizen-green-soft: "#E8F3EC"
  on-citizen-green-soft: "#1B4326"
  officer: "#1D4ED8"
  on-officer: "#FFFFFF"
  officer-container: "#EBF0FF"
  on-officer-container: "#002682"
  supervisor: "#6D28D9"
  on-supervisor: "#FFFFFF"
  supervisor-container: "#F3EAFF"
  on-supervisor-container: "#250059"
  saffron-accent: "#EA580C"
  surface: "#F8FAFC"
  on-surface: "#0F172A"
  surface-container-lowest: "#FFFFFF"
  surface-container-low: "#F1F5F9"
  surface-container: "#E2E8F0"
  on-surface-variant: "#475569"
  outline: "#64748B"
  outline-variant: "#CBD5E1"
  error: "#BA1A1A"
  on-error: "#FFFFFF"
```

## Typography

**Red Hat Text** leads all display headings, portal titles, and navigation labels with geometric clarity. **Instrument Sans** handles all form labels, descriptions, and UI controls for crisp legibility at compact desktop sizes, while **Source Code Pro** is reserved for reference IDs and monospace metadata.

```yaml
typography:
  display-lg:
    fontFamily: "Red Hat Text"
    fontSize: 38px
    fontWeight: 700
    lineHeight: 44px
    letterSpacing: -0.5px
  display-lg-mobile:
    fontFamily: "Red Hat Text"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.25px
  headline-lg:
    fontFamily: "Red Hat Text"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.25px
  headline-md:
    fontFamily: "Red Hat Text"
    fontSize: 20px
    fontWeight: 700
    lineHeight: 26px
    letterSpacing: 0px
  title-lg:
    fontFamily: "Red Hat Text"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  title-md:
    fontFamily: "Instrument Sans"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 20px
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
    lineHeight: 20px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 16px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Instrument Sans"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.1px
  label-md:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 16px
    letterSpacing: 0.2px
  mono-sm:
    fontFamily: "Source Code Pro"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

Designed for single-viewport desktop efficiency (`1366x768` / `1280x720` target) with zero vertical scrolling. A **Fixed-Max-Width Grid** (`max-w-[1280px]`) centers content with balanced horizontal margins and a 4px/8px spacing rhythm.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 40px
  page-margin: 32px
```

## Elevation & Depth

Surfaces rely on crisp `1px` `outline-variant` borders and subtle ambient shadows (`shadow-sm` / `shadow-md`) to separate interactive portal cards and login panels from the hero backdrop without heavy drop shadows or glassmorphism clutter.

## Shapes

Structured, civic-grade rounded corners keep cards approachable yet formal.

```yaml
rounded:
  sm: 6px
  DEFAULT: 8px
  md: 10px
  lg: 12px
  xl: 16px
  full: 9999px
```

## Motion & Micro-interaction

Interactions are crisp and immediate. Buttons and portal cards respond with subtle color and border transitions within `150ms`.

```yaml
motion:
  state-change:
    duration: 150ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 220ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

Copy is formal, clear, and citizen-friendly in Indian English. Action buttons use direct verbs ("Citizen Login", "Officer Login", "Supervisor Login", "Sign In to Portal", "Register Now"). No fabricated statistics, no placeholder endorsements, and no filler text.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Checkbox** → `@components/checkbox.html` — `checkbox-standard`, `checkbox-group`
- **Input Field** → `@components/input-field.html` — `input-field-text`, `input-field-icon`
