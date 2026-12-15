---
name: "淡鹅黄提示词实验室 (Pale Gosling Yellow Prompt Lab)"
description: "A soft, pale gosling-yellow and warm-ivory design system for a calm, low-glare AI prompt optimization workbench."
---

## Overview

**淡鹅黄提示词实验室 (Pale Gosling Yellow Prompt Lab)** creates a light, airy, and low-glare workspace for prompt engineering and evaluation. Replacing heavy dark rails and saturated amber with soft gosling yellow (`#F5E393`), warm ivory (`#FFF9ED`), and muted olive-charcoal text (`#363225`), the interface feels calm, approachable, and effortless to read over long sessions.

- **Style:** Soft Light Editorial Technical — pale cream-yellow tonal layers, delicate warm borders, and gentle gosling-yellow focal highlights.
- **Theme Polarity:** Light-throughout workspace (`#FFF9ED` ivory ground, `#FFFFFF` elevated cards, `#F4EDDD` pale cream sidebar) with zero harsh black-on-yellow contrast.

## Colors

The palette is derived from a soft gosling-yellow seed (`#EBD98A`), yielding pale butter-cream surfaces, gentle gosling-yellow containers (`primary-container: #F5E393`), and muted olive-ochre accents (`primary: #6C5F1D`).

- **Primary & Gosling Yellow (`#F5E393` / `#6C5F1D`):** Soft gosling-yellow (`primary-container`) for primary buttons, active navigation pills, and key highlights paired with deep olive-ochre text (`on-primary-container: #5E5110`), alongside muted ochre (`primary`) for links and subtle emphasis.
- **Surfaces:** Airy warm ivory (`#FFF9ED`) page canvas stepping cleanly to crisp white (`#FFFFFF`) work cards and pale cream (`#FAF3E4` / `#F4EDDD`) sidebar and callout zones.
- **Sidebar Rail:** Uses light tonal surface tokens (`light-surface-container: #F4EDDD`, `light-on-surface: #363225`) with a soft gosling-yellow active pill (`bg-light-primary-container text-light-on-primary-container`) so the entire page stays light and cohesive.

```yaml
colors:
  light:
    primary: "#6C5F1D"
    on-primary: "#FFF8EA"
    primary-container: "#F5E393"
    on-primary-container: "#5E5110"
    secondary: "#665F41"
    on-secondary: "#FFF8EA"
    secondary-container: "#EDE2BC"
    on-secondary-container: "#595235"
    tertiary: "#7E572A"
    on-tertiary: "#FFF7F3"
    tertiary-container: "#FCC890"
    on-tertiary-container: "#634014"
    error: "#A73B21"
    on-error: "#FFF7F6"
    error-container: "#FD795A"
    on-error-container: "#6E1400"
    background: "#FFF9ED"
    on-background: "#363225"
    surface: "#FFF9ED"
    surface-dim: "#E1DAC6"
    surface-bright: "#FFF9ED"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#FAF3E4"
    surface-container: "#F4EDDD"
    surface-container-high: "#EFE8D6"
    surface-container-highest: "#E9E2CE"
    on-surface: "#363225"
    surface-variant: "#E9E2CE"
    on-surface-variant: "#635F50"
    outline: "#807B6A"
    outline-variant: "#B8B29F"
    inverse-surface: "#100E08"
    inverse-on-surface: "#A19C92"
    inverse-primary: "#FEEB9A"
    shadow: "#000000"
    scrim: "#000000"
    success: "#176D32"
    on-success: "#FFFFFF"
    success-container: "#A2F6AC"
    on-success-container: "#002109"
    warning: "#865300"
    on-warning: "#FFFFFF"
    warning-container: "#FFDDB9"
    on-warning-container: "#2B1700"
  dark:
    primary: "#D5C789"
    on-primary: "#49400F"
    primary-container: "#5D5220"
    on-primary-container: "#F3E3A3"
    secondary: "#D1C6A2"
    on-secondary: "#464025"
    secondary-container: "#413B20"
    on-secondary-container: "#C9BF9B"
    tertiary: "#FFD9B3"
    on-tertiary: "#6D481C"
    tertiary-container: "#FCC890"
    on-tertiary-container: "#634014"
    error: "#F97758"
    on-error: "#450900"
    error-container: "#85230A"
    on-error-container: "#FF9B82"
    background: "#100E08"
    on-background: "#ECE5D1"
    surface: "#100E08"
    surface-dim: "#100E08"
    surface-bright: "#2F2C1F"
    surface-container-lowest: "#000000"
    surface-container-low: "#15130B"
    surface-container: "#1C1A10"
    surface-container-high: "#222015"
    surface-container-highest: "#292619"
    on-surface: "#ECE5D1"
    surface-variant: "#292619"
    on-surface-variant: "#B1AB99"
    outline: "#7A7565"
    outline-variant: "#4C4839"
    inverse-surface: "#FFF9ED"
    inverse-on-surface: "#58554C"
    inverse-primary: "#6A5F2C"
    shadow: "#000000"
    scrim: "#000000"
    success: "#87D992"
    on-success: "#003914"
    success-container: "#005321"
    on-success-container: "#A2F6AC"
    warning: "#FFB962"
    on-warning: "#472A00"
    warning-container: "#663E00"
    on-warning-container: "#FFDDB9"
```

