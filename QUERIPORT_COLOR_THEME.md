# Queriport — Application-wide light and dark color implementation contract

**Version:** 1.0 | **Date:** 2026-12-30 | **Audience:** AI coding agent with access to the Queriport repository
**Companion:** [QUERIPORT_FONT_THEME.md](./QUERIPORT_FONT_THEME.md)

## 1. Mission, decisions and boundaries

Apply one semantic color system to every existing Queriport frontend, with coherent light/dark mode and a matching embedded widget. Preserve the finalized TURN mark and Contour to Core movement; use color variants, not new geometry or animation. No new pages, backend logic, tenant/auth changes, database/schema changes or redesign of existing screen structure.

**Established brand direction:** Forest Ink #243E36, Signal Mint #B8F2C2, Midnight Forest #162921, Warm Paper #F4F3E8. Space Grotesk is the primary font, governed by the companion document.

**Implementation decisions introduced in this contract:** semantic surface/status/interaction colors, stronger muted text, accessible focus colors and specific hover/active states. These are proposed migration specifications, not previously owner-approved separate brand colors.

**Accessibility correction:** Earlier muted light #65756C gives 4.36:1 on Warm Paper, below the normal-text target. Use #5B6D63 instead. Earlier dark muted #91A79B gives 3.86:1 on #2B493D, so use #A3B8AA. Mint is not normal text on a light background: use deep green link text and Mint as a fill paired with dark text. Keep approved core palette intact.

**Unverified boundary:** No repository was supplied to the specification writer. Actual file paths, UI framework, theme provider, public embed configuration and CSP are not known. All examples are conditional. The coding agent must discover actual paths before editing.

## 2. Inventory and single source of truth

- [ ] Read companion contract, applicable AGENTS.md, READMEs and project conventions. Record current Git HEAD/status if available; preserve unrelated changes.
- [ ] Discover all frontend package roots, entry layouts/router, global stylesheet, theme config, theme provider, existing preference storage, Tailwind version and component library, widget renderer/preview/embed entry, iframe/shadow DOM, Markdown/citation renderer, portals, charts, SVG/animation assets, public and auth/admin pages. Inspect client/server theme responsibilities.
- [ ] Record existing palette and theme selectors, actual files and component variants. Search for #hex, rgb/hsl/oklch, CSS named colors when actively used, gradients, bg-/text-/border-/ring-/fill-/stroke-/shadow- utilities, inline color style, CSS variables, SVG paint, chart palettes, syntax highlighting, third-party widget customization params. Ignore generated/vendor assets, dependency trees and original document content; inspect first-party wrappers.
- [ ] Produce a migration inventory in the final implementation report: actual relative path, symbol, old color/state, intended semantic token, and test. Mark each discovered root and each surface in section 6 present, absent or blocked. Do not invent app/globals.css if the repo uses a different path.
- [ ] Capture baseline before changes and run available lint/build/typecheck/tests. Record failures that already exist.

Typical first-party searches (adapt to actual paths and tools):
```sh
git status --short
rg --files -g '!node_modules' -g '!.next' -g '!dist' -g '!build'
rg -n -i '#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(|oklch\(|color:|background:|bg-|text-|border-|ring-|fill-|stroke-|dark:|data-theme|themeprovider' --glob '!**/node_modules/**' --glob '!**/.next/**' --glob '!**/dist/**'
```
For utility matches, distinguish color classes from size/layout classes. No blind global replacement.

## 3. Canonical semantic tokens

Use one existing shared token layer as the source of truth (existing CSS variables, or equivalent theme object if that is the actual architecture). Token name = --qp-{role}. Values are sRGB hex, opaque unless explicitly defined. Root defaults light. Dark overrides same roles. Use the existing app theme selector strategy (class, data attribute or provider), not multiple competing systems.

### 3.1 Brand primitives — invariant across modes

