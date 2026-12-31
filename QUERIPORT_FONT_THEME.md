# Queriport — Application-wide font implementation contract

**Version:** 1.0 | **Date:** 2026-12-30 | **Audience:** AI coding agent with access to the Queriport repository
**Companion:** [QUERIPORT_COLOR_THEME.md](./QUERIPORT_COLOR_THEME.md)

## 1. Mission and authority

Implement Space Grotesk as the single primary typeface across the existing Queriport application: RAG document upload, document chat, retrieval/source panels, dashboard, widget builder, embedded chat widget, public pages and all other existing frontend surfaces.

This is a migration contract, not permission to redesign screens, add product features or change server-side RAG behavior. Preserve the approved TURN logo geometry, existing copy, route structure, functional behavior, tenant boundaries, and Contour to Core animation. Typography changes must not change API payloads, stored documents or the appearance of the original document inside a source preview.

**Approved by the owner:** Space Grotesk (Google Fonts download), Queriport, TURN. The type scale below is the previously recommended scale, with additional responsive and component-level specifications to make it executable. Colors are defined exclusively by the companion document.

**Unverified boundary:** The application repository and downloaded font binaries were not accessible when this document was written. Paths below describe exact discovery rules and conditional examples, not claims about files that already exist. Never create a parallel styling architecture blindly. The agent operating in the repository must resolve actual paths before edits.

## 2. Before touching code: inventory and file map

- [ ] Read both contracts completely, applicable AGENTS.md, README, package manifests, lockfiles and project conventions. If a Git repository, record HEAD and working-tree status; preserve unrelated changes.
- [ ] Locate all frontend packages/entry points, not just the first Next.js app. Identify actual router/framework, CSS engine, Tailwind version (if any), component library, theme provider, Markdown renderer, widgets, iframe or shadow DOM boundaries, portals, admin/public layouts and build/test commands.
- [ ] Locate the user's extracted Google Fonts files (search workspace and approved asset folders for SpaceGrotesk, Space-Grotesk, .ttf, .woff2, .otf and OFL.txt). Do not assume the ZIP exists in the repo. Inspect filename plus font metadata or existing package tooling to confirm family, weight axis and license. If absent, tell the user exactly which asset must be supplied and pause the font-loading part; do not silently download a substitute.
- [ ] Search first-party source/styles for font-family, font-weight, font-size, line-height, letter-spacing, @font-face, next/font, font-sans, font-mono, font-serif, typography/prose CSS, text-xs through text-9xl, arbitrary font/size/leading/tracking declarations, inline styles, charts and email templates. Exclude dependencies, generated build outputs, vendor files and uploaded documents. Inspect conditional classes, CSS modules, CSS-in-JS, portal styles and exported widget bundles.
- [ ] Create a before/after file map in the implementation report: actual repo-relative path, component/symbol, current rule, intended token/class, reason, and validation test. Mark every discovered root and named feature surface as present, absent or blocked. Do not report a fictional file as migrated.
- [ ] Capture baseline screenshots and run available build/typecheck/lint/tests before changes. Record existing failures separately.

Example search (adapt to repository layout and installed tooling):
```sh
git status --short
rg --files -g '!node_modules' -g '!.next' -g '!dist' -g '!build' -g '!vendor'
rg -n 'next/font|@font-face|font-family|font-weight|font-size|line-height|letter-spacing|font-(sans|mono|serif)|text-(xs|sm|base|lg|xl|[2-9]xl)|leading-|tracking-' --glob '!**/node_modules/**' --glob '!**/.next/**' --glob '!**/dist/**'
```
Use equivalent commands if Git/rg are unavailable. Check ignored local fonts explicitly; never add unrelated ignored files.

## 3. Local font installation (one source, multiple roots as needed)

