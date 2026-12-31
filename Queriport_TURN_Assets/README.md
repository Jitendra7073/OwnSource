# Queriport — TURN application assets

## Source and scope
The selected TURN path is preserved exactly from the previously saved Queriport vector review kit. Only layout, colors, export sizes, and presentation have changed. User-selected design; not a legal trademark clearance or independent professional certification.

## File guide
- svg/: editable transparent SVG mark, horizontal lockup, wordmark-only and stacked lockup in light/dark/black/white. Widget tile assets for both themes.
- png/: high-resolution transparent PNG equivalents of the SVG logos and widget launchers.
- favicon/: adaptive SVG favicon, 16/32/48px PNGs, multi-size ICO.
- app-icons/: Apple touch icon (180px), PWA icons (192/512px), maskable 512px icon, PNG plus SVG masters, and manifest icon fragment.
- social/: 512px avatar, SVG and PNG.
- motion/: standalone HTML/CSS motion comparison (not a production-ready loading component).
- Asset Preview: raster proof and editable vector board.

## Design system
Forest ink #243E36, signal mint #B8F2C2, midnight forest #162921, warm paper #F4F3E8, dark wordmark #F1F6ED. Space Grotesk Bold wordmark is converted to vector outlines, retaining the earlier wordmark font and spacing. UI font: Manrope. Developer text: Geist Mono. All SVG files are self-contained; no font downloads are needed for the logo artwork itself (the preview board labels use locally installed fonts).

## Motion inspiration
The Knowledge Current (1.8s), Intelligent Pulse (2.4s), Passing Signal (1.6s) are original suggested starting points, not Claude's implementation or a measured percentage of progress. For repeated AI response states prefer restrained motion without rotations, flashes or extreme scaling. Keep a single animated logo per active response, at 24–32 CSS px. Acknowledge the submit immediately; optionally delay repetitive motion ~200ms to avoid flicker. Stop the loop when the request changes state; use a static mark with streaming text, error feedback, or cancellation. Provide text status from actual backend events, not a simulated progress sequence. If no event metadata exists, use generic processing text. Long waits should offer a cancel action. Respect prefers-reduced-motion, use a static symbol plus text status, and never rely on animation alone.
Suggested markup: an accessible role=status with aria-live=polite for meaningful event changes; mark decorative SVG aria-hidden=true; avoid announcing each animation loop or token.

## Reference research
- Google Material Design motion: https://m3.material.io/styles/motion/easing-and-duration
- Material Design progress indicators: https://m3.material.io/components/progress-indicators/overview
- Apple HIG progress indicators: https://developer.apple.com/design/human-interface-guidelines/progress-indicators
- NN/g functional animation: https://www.nngroup.com/articles/animation-purpose-ux/
- NN/g waiting: https://www.nngroup.com/articles/progress-indicators/
- IBM Carbon loading: https://www.carbondesignsystem.com/building-blocks/core/patterns/loading
- W3C reduced motion: https://www.w3.org/WAI/WCAG22/Techniques/css/C39

## Verification
SVG XML parses, PNGs verified and app icon dimensions checked. Favicon ICO contains 16/32/48px sizes. Selected symbol matched the source ZIP's path exactly. The asset board was rendered and inspected. Motion prototype includes theme, size, pause and reduced-motion controls; browser test could not run because the local browser executable was unavailable. Test the prototype in your target browsers and integrate state events before shipping. No physical print, trademark similarity search or actual accessibility audit has been performed.