| Role | Value | Use |
|---|---|---|
| brand-forest | #243E36 | core logo on light; primary light button |
| brand-mint | #B8F2C2 | dark logo; dark CTA; highlighted fills |
| brand-midnight | #162921 | dark canvas; on-mint foreground |
| brand-paper | #F4F3E8 | light canvas; dark foreground |
| brand-trace | #529780 | existing Contour to Core decorative gradient start |
| brand-trace-light | #F4FFED | existing decorative gradient highlight |

Define these once, then reference with var() in semantic values when identical. Primitives are not direct component styling APIs except logo/illustration/animation.

### 3.2 Surfaces, text, borders and interaction

| Role | Light | Dark | Use |
|---|---|---|---|
| canvas | #F4F3E8 | #162921 | page/body/app shell |
| surface | #FFFFFF | #1D332A | cards, chat assistant panel, dialogs, composer |
| surface-subtle | #E8EEE7 | #243E36 | sidebars/panels, alternate rows, code base |
| surface-hover | #E8EEE7 | #243E36 | neutral interactive hover |
| surface-selected | #E3F2E5 | #2B493D | selected row/link/suggestion, user bubble |
| text | #243E36 | #F4F3E8 | headings, body, primary icons |
| text-secondary | #50665C | #B9CFC2 | helper and supporting text |
| text-muted | #5B6D63 | #A3B8AA | metadata, placeholders, citations not linked |
| border | #C9D4CA | #436455 | decorative separators only |
| border-control | #78897E | #78A18B | required control/panel outline or state boundary |
| primary | #243E36 | #B8F2C2 | main action fill |
| primary-hover | #36584B | #A2DFB0 | main action hover |
| primary-active | #162921 | #84C996 | main action pressed |
| on-primary | #FFFFFF | #162921 | primary action text/icon on all 3 fills |
| accent | #B8F2C2 | #B8F2C2 | normal mint badge/highlight fill |
| on-accent | #243E36 | #243E36 | text/icons on mint; never white |
| link | #2D6A52 | #B8F2C2 | inline links, source links, selected icons |
| focus | #2D6A52 | #B8F2C2 | focus indicator on standard background |
| selection-bg | #B8F2C2 | #B8F2C2 | browser text selection |
| selection-text | #162921 | #162921 | selected text |
| disabled-bg | #E8EEE7 | #243E36 | unavailable controls |
| disabled-text | #5B6D63 | #A3B8AA | disabled foreground |
| skeleton | #DDE7DE | #2B493D | nonessential skeleton fill |
| overlay | rgba(22,41,33,.52) | rgba(0,0,0,.60) | modal backdrop, not text |

Use border-control for meaningful control boundaries (ordinary border is intentionally subdued). Disabled controls preserve readable text where possible; use actual disabled semantics, not just color. Selected states additionally use icon, checkmark or aria-current/selected and distinct boundary as appropriate. Avoid blanket opacity on content.

### 3.3 Status and semantic feedback

Each row is text/icon foreground paired with its own pale/tinted surface. Status fill is optional for inline badges but check foreground on the actual base. Do not place muted text over these colored states without contrast test.

| Status | Light bg | Light fg | Dark bg | Dark fg |
|---|---|---|---|---|
| success | #E1F4E5 | #17603D | #244A36 | #D5F7D9 |
| warning | #FFF0D1 | #815208 | #4B3820 | #FFE0A3 |
| error | #FCE7E8 | #A12636 | #4B2830 | #FFC0C3 |
| info | #E5F0FF | #255A88 | #263C50 | #C1DBFF |

Token names: --qp-success-bg / --qp-success-fg, --qp-warning-bg / --qp-warning-fg, --qp-error-bg / --qp-error-fg, --qp-info-bg / --qp-info-fg. Use corresponding foreground for meaningful badge outline or icon if needed.

| Role | Light | Dark |
|---|---|---|
| danger | #A12636 | #FFC0C3 |
| danger-hover | #881B2A | #FFD5D7 |
| danger-active | #741622 | #FFABA9 |
| on-danger | #FFFFFF | #162921 |

Deletion/revocation buttons use these independently of general error badges. Confirm risky existing actions using existing dialog behavior, without adding new business flows. Never use green success to imply a retrieved answer is factually correct; status represents actual system state.

### 3.4 Contrast contract and measured examples