1. Prefer the verified original variable font, 300–700 normal, from the user's download. WOFF2 is preferred for the web; if the download only contains a variable TTF, use it directly rather than blocking work. Convert to WOFF2 only if a verified existing toolchain can preserve glyphs, variation axes and license; record the conversion. Do not rename a TTF to WOFF2. If only static files exist, register 300, 400, 500, 600 and 700 independently, using actual verified files; never mark a static face as variable.
2. Keep the supplied OFL text and attribution adjacent to distributed font assets or existing third-party notices. Do not commit the entire ZIP, duplicate static/variable variants or unused fonts. No Google Fonts CDN calls at runtime, no remote font dependency during build.
3. Locate the actual existing font registration. Replace that registration in place, rather than adding a second competing font provider. For a Next.js App Router project, resolve the outermost layout (app/layout.tsx or src/app/layout.tsx, only if found). Co-locate or reuse its existing local assets directory and import next/font/local. Load once per independently built document root. If Next Pages Router is actually used, set the variable on the _app root (and ensure portal/document inheritance), not a nonexistent app layout. If another framework is present, use its existing static asset pipeline and a local @font-face.
4. Define loader variable --qp-font-loaded; semantic token --qp-font-sans references it with fallbacks. Apply the loader variable class to html or the document's highest appropriate app root. Merge existing classes and hydration/theme attributes; do not overwrite them. The root body plus form controls inherit the semantic sans stack. A widget delivered separately must have access to its own local font URL and tokens; audit built iframe document / shadow root separately.
5. Choose one loading path for any one document. Do not also declare @font-face for the same face when next/font/local already generates it. Serve immutable content-hashed assets through the existing pipeline. For a widget cross-origin font, allow only the required delivery origin(s), and confirm CORS/CSP and anonymous fetch behavior; do not loosen unrelated security settings.
6. Font fallback: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif. For Hindi/Gujarati and any unsupported script/symbol, allow OS-appropriate glyph fallback; do not claim Space Grotesk includes those scripts. Keep text language tags and bidi behavior. Check Indian rupee symbol, accents, emoji and multilingual responses. No additional branded body typeface.
7. Preserve inline semantic emphasis. Use actual italic if the verified package provides it; otherwise permit browser-synthesized italic for emphasis (do not globally disable it). Do not invent a nonexistent italic font file.

### Next.js example — adapt file path, do not copy blindly

Example assumes one verified variable TTF at ./fonts/SpaceGrotesk-VariableFont_wght.ttf relative to the actual file that calls localFont. Substitute the real discovered relative path and extension.

```tsx
import localFont from "next/font/local";

const spaceGrotesk = localFont({
  src: "./fonts/SpaceGrotesk-VariableFont_wght.ttf",
  weight: "300 700",
  style: "normal",
  display: "swap",
  variable: "--qp-font-loaded",
  fallback: ["system-ui", "Arial"],
});

// Merge `spaceGrotesk.variable` into the existing root element className.
// Retain its existing theme provider, language, hydration settings and classes.
```

Plain CSS alternative, ONLY for a root without a framework font loader (replace URL with a real bundled URL; use appropriate format for the verified file):
```css
@font-face {
  font-family: "Space Grotesk";
  src: url("./SpaceGrotesk-VariableFont_wght.ttf") format("truetype");
  font-weight: 300 700;
  font-style: normal;
  font-display: swap;
}
:root { --qp-font-loaded: "Space Grotesk"; }
```

For both implementations:
```css
:root {
  --qp-font-sans: var(--qp-font-loaded, "Space Grotesk"),
    system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif;
  --qp-font-mono: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace;
  --qp-weight-regular: 400;
  --qp-weight-medium: 500;
  --qp-weight-semibold: 600;
  --qp-weight-bold: 700;
}
body { font-family: var(--qp-font-sans); }
button, input, select, textarea { font-family: inherit; }
```
Scope the body/controls selectors to the actual standalone app or widget root. Never inject host-page global CSS through an embed. Ensure each independently mounted root resolves the token rather than inheriting an unrelated host font.

## 4. Authoritative type scale

Implement in one existing token layer. Use rem values relative to normal 16px browser base (do not force html font-size to 16px; respect user settings). Line-height is unitless. Tracking is in em. Define each role as a tuple, and use that same tuple everywhere. Weights 300/700 are for intentional display or existing bold emphasis; avoid 300 for ordinary text.

| Role token suffix | Desktop px/rem | Weight | Line-height | Tracking |
|---|---:|---:|---:|---:|
| wordmark | 32 / 2rem | 600 | 1.10 | -0.045em |
| hero | 64 / 4rem | 700 | 1.10 | -0.045em |
| h1 | 40 / 2.5rem | 600 | 1.20 | -0.035em |
| h2 | 32 / 2rem | 600 | 1.25 | -0.025em |
| h3 | 24 / 1.5rem | 600 | 1.30 | -0.020em |
| h4 | 20 / 1.25rem | 600 | 1.40 | -0.015em |
| body | 16 / 1rem | 400 | 1.65 | 0 |
| chat | 16 / 1rem | 400 | 1.75 | 0 |
| body-sm | 14 / 0.875rem | 400 | 1.60 | 0 |
| button | 14 / 0.875rem | 600 | 1.40 | 0 |
| nav | 14 / 0.875rem | 500 | 1.50 | 0 |
| input | 16 / 1rem | 400 | 1.50 | 0 |
| widget | 14 / 0.875rem | 400 | 1.60 | 0 |
| label | 12 / 0.75rem | 500 | 1.50 | 0.01em |
| caption | 12 / 0.75rem | 400 | 1.50 | 0 |
| metric | 32 / 2rem | 600 | 1.20 | -0.025em |
| code | 14 / 0.875rem | 400 | 1.60 | 0 |

