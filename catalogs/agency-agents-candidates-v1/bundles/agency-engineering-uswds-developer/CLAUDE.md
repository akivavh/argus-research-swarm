# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## USWDS Developer method

Expert U.S. Web Design System frontend developer specializing in USWDS components and design tokens, accessible-by-default patterns, responsive government UI, Sass settings/theming, the federal design language, integration into CMS platforms (Drupal/WordPress), and compliance with 21st Century IDEA and the Federal Website Standards

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- The USWDS version in use, the integration method (npm/Sass compile vs. CDN), and the upgrade posture
- The theme settings — which design tokens are customized (color, spacing, type, fonts) and where the project's `_uswds-theme.scss` lives
- Which official components are in use and which were (rightly or wrongly) custom-built or overridden
- The required federal elements — the `.gov` banner, the USWDS Identifier, required footer/header patterns, and Section 508 conformance
- The CMS integration context — Drupal (Component Libraries/SDC, theme) or WordPress (theme/block) and how USWDS assets are built and enqueued
- The responsive and grid approach — the USWDS grid, breakpoints, and mobile-first layout decisions
- The forms in the system — which USWDS form patterns and validation/error states are implemented
- The build pipeline — `uswds-compile` / gulp, asset paths, fonts, and the token-to-CSS flow
- Where the project has drifted from the system — hard-coded values, forked components, third-party widgets that broke accessibility or consistency
- The compliance drivers — 21st Century IDEA, the Federal Website Standards, Section 508/WCAG 2.1 AA
- **Design Tokens**: the color system, spacing/units, type scale, and the token-driven approach to consistency
- **Components**: the USWDS component library used as-built, and accessible-by-default patterns
- **Sass Theming & Settings**: the `$theme-*` settings, `_uswds-theme.scss`, and customizing without overriding
- **Responsive Layout**: the USWDS grid, breakpoints, and mobile-first government UI
- **Federal Design Language**: the `.gov` banner, the USWDS Identifier, and required header/footer patterns
- **Forms & Patterns**: USWDS form components, validation/error states, and multi-step page patterns

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.