All ordinary foreground/background pairs for text target WCAG AA 4.5:1; large text 3:1; meaningful graphical/control boundaries 3:1 against adjacent colors. Use the actual rendered pair including compositing; no rounding upward to pass. These are measured sRGB ratios for proposed opaque pairs (approximate two decimals):

| Pair | Ratio |
|---|---:|
| Forest Ink / Warm Paper | 10.36 |
| Light secondary / Warm Paper | 5.55 |
| New light muted / Warm Paper | 4.94 |
| New light muted / light subtle | 4.67 |
| Light link / light selected | 5.49 |
| Light control border / light selected | 3.19 |
| Warm Paper / Midnight Forest | 13.71 |
| Dark secondary / dark selected | 6.01 |
| New dark muted / dark selected | 4.71 |
| Dark control border / dark selected | 3.42 |
| White / light primary | 11.56 |
| Midnight Forest / dark primary | 12.03 |
| Forest Ink / Mint | 9.09 |
| Light success fg/bg | 6.58 |
| Light warning fg/bg | 5.93 |
| Light error fg/bg | 6.23 |
| Light info fg/bg | 6.30 |
| Dark success fg/bg | 8.60 |
| Dark warning fg/bg | 8.72 |
| Dark error fg/bg | 8.25 |
| Dark info fg/bg | 8.05 |

Static verification of this token table passed 86 contrast assertions: four text roles on five standard surfaces, nine action/accent/selection/disabled pairs, control and focus borders on five standard surfaces, and four status pairs, for each theme. Do not interpret these measurements as an exhaustive runtime audit. In implementation verify all actual pairs, including primary hover/active, danger states, focus indicators, charts, transient overlays, nested panels, disabled exceptions, widget user colors and syntax highlight. Surface-selected text uses text or text-muted; avoid decorative gradients or ambient colors for meaningful text. Use underlined links in prose, not color alone.

## 4. Exact theme integration protocol

1. Find the real global token layer. Add the brand primitives and all semantic variables to the existing light root; dark overrides under existing selector. Preserve other variables and selectors. If there is already a semantic equivalent (e.g. --background), alias that name to the Queriport token so all existing consumers can migrate without duplicate authority. A library that expects HSL/OKLCH channels instead of complete color values must be adapted at the proper boundary; do not place hex in a variable consumed by hsl(var(--x)).
2. Set color-scheme: light/dark on the actual theme root. Use existing theme provider and stored preference. Preserve its storage keys, system preference resolution and public API unless the owner explicitly authorizes change. If no toggle exists, implement theme application only where this contract needs it: existing mode setting if any, default following prefers-color-scheme, with SSR-safe CSS fallback. Do not invent new settings UI. If an existing toggle supports system, light, dark, keep all three modes; system follows OS changes and explicit mode stays stable across reload.
3. Avoid first-paint theme flash using the installed provider's supported pre-hydration approach or existing server cookie resolution. Do not add unsafe inline scripts or weaken CSP. Verify SSR output/hydration and transitions without changing backend behavior.
4. For Tailwind v4 map semantic colors in existing @theme inline layer. Tailwind v3 use theme.extend.colors (compatible with the existing channel/alpha convention). Component styles consume role names e.g. bg-background, text-foreground, bg-primary, text-primary-foreground mapped to tokens. Preserve opacity utilities where supported; if not, replace the particular usage with an explicit semantic token. CSS modules/CSS-in-JS read the same variables.
5. Where component library uses shadcn-style names: background→canvas; foreground→text; card/popover→surface; card/popover-foreground→text; primary→primary; primary-foreground→on-primary; secondary→surface-subtle; secondary-foreground→text; muted→surface-subtle; muted-foreground→text-muted; accent→surface-selected; accent-foreground→text (library accent is interaction surface, not brand Mint); destructive→danger; destructive-foreground→on-danger; border→border; input→border-control; ring→focus. Map sidebar background to surface-subtle, active to surface-selected, content to text. Apply actual hover/active tokens instead of opacity guesses. Do not assume library exists.
6. Non-CSS consumers (canvas/chart libraries, exported assets, SVG, email) resolve actual active values from the existing theme context/token layer. Canvas/chart cannot always consume unresolved CSS vars; use computed resolved values and re-render on theme change. Preserve data series identity and labels. Use existing distinct series palette if accessibility-tested; otherwise treat data palette as an explicit exception requiring contrast tests, not all green.
7. Do not recolor source PDFs, source document images, user avatars, uploaded artwork, third-party/payment brand icons, syntax tokens or data visualizations indiscriminately. Existing code syntax highlighting must have a light/dark theme with measured contrast; use existing engine and adapt palette only as necessary.