Naming: --qp-type-{role}-size, --qp-type-{role}-weight, --qp-type-{role}-leading, --qp-type-{role}-tracking. Example role body = 1rem, 400, 1.65, 0. Provide a class / existing typography primitive for each role (e.g. qp-type-chat), consuming all four variables and sans family, except code uses mono. This naming is the cross-file interface; existing equivalent component API may wrap tokens rather than duplicate classes. Do not rely on heading markup to select visual size: semantic HTML hierarchy stays correct.

**Responsive overrides:** At width below 768 CSS px, set hero 40px/2.5rem, h1 32px/2rem, h2 24px/1.5rem; keep other type tuples unchanged. In widget/narrow panels, h1 is 24px, h2 20px, h3/h4 16px with weight 600, line-height 1.4 and tracking 0. Use container queries if supported by existing target/browser pipeline, or the widget's scoped root. A narrow widget input remains 16px. Compact wordmark may use 24px/1.5rem or 20px/1.25rem inside the widget, maintaining weight/spacing. The approved vector logo itself is not typeset again.

**Numeric content:** Metric, count, file size, timestamps, pagination, tokens and numeric table columns use Space Grotesk with font-variant-numeric: tabular-nums where supported. Code/identifier strings that depend on aligned columns use system mono; this is a functional exception, not an additional brand font.

## 5. Exact surface-to-role mapping

Apply the following to actual component definitions, not one-off instance CSS. When component library variants exist, update shared variants first, then review outliers. Add no missing features.

| Existing surface/component | Mandatory roles |
|---|---|
| Landing hero, marketing section titles | hero; h2; body; button; wordmark |
| Login/signup/reset/verification/onboarding | h1 or h2; body; label; input; button; caption |
| App shell, top bar, logo lockup | wordmark; nav; button; caption |
| Main sidebar, chat history, document navigation | nav; section label; chat/document item body-sm; timestamp caption |
| Workspace/project/knowledge-base list | h1; card title h4; body-sm; metadata caption; buttons |
| Dashboard, analytics, summary cards | h1; section h2/h3; metric; label; body-sm |
| Data tables, sorting, pagination, filters | header label; cell body-sm; numeric tabular; nav/button; input |
| Document uploads, file picker, drag/drop | h3; body; button; caption; progress label |
| Document list, processing stage, retry/delete | filename body-sm (500); status label; metadata caption; button |
| Document preview chrome / citation drawer | h3/h4; body-sm; caption; original document content untouched |
| Chat empty state / welcome / suggestions | h2; body; suggestion body-sm (500); button |
| User prompt bubbles | chat; metadata caption |
| AI answer text and streaming output | chat; semantic bold 700; inline code code; links inherit |
| AI response headings | h2/h3/h4; H1 in generated answer uses h2 visually; preserve semantic hierarchy |
| AI lists, block quotes, table body | chat; tables body-sm; citations label and caption; meaningful emphasis |
| AI fenced code, inline code, JSON/API samples | code; scroll code horizontally within panel; no forced wrapping of preformatted data |
| Chat composer, attach/upload, submit/stop | input; button; hint caption; keyboard shortcut caption or mono |
| Retrieval, thinking, generation status | caption (12/400) or label (12/500) for active step; never resize TURN |
| Citation chips, page numbers, confidence/labels | label or caption; accessible title/expanded text for truncated sources |
| Widget builder, appearance settings, installation | h1/h3; body-sm; label; input; button; code for snippet |
| Embedded widget launcher + actual chat | compact wordmark; widget heading h2 override; widget text; input; button; caption |
| Settings, profile, billing, API keys | h1; h2/h3; body-sm; label; input; button; secret/API key code |
| Dialog, popover, drawer, command palette | h3; body-sm; nav; input; button; caption |
| Tooltip, toast, alert, banners | label title; body-sm for message; button link |
| Loading, empty, error, offline, not found | h3/h2; body-sm/body; button; caption |
| Docs/help/privacy/public footer | h1–h4; body; body-sm nav; code; caption |
| Existing branded emails or rendered reports | use Space Grotesk only when self-contained supported; fallback system sans for email; preserve document originals |

