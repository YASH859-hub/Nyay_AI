---
name: "Nyay Saathi Civic Design System"
description: "An accessible, trustworthy mobile-first civic design system for Nyay Saathi, Nanded District's citizen grievance portal."
---

## Overview

Nyay Saathi is a district grievance management platform for citizens of Nanded District, Maharashtra. The interface embodies **Civic Modernism**: calm, structured, and reassuring, built for citizens of varying digital literacy on mobile devices. It prioritizes legibility, generous touch targets, clear status communication, and strict transparency about prototype demonstration data.

## Colors

The palette pairs an authoritative **Civic Navy** primary with a **Subtle Teal** secondary accent against clean, high-contrast white and soft cool-tinted neutral surfaces. Semantic colors (success green, warning amber, error red) are reserved strictly for grievance statuses and prototype safety indicators.

```yaml
colors:
  light:
    primary: "#002046"
    on-primary: "#FFFFFF"
    primary-container: "#1B365D"
    on-primary-container: "#FFFFFF"
    secondary: "#006A63"
    on-secondary: "#FFFFFF"
    secondary-container: "#99EFE5"
    on-secondary-container: "#003733"
    tertiary: "#321C00"
    on-tertiary: "#FFFFFF"
    tertiary-container: "#4F2F00"
    on-tertiary-container: "#FFEEDE"
    error: "#B91C1C"
    on-error: "#FFFFFF"
    error-container: "#FFDAD6"
    on-error-container: "#93000B"
    warning: "#9B4500"
    on-warning: "#FFFFFF"
    warning-container: "#FFDBCA"
    on-warning-container: "#331200"
    success: "#006D30"
    on-success: "#FFFFFF"
    success-container: "#95F8A7"
    on-success-container: "#00210A"
    background: "#F8F9FF"
    on-background: "#0D1C2E"
    surface: "#F8F9FF"
    surface-dim: "#CCDBF3"
    surface-bright: "#FFFFFF"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#EFF4FF"
    surface-container: "#E6EEFF"
    surface-container-high: "#DCE9FF"
    surface-container-highest: "#D5E3FC"
    on-surface: "#0D1C2E"
    surface-variant: "#E0E2EC"
    on-surface-variant: "#44474E"
    outline: "#74777F"
    outline-variant: "#C4C6CF"
    inverse-surface: "#233144"
    inverse-on-surface: "#EAF1FF"
    inverse-primary: "#AEC7F7"
    shadow: "#000000"
    scrim: "#000000"
```

## Typography

The typography system uses **Atkinson Hyperlegible Next** for headings and titles to maximize character distinction, **Open Sans** at a comfortable `16px` base size for body copy, and **Sometype Mono** for grievance reference IDs and numeric codes.

```yaml
typography:
  headline-lg:
    fontFamily: "Atkinson Hyperlegible Next"
    fontSize: 26px
    fontWeight: 700
    lineHeight: 32px
    letterSpacing: -0.25px
  headline-md:
    fontFamily: "Atkinson Hyperlegible Next"
    fontSize: 22px
    fontWeight: 700
    lineHeight: 28px
    letterSpacing: -0.15px
  headline-sm:
    fontFamily: "Atkinson Hyperlegible Next"
    fontSize: 18px
    fontWeight: 700
    lineHeight: 24px
    letterSpacing: 0px
  title-lg:
    fontFamily: "Atkinson Hyperlegible Next"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  title-md:
    fontFamily: "Open Sans"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: 0px
  title-sm:
    fontFamily: "Open Sans"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0.1px
  body-lg:
    fontFamily: "Open Sans"
    fontSize: 18px
    fontWeight: 400
    lineHeight: 26px
    letterSpacing: 0px
  body-md:
    fontFamily: "Open Sans"
    fontSize: 16px
    fontWeight: 400
    lineHeight: 24px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Open Sans"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0.1px
  label-lg:
    fontFamily: "Open Sans"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0.1px
  label-md:
    fontFamily: "Open Sans"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.2px
  label-sm:
    fontFamily: "Open Sans"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 16px
    letterSpacing: 0.25px
  mono-sm:
    fontFamily: "Sometype Mono"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
```

## Layout & Spacing

Mobile-first single-column layout (`390px` viewport) with `16px` horizontal page margins and a strict `4px`/`8px` spacing scale. Interactive controls enforce a minimum `48px` touch target height. Fixed bottom navigation is paired with generous bottom content padding (`96px`) so no content is obscured.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 12px
  gutter-lg: 16px
  gutter-xl: 24px
  section: 24px
  page-margin: 16px
```

## Elevation & Depth

Hierarchy relies on **tonal surface layering** (`surface` → `surface-container-lowest` white cards → `surface-container-low` callouts) paired with crisp `1px` low-contrast `outline-variant` borders. Avoid heavy drop shadows, glassmorphism, backdrop blurs, and decorative gradients.

## Shapes

Cards and primary action buttons use modest, approachable rounded corners (`12px`) that feel structured rather than playful. Status badges and language chips use pill or small rounded corners (`8px` or `full`).

```yaml
rounded:
  sm: 6px
  DEFAULT: 8px
  md: 12px
  lg: 16px
  full: 9999px
```

## Motion & Micro-interaction

Transitions are understated and immediate, limited to `opacity`, `transform`, and color shifts. Nothing loops or pulses decoratively.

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

- **Tone:** Respectful, clear, and helpful ("Namaskar! Welcome to Nyay Saathi"). Avoid bureaucratic jargon or promotional hype.
- **Capitalisation:** Sentence case for body copy and descriptions; Title Case for navigation items, action buttons, and section headings.
- **Prototype Transparency:** Explicitly mark demonstration metrics and records as synthetic demo data ("HackFusion Prototype • Synthetic Demo Data Only").
- **AI Assistance:** Position the assistant strictly as a drafting and guidance aid, never as an automated decision-maker.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