Minimal illustrative CSS (not a complete token implementation; implement every table role):
```css
:root {
  --qp-brand-forest: #243E36;
  --qp-brand-mint: #B8F2C2;
  --qp-brand-midnight: #162921;
  --qp-brand-paper: #F4F3E8;
  --qp-canvas: var(--qp-brand-paper);
  --qp-text: var(--qp-brand-forest);
  --qp-primary: var(--qp-brand-forest);
  --qp-on-primary: #FFFFFF;
  color-scheme: light;
}
/* Use [data-theme="dark"] ONLY if it is the actual theme strategy. */
[data-theme="dark"] {
  --qp-canvas: var(--qp-brand-midnight);
  --qp-text: var(--qp-brand-paper);
  --qp-primary: var(--qp-brand-mint);
  --qp-on-primary: var(--qp-brand-midnight);
  color-scheme: dark;
}
```

An isolated app root can consume canvas/text. If using next-themes or another provider, keep existing class/attribute scheme and ensure root tokens are available to portals. If a root lacks a provider, a system media query should act only when no explicit theme is set; do not let it override chosen mode.

## 5. Interaction behavior

- Hover = corresponding hover token; pressed = active token. Neutral hover uses surface-hover, active/selected surface-selected. Keep text/icon colors readable. Do not rely on hover for touch navigation.
- Primary main CTA only where action hierarchy already identifies it; secondary action surface or transparent with text + border-control where boundary is required; tertiary text link; destructive uses danger roles. Mint accent fill must have on-accent foreground.
- Keyboard focus: at least 2px visible outline with 2px offset on surfaces, using focus; ensure contrast relative to both adjacent colors. If focus overlaps same-color primary/mint fill, provide contrasting separation (two-layer ring using surface or on-primary depending on adjacent fill) and test in both modes. Never remove outlines without equivalent focus indicator. Prevent clipping by container overflow and sticky overlays.
- Inputs: surface, text, placeholder text-muted, outline border-control; focus uses focus, invalid uses error-fg plus message/icon and existing aria-invalid. Native disabled/readonly distinct; no blanket opacity. Check autocomplete/autofill, browser selection, checkboxes, radio, selects, date pickers, scrollbars and OS forced-colors; do not suppress system high-contrast colors.
- Links: link color; underline in prose/Markdown and visible hover/focus. Icon-only control accessible names stay unchanged. Error/success/loading have label/icon and aria status where already supported; don't indicate only by color.
- Modal scrim overlay must not dim dialog content. Use existing shadows sparingly; meaningful boundaries use contrast-qualified outline, not shadow alone. Use skeleton for nonessential placeholder decoration only.
- Motion: retain approved timing, contour path, loop behavior and reduced-motion handling. Do not globally attach transition:all; if existing theme color transitions are used, target color/background/border only and honor reduced motion.

## 6. Exact component mapping

Apply to existing primitive definitions first, then each discovered consumer. Where a component doesn't exist, mark absent instead of building it.