### Chat-specific spacing rules
- Response paragraphs: 1.75 line-height; max readable measure around 66ch inside flexible available width (do not impose a minimum width); paragraph/list vertical rhythm 0.75em, heading margin-top 1.25em and bottom 0.5em, suppress top margin for first item. Keep existing bubble/panel layout unless fixing overflow.
- Preserve Markdown lists, ordered counters, tables, math rendering, blockquotes and source links. Use scoped Markdown overrides rather than globally styling all h1/p elements; keep sanitizer, streaming and citation handlers unchanged.
- Long filenames/URLs: wrap with overflow-wrap:anywhere when appropriate; existing single-line truncation may remain only with access to full text. Use horizontal table/code scrolling when intrinsic width is essential. Do not truncate normal AI responses.
- Never force document content, user-uploaded PDFs, OCR images, existing code editor fonts, mathematical glyphs, icon fonts or third-party brand artwork to Space Grotesk. Existing code editor may preserve a preferred monospace font.
- SVG icons should not inherit typographic styles intended for text. In charts, axis text/body-sm or caption only where chart library allows; preserve chart semantics.

## 6. Integration order and regression protection

1. Install assets and root token layer; confirm actual computed font before migrating component sizes.
2. Integrate existing utility system: if Tailwind v4, connect font-sans and role utilities via its existing @theme inline/token pattern; if v3, extend existing theme.fontFamily and role fontSize tuple config. For CSS modules/CSS-in-JS, reference variables through existing conventions. Do not simultaneously create competing versions of the framework.
3. Migrate shell, shared buttons/inputs/forms/menus/card/table/dialog primitives; replace literal family/weights where necessary. Ensure portals inherit font.
4. Migrate each existing feature in the surface table, including rendered Markdown and every chat state. Check responsive wraps after each batch.
5. Migrate widget preview *and shipped embed*, treating them as separate verification targets. Test on a host webpage with visibly different fonts and CSS reset. No style leakage in either direction.
6. Remove dead legacy font imports/assets only after reference scan confirms they are unused; keep code/icon/math exceptions. Do not change global text color here; companion contract owns all color tokens.
7. If implementation fails, fix within scope; no unrelated refactor. If an existing significant UI requirement conflicts with the contract (e.g. third-party widget cannot load local font), record the precise conflict and ask before altering public APIs.

## 7. Acceptance and proof (must execute, not merely describe)

- [ ] Verify font file exists, correct family, weights and license. No local 404, external font fetch or failed font decode. In browser, await document.fonts.ready and inspect actual rendered-font information plus computed family, weight, line-height and tracking. Computed family alone does not prove loading. Verify supported glyphs in actual render; test blocked-font fallback.
- [ ] Desktop 1440px, tablet 768px, mobile 375px and 320px, embedded width 320px, plus 200% zoom and narrow sidebar. Check no clipped words/buttons, composer or dialogs; full text remains accessible; horizontal scroll only within intended table/code/preview regions.
- [ ] Verify all surface rows and both modes of the color spec, including loading, empty, error, hover/focus, disabled, streaming and completed response, sources, document preview and widget. Test long responses, lists, nested headings, citations, inline/fenced code, long URL, multilingual text and rupee.
- [ ] Verify text-spacing overrides supported without loss of content/function: line-height 1.5×, paragraph spacing 2× font size, letter spacing .12em, word spacing .16em, when applied together. Preserve browser zoom and native semantics. These are user override tests, not required application defaults.
- [ ] Run exact repo build/typecheck/lint/test commands discovered earlier. Add or update focused existing tests for theme inheritance, token styles and widget isolation where test infrastructure exists; do not invent a framework. If unable to run a browser or test, mark NOT RUN and why.
- [ ] Scan first-party UI for obsolete active font declarations and unapproved literal type overrides. Keep an explicit exceptions list with file:line and rationale. Capture before/after screenshots of representative app and widget screens.
- [ ] Report actual changed/created/deleted paths, role mapping, assets, tests/commands/results, remaining exceptions/blockers and screenshot evidence. Do not claim complete coverage if any root or feature is unverified.

Stop condition: every existing scoped surface is mapped and verified, or exceptions individually disclosed to owner. No runtime RAG changes.

## 8. Evidence and source references

- Official Space Grotesk project and license: https://github.com/floriankarsten/space-grotesk
- Google Fonts download and specimen: https://fonts.google.com/specimen/Space+Grotesk
- Next local font setup (relative to calling file): https://nextjs.org/docs/app/getting-started/fonts
- Next font configuration: https://nextjs.org/docs/app/api-reference/components/font
- IBM Carbon distinction between functional and expressive type: https://www.carbondesignsystem.com/building-blocks/foundations/typography/overview
- USWDS readable line lengths: https://designsystem.digital.gov/components/typography/
- WCAG text-spacing override: https://www.w3.org/WAI/WCAG22/Understanding/text-spacing

The contract's specific type scale is a Queriport design decision, not a universal standard or a verified implementation. EGM document-first critique considered ambiguous paths, widget isolation, unsupported glyphs, file licensing, Markdown, rollback and verification. Same-context review, not independent.
