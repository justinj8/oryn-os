# Scenery, glass and a fuller dashboard

**Date:** 2026-12-21
**Asked for:** "a significant upgrade to the dashboard and front end of the site. I want a scenic
background and glass like feel to everything".

## The scene

**What.**
- An illustrated landscape sits behind every page: the app, the website and sign-in.
- There are four scenes:
  - **Ridgeline** (default): mountains over a still lake with its reflection.
  - **Dunes.**
  - **Coast**: an island, headlands and a lighthouse.
  - **Glow**: the soft gradient the app had before.
- In light mode the light follows the clock:
  - dawn from 5 to 10
  - day from 10 to 17
  - dusk otherwise
- Dark mode is always the same scene at night, with stars and the moon. The lighthouse lamp comes on
  at dusk and at night.
- Settings has an Appearance section for picking the scene, pinning the light to dawn, day or dusk,
  and choosing the theme. The command menu can change the scene too.

**Calls made.**
- **Drawn, not downloaded.**
  - Every landform is SVG built from seeded noise (`src/scenery/shapes.ts`), so the scenes cost no
    image bytes.
  - They look the same on every load and stay sharp at any size.
  - Shapes are computed once per page load and shared by the backdrop and the Settings thumbnails.
- **Light palettes are high-key** so dark text on glass stays readable. Each time of day is one
  `Palette` in `src/scenery/palettes.ts`.
- **Preferences stay in the browser** (`oryn.scene`, `oryn.sky`, `oryn.glass` in localStorage).
  They're cosmetic, so they don't go to the server. Other open tabs follow along through the
  storage event.
- **Changing scenes crossfades.** The scene and its time of day are fixed at `z-index: -1`, under
  everything.

## Glass

**What.** The sidebar, toolbars, cards, list panes, inspectors, drawers, menus and dialogs are frosted
panes floating over the scene.
- Pane strengths are tokens: `--pane`, `--group`, `--sidebar` and `--material`, each with its blur.
- Text set directly on the scene (greetings, page descriptions, the website hero) gets a soft halo
  (`on-scene`).

**Calls made.**
- **Solid panes** (Settings) swaps glass for opaque surfaces. The same happens automatically when
  the system asks for reduced transparency, or when the browser has no `backdrop-filter`.
- **Page transitions animate transform only.**
  - Opacity animations, masks and `backdrop-filter` on an ancestor start a new backdrop root, and
    glass inside it stops blurring the scene.
  - So page entry uses `settle` (transform only), and overlays dim with `dim` (background color).
- **Fixed overlays are portaled to `<body>`.**
  - An element with `backdrop-filter` becomes the containing block for `position: fixed`
    descendants. A drawer inside a glass pane would size to the pane, not the window.
  - The drawer, context menu and calendar popover render through `createPortal`.
- **The global focus outline lives in the base layer.** Controls that draw their own focus ring
  (`outline-none` plus a ring) now win over it. Before, the unlayered rule doubled their ring.

## Dashboard

- Each metric tab draws a trend line of its series, folded to about 24 points for long ranges.
  - The selected tab's line is in the accent color; the rest are muted.
  - The lines are hidden on phones, where the tabs are too narrow.
- **Up next**: the next two days of the calendar.
  - It shows scheduled tasks, bookings, timers and deadlines, soonest first ("in 12 min", "Tomorrow
    8:30 AM").
  - It leaves out past runs and skipped times.
- The panels are a 2×2 grid: Needs you, Running now, Up next, Activity.