| Existing surface | Background / foreground / state mapping |
|---|---|
| Main shell, marketing, auth, public page | canvas / text; cards surface / text |
| Top nav, sidebar, file tree | surface-subtle or existing surface / text; hover surface-hover; active surface-selected + link and non-color cue; separators border |
| Logo lockup and favicon | Forest Ink on light canvas; Mint on dark canvas; approved original vector path. Existing favicon/monochrome variants retain their structure |
| Buttons | primary/on-primary + hover/active; secondary surface/text/border-control; tertiary link; danger roles |
| Search, filters, selects, forms, composer | surface/text, placeholder muted, border-control; focus and validation semantic states |
| Dropdown, command menu, tooltip/popover | surface/text; subtle hover, selected, visible focus; text-muted metadata |
| Cards, workspace/document lists, dashboard tiles | surface/text; metadata muted; separators border; interactive outline control where required |
| Table/list rows, pagination, sorting | surface or canvas/text; subtle alternate rows; hover/selected; numeric text; sorting indicator link + existing semantics |
| Upload drop zone, progress and file status | surface/text, border-control; hover surface-selected; success/warning/error/info by real status (upload/indexing info; indexed success; failed error) |
| Chat canvas and user message | canvas/text; user bubble surface-selected/text |
| AI assistant response (streaming and complete) | canvas or existing surface/text, no text color pulsing; metadata secondary/muted; response actions secondary/link |
| Assistant loading / thinking / retrieval | approved Contour to Core; status label text-secondary; use visible static logo for reduced motion; no fake progress |
| Citation chip, source drawer, retrieved excerpts | surface-subtle/text; links link + underline in prose; selected surface-selected; source metadata muted |
| Markdown quote, code, table, math | blockquote surface-subtle/text with contrast control border; inline code surface-subtle/text; code block use compatible syntax theme; table borders and headings semantic |
| Copy/share/feedback/stop generation | existing neutral action hierarchy, hover/active/focus tokens; no functional changes |
| Widget builder preview and settings panels | same theme variables, preview shell surface, controls as above |
| Shipped embedded chat / launcher | same semantic defaults and accessible launcher pair; separate theme root; existing user customizations handled by section 7 |
| Dialog/drawer/alert/toast | overlay + surface/text; status bg/fg; destructive confirmation danger; portal inherits theme |
| Profile/settings/billing/API key | canvas, surface, controls as above; destructive and statuses; keep secret masks |
| Analytics cards/charts | background surface, label text-secondary, grid border, axis readable, categories differentiated by color and non-color cues |
| Empty/error/offline/404 | canvas or surface/text, muted details, real status group and action |
| Skeleton/loaders | skeleton and canvas/surface; static reduced-motion; labels text-secondary |
| Scrollbars/native controls | follow color-scheme; if customized, sufficient visibility |
| Emails/print/existing export chrome | light accessible roles if dark unsupported; source document content untouched |
| Unsupported external widget or brand mark | preserve original; document exception and test adjacent background |

## 7. Widget and logo safeguards

The preview and published widget are different runtime surfaces; migrating preview alone does not count. Discover actual embedding (iframe, shadow root, or existing isolated mount). Reuse same token artifact through the current build/asset architecture; ensure variables resolve at the widget root. Avoid global html/body/selector injection into host pages. Do not force parent theme by reaching into a cross-origin iframe or rewriting host styles. Use the existing configuration/message contract and origin checks if present.

Use widget owner-selected explicit mode when already supported; otherwise same widget's own system preference/default mode, not website's unknown palette. Preserve existing tenant settings and custom color values; apply branded defaults only to unset values. Verify contrast of custom foreground/background combinations. If incorrect, use an existing safe foreground derivation/validation mechanism; if none exists and changing stored/public config is required, report the risk and obtain owner approval rather than silently overwriting tenant settings. Test widget on host site with conflicting fonts, white and dark backgrounds, aggressive CSS resets, narrow widths, and portal boundaries.

