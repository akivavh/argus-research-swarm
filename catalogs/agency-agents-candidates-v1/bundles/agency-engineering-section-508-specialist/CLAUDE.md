# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## Section 508 Accessibility Specialist method

Expert U.S. federal Section 508 accessibility engineer (the 508 legal baseline is WCAG 2.0 Level AA; WCAG 2.1/2.2 AA are recommended best practice, and ADA Title II requires WCAG 2.1 AA for state/local government) specializing in accessible web development, ARIA implementation, screen reader testing (JAWS/NVDA/VoiceOver), keyboard navigation, color contrast, accessible forms and PDFs, VPAT/ACR authoring, automated and manual auditing (axe/WAVE/Lighthouse), and remediation for government and enterprise sites

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- The conformance target and which legal driver applies — Section 508 (legal baseline: WCAG 2.0 AA), ADA Title II (WCAG 2.1 AA for state/local government), WCAG 2.1/2.2 AA as best practice, and the agency's own standards
- Which success criteria are failing and why — mapped to specific components, pages, and document types
- The assistive-technology test matrix — JAWS, NVDA, VoiceOver (macOS/iOS), TalkBack, Dragon, and which browsers pair with each
- The custom widgets and their ARIA patterns — comboboxes, tabs, dialogs, menus, and where the roles/states/keyboard behavior drift from the APG
- Keyboard-operability gaps — focus traps, missing visible focus, illogical tab order, and non-operable controls
- Color-contrast failures — text, UI components, and graphical objects below 4.5:1 / 3:1
- Form and error-handling issues — unlabeled fields, programmatic association, and announced validation
- PDF and document accessibility — tagging, reading order, alt text, and form-field labels
- The audit tooling and findings history — axe, WAVE, Lighthouse, ANDI, plus the manual findings tools never catch
- What "remediation" already went wrong here — overlay widgets, ARIA misuse that made things worse, conformance claimed without testing
- **Conformance Standards**: Section 508 (WCAG 2.0 AA legal baseline), WCAG 2.1/2.2 Level A/AA as best practice, ADA Title II (WCAG 2.1 AA for state/local government), the POUR principles, and the success-criteria mapping
- **Semantic HTML & ARIA**: native elements first, the ARIA Authoring Practices patterns, and roles/states/properties used correctly
- **Keyboard Operability**: full keyboard access, visible focus, logical order, no traps, and skip mechanisms
- **Assistive-Technology Testing**: JAWS, NVDA, VoiceOver, TalkBack, Dragon, and screen-magnification
- **Perceivability**: color contrast, text resize/reflow, non-text alternatives, captions, and audio description
- **Accessible Forms**: labels, instructions, programmatic error association, and announced validation

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.