## Typography

**Space Grotesk** gives page titles, metric readouts, and section headers a crisp technical geometry, while **Geist** handles dense Chinese/English body copy, form labels, and table cells with high legibility. **Space Mono** is reserved for prompt variable tokens (`{{input}}`), run IDs, JSON payloads, and tabular token counts.

```yaml
typography:
  display-lg:
    fontFamily: "Space Grotesk"
    fontSize: 36px
    fontWeight: 700
    lineHeight: 44px
    letterSpacing: -0.5px
  display-lg-mobile:
    fontFamily: "Space Grotesk"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 36px
    letterSpacing: -0.25px
  headline-lg:
    fontFamily: "Space Grotesk"
    fontSize: 24px
    fontWeight: 700
    lineHeight: 32px
    letterSpacing: -0.25px
  headline-md:
    fontFamily: "Space Grotesk"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 26px
    letterSpacing: 0px
  title-lg:
    fontFamily: "Geist"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: 0px
  title-md:
    fontFamily: "Geist"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0px
  body-md:
    fontFamily: "Geist"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 22px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Geist"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Geist"
    fontSize: 14px
    fontWeight: 500
    lineHeight: 20px
    letterSpacing: 0px
  label-md:
    fontFamily: "Geist"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.1px
  label-sm:
    fontFamily: "Geist"
    fontSize: 11px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.2px
  mono-sm:
    fontFamily: "Space Mono"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
```

## Layout & Spacing

Desktop-first application shell (`1280px+` viewport): a fixed `256px` (`w-64`) left navigation rail (`light-surface-container`) paired with a fluid main content area (`light-surface`, `max-w-5xl` / `1024px` centered container with `32px` page padding). Cards and form sections use a strict `8px` spacing scale (`4px` half-step for tight badge/icon gaps).

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 24px
  page-margin: 32px
```

## Elevation & Depth

Hierarchy is achieved through **tonal layering** and **hairline warm-sand borders** (`border-light-outline-variant`) rather than heavy drop shadows:

- **Base Canvas:** `bg-light-surface` (`#FFF9ED`)
- **Primary Work Cards:** `bg-light-surface-container-lowest` (`#FFFFFF`) with `1px` `border-light-outline-variant` and a whisper-soft warm shadow (`shadow-sm`).
- **Nested Callouts / Sub-cards:** `bg-light-surface-container-low` (`#FAF3E4`) or `bg-light-surface-container` (`#F4EDDD`) with `border-light-outline-variant/60` — no extra shadow.
- **Active Accent Stripes:** Use a crisp `4px` soft gosling-yellow indicator pill (`bg-light-primary-container`) beside section headings rather than full-card `border-l-4` stripes.

## Shapes

Approachable yet structured corners: `8px` (`DEFAULT`) for inputs, buttons, and inner panels; `12px` (`md`) for primary cards; `16px` (`lg`) for feature hero cards; and `9999px` (`full`) for status pills and step chips.

```yaml
rounded:
  sm: 4px
  DEFAULT: 8px
  md: 12px
  lg: 16px
  xl: 20px
  full: 9999px
```

## Motion & Micro-interaction

Interactions feel crisp and responsive without distracting from dense reading and evaluation tasks.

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

- **Tone of Voice:** Direct, concise, and local-first. Zero redundant AI explanatory paragraphs or filler copy—show only core actions, status badges, metrics, and form fields.
- **Terminology:** Keep domain terms consistent across all screens (`基线提示词`, `候选版`, `评价协议`, `独立考题验证`, `本地计算 · 127.0.0.1`).
- **Action Labels:** Use clear outcome-oriented Chinese verb phrases (`创建项目`, `打开示例项目`, `进入`, `保存优化目标`, `启动自动优化`).
- **Numbers & Metrics:** Always apply `tabular-nums` to scores, token counts, percentages, and timestamps (`YYYY-MM-DD HH:mm`).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Input Field** → `@components/input-field.html` — `input-field-text`, `input-field-icon`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