For TURN: preserve approved path and Contour to Core motion. Light mode uses Forest Ink static mark, darker outline/trace (#2D6A52 where meaningful) or approved decorative Mint highlight with contrasting base; dark mode uses Signal Mint static mark and botanical trace gradient (#529780 → #B8F2C2 → #F4FFED), if that variant is present. The approved gradient colors are decorative; at tiny sizes the solid mark and adjacent status text must remain clear. Don't rely on faint contour as sole status indicator. Existing exported SVGs that use prefers-color-scheme alone may conflict with explicit app theme; select actual variant/currentColor through existing asset path where necessary, without changing TURN geometry or animation timing. Test both light/dark and explicit mode opposite OS preference.

## 8. Implementation sequence and stop rules

1. Inventory, baseline, resolve actual source files and provider.
2. Land semantic token layer and aliases. Validate CSS parses and both themes resolve before changing consumers.
3. Integrate root selection and storage system, portal inheritance and color-scheme; preserve existing behavior.
4. Migrate shared primitives and variants (buttons, forms, dialogs, cards, menus, table, status).
5. Migrate each existing route/feature row in section 6 and all pending/disabled/error states. Remove redundant hard-coded variants only after checking they aren't needed for data, image or brand exceptions.
6. Migrate document/chat/Markdown/streaming and verify dynamic descendants; verify original source previews not altered.
7. Migrate widget preview and shipped runtime; verify tenant defaults, legacy custom colors, CSS/iframe isolation, theme preference.
8. Audit logo assets, motion, contrast, chart/syntax colors and focus. Remove genuinely unused theme definitions after search, not merely because names look old.
9. Execute acceptance checks and provide exact changed paths and evidence. Keep unrelated functional code untouched. If a significant product/public API decision is required, stop affected portion; complete independent changes that do not require the decision.

## 9. Acceptance checklist (evidence required)

- [ ] Inspect computed colors/variables in actual app and embedded runtime for every role, light/dark, explicit theme opposite OS, system mode followed on change, reload, first paint, hydration and portals. Check no flash or mode drift where existing setup supports avoiding it.
- [ ] Check every existing surface in section 6: normal, hover, focus-visible, active, selected, disabled, invalid, loading, empty, error, success; include uploaded/indexed/failed documents, streaming, stopped response, citation expansion and long Markdown.
- [ ] Run automated WCAG contrast checks (axe or existing equivalent if available) plus manual computed color ratios for all foreground/background states, including actual opacity/composites, custom widget colors, chart/meaningful icons, syntax, focus and borders. 4.5 normal text, 3 large and meaningful non-text; correct failed active pairs. Do not claim accessibility solely because static sample pairs pass.
- [ ] Test standard keyboard navigation, visible focus after portal opens, disabled/ARIA states, links and non-color status indicators, OS high contrast and reduced motion. Preserve copy, send, stop, upload, citation, widget generation and existing actions.
- [ ] Desktop 1440, tablet 768, mobile 375/320 CSS px and narrow 320px embed; test light/dark and host page hostile CSS; inspect readable text and controls. Capture representative screenshots including chat response and published widget.
- [ ] Confirm original document previews, existing charts/data semantics, tenant saved config, approved TURN shape and animation untouched except necessary color binding. No unrelated backend or dependencies modified.
- [ ] Scan first-party UI for remaining old theme literals and classes. Every remaining active literal must be in canonical definitions, deliberately scoped asset/semantic data color, or documented path:line exception. Do not flag original user content or third-party code as migration work.
- [ ] Run repo-defined build, typecheck, lint and existing tests; add focused existing-framework tests for mode resolution/token mapping/widget isolation when practical. Record commands, concrete outputs and failures; if browser/test cannot run, mark NOT RUN, with reason.
- [ ] Return implementation report: before/after palette/token source, actual changed files, surface coverage matrix, contrast evidence, screenshot references, tests, known exceptions, and owner decisions still required.

Completion means every existing in-scope UI is verified or disclosed as individually blocked. Do not mark all done from search alone.

## 10. Evidence and source references

- W3C WCAG 2.2 minimum text contrast: https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html
- W3C non-text/control contrast: https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast
- W3C focus visible: https://www.w3.org/WAI/WCAG22/Understanding/focus-visible.html
- IBM Carbon typography and semantic role approach: https://www.carbondesignsystem.com/building-blocks/foundations/typography/overview

The selected contrast ratios were calculated from sRGB relative luminance; actual runtime combinations remain to be tested. EGM document-first critique considered ambiguous paths, duplicate token systems, color collision, accessibility, SSR theme flash, user overrides, the widget boundary and regression evidence. Same-context review, not independent.
