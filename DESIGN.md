# Design System

## Overview

The Frame Home has one source-owned shell and three distinct themes:

- **Gallery** is the default. Owner-selected art remains the main surface while apps and Continue Watching share a quiet bottom lane.
- **Cinema** is resume-first. The selected native Continue Watching item supplies a bounded hero and five-card filmstrip, with apps in a fixed bottom shelf.
- **Launcher** is app-first. It removes the hero, keeps ten app positions across the top, and presents Continue Watching as five full-width metadata rows.

All three retain Samsung's 112 px stock navigation rail. Art Mode, SmartThings, and the rest of the stock shell remain reachable by returning focus to that rail.

## Canvas and Theme Selector

- Native output is 1920×1080. The stock Samsung rail occupies x=0 to 111; source-owned painting begins at x=112.
- Primary labels and cards begin at x=168, leaving 56 px inside the rail boundary.
- A compact selector stays centered in the source-owned canvas. Its three 108×42 targets begin at x=850, y=36 with 3 px gaps and are ordered **Gallery, Cinema, Launcher**. Each choice is an independent focus target; Select applies that theme directly.
- A fresh install defaults to Gallery. The selected `gallery`, `cinema`, or `launcher` value is written through the existing metadata-preserving theme setting and restored on the next load.
- Switching themes refreshes the destination from the current native view model. It restores the same semantic app or Continue Watching slot when that target exists. Otherwise, the destination's initial-focus rule applies.
- Focus chrome is drawn in independent root overlays and never reflows neighboring content.

## Capacity and Initial Focus

| Theme | App capacity | Continue Watching capacity | Initial focus |
| --- | ---: | ---: | --- |
| Gallery · default | 6 total: Live TV + 5 native apps | 3 | Live TV |
| Cinema | 10 total: Live TV + 9 native apps | 5 | First available Continue Watching item; Live TV if none is available |
| Launcher | 10 total: Live TV + 9 native apps | 5 | Live TV |

These are fixed on-screen capacities, not a promise to show every installed app. There is no scrolling, pagination, wrapping, or virtualization. Native traversal keeps source order and truncates to the active theme's capacity. A missing presentation or failed action binding hides that card and removes it from the focus graph.

## Gallery

- Owner artwork fills the source-owned canvas from x=112.
- Static alpha bands form the bottom fade, with no glass or opaque hero card.
- Section headings begin at y=716; interactive cards begin at y=780.
- Six 112×112 app positions appear first. Persistent labels sit below them.
- Three 260×146 Continue Watching positions follow in the same horizontal lane. Each available card shows artwork, title, provider, and progress.
- Palette: background `#071318`, surface `#0C2229`, text `#EEF3F0`, focus `#5FDEE8`.

## Cinema

- The selected native Continue Watching artwork supplies a 1160×653 hero stage at x=760, y=0. `ShrinkToFit` preserves its aspect ratio instead of stretching or cropping it. Gallery artwork remains the fallback when no usable programme artwork exists.
- One even static wash protects the filmstrip without visible stepped bands.
- The hero derives its eyebrow, title, subtitle, progress, and remaining time from the selected native presentation. It never rotates, advertises, or autoplays.
- Five 304×171 Continue Watching positions begin at y=590. Focusing an available card updates the hero and selection marker.
- The fixed app shelf occupies y=842 to 1080 and contains ten 96×96 app positions.
- Palette: canvas `#080B0D`, shelf `#10171A`, text `#F6EADB`, secondary `#D8CFC3`, progress and selection `#C78B56`.

## Launcher

- A light paper and teal canvas fills x=112 to 1919. There is no hero, promotional region, or autoplay surface.
- The header begins at x=168, y=42. Ten 151×166 app cards start at x=168, y=176 and advance in 168 px steps; their labels sit at y=296.
- Continue Watching is labelled at y=382. Five 1680×104 rows start at x=168, y=430 and advance in 113 px steps. Each row shows a 158×88 thumbnail, title and context, progress, provider, and remaining time.
- The full row is the focus target, so metadata remains readable without moving focus into subcontrols.
- Palette: paper `#E9EDE8`, deep teal `#12323B`, progress `#168879`, text `#12262D`, focus `#167FDA`.

## Remote Focus Graph

- The selector moves horizontally in the fixed Gallery → Cinema → Launcher order. Down enters the active theme's content; Up from a top content lane returns to the nearest selector choice.
- Gallery is one horizontal content path: six app positions followed by three Continue Watching positions.
- Cinema has a horizontal Continue Watching row and a horizontal app row. Up and Down map between them by nearest horizontal center.
- Launcher has one horizontal app row and one vertical Continue Watching list. Down from any app enters the first available Continue Watching row; Up from that first row returns deterministically to Live TV; Up and Down then traverse the list.
- Horizontal rows do not wrap. An unhandled Left at the start of a row returns focus to the stock sidebar. Back always requests stock navigation.
- Theme switching restores a matching semantic target when possible. Hidden or unavailable cards are never focusable; if restoration fails, the initial-focus rule in the capacity table applies.
- The owned surface uses no custom scale, crossfade, or focus animation. A light outer ring, dark inner keyline, and luminance change communicate focus without moving layout.

## Assets and Native Data

- App artwork and labels come from ordered native app presentations.
- Continue Watching artwork, titles, providers, progress, duration, and remaining time come from ordered native presentations.
- Live TV uses the project-owned broadcast-ribbon artwork while retaining the native Live TV action when it is available.
- Gallery artwork uses the platform `Fill` fitting mode. Dynamic card images retain their 16:9 presentation. Cinema uses the selected native image only in its bounded hero treatment.
- Service artwork retains its native brand treatment. Focus colors are theme chrome, not permanent app borders.

## Implementation Boundary

`OwnedTabMediaView` derives directly from `PageViewBase`, attaches the source-owned `FrameRendererSurface` to the page layout, and drives the stock `MultiViewModel` lifecycle. If the owned surface cannot be created, shown, or given the required remote input grab, lifecycle and focus handling pass to a stock `TabMediaView` fallback.

Tizen NUI owns every visible card, label, scrim, border, selector, focus overlay, and hero element. Native model traversal supplies presentation data in Samsung order. `NativeActionBinding` validates and forwards the original entity identifiers for app launch, Live TV, and Continue Watching resume. The direct surface makes bounded focus-acquisition attempts; failure releases its input grab and returns focus to the stock sidebar.

The current bundle accepts and preserves all three theme values. The exact 0.5.0 predecessor remains a two-theme compatibility case: migration validates that predecessor byte for byte, preserves its Gallery or Cinema selection, and only then installs the current three-theme bundle. Unknown or drifted predecessors remain rejected.

## Proof Boundary

The current three-theme DLL has SHA-256 `e1febec073c31faa71626ac75b2875a9ce83aea7edef337ebd9e274af422cbc2`. It was installed and attested with Cinema selected on the owned `QN55LS03FAFXZA`, firmware `T-PTMFAKUC-0090-1301.0`, during boot `034479c3-225b-4fa9-a8ce-e1ef4b8e6ad9`. Cold renderer restarts exercised that exact DLL, the benchmark finalizer verified restoration of managed Home and the starting Cinema theme, and a private full-screen capture records the live Cinema composition. Separate one-pair regression canaries began from Gallery and Launcher, restored stock Home, resumed the same exact managed DLL, and verified return to the respective starting theme with zero errors.

That evidence establishes live loading and full-screen Cinema rendering for the exact current binary, plus automated same-boot loading and stock-cycle restoration of Gallery and Launcher. It does not establish that a physical remote can navigate or apply the three-choice selector, invoke current native actions, preserve state across reboot, or support a clean second-device install.

Earlier same-boot TV checks belong to the prior two-theme plugin with SHA-256 `644231addf148e6a7bf503dcfbe59695dcaa598aedb1c89a21c09b2c046be6fe`. They established that exact earlier binary's managed state, Gallery-to-Cinema switch, and selected native actions on the same recorded TV and firmware. They do not validate current selector or action behavior.

## Full-Size Concepts

The source page is [`design/home-concepts/index.html`](design/home-concepts/index.html). It now holds the proposed v3 visual redesign. These compositions are review artifacts and have not been deployed to the TV or folded into the current DLL described above.

The proposal gives each theme a different information architecture:

- **Gallery** keeps the owner artwork dominant and places six apps plus three Continue Watching items in one quiet command deck.
- **Cinema** uses a vertical five-item resume queue to control a bounded hero stage while ten apps stay visible in a bottom utility shelf.
- **Launcher** uses a two-by-five app command grid beside five aligned Continue Watching rows, with larger labels and no promotional hero.

All inactive app artwork is shown without focus chrome. One temporary focus treatment belongs to the active remote target. The proposal also replaces the clip-art Live TV treatment with an original, full-tile image generated for this project. Production should prefer Samsung's unfocused native artwork and fall back to focused artwork only when an unfocused resource is unavailable.

The `?theme=gallery`, `?theme=cinema`, and `?theme=launcher` routes produce these complete 1920×1080 references:

- [`gallery-concept-v3.png`](design/home-concepts/gallery-concept-v3.png)
- [`cinema-concept-v3.png`](design/home-concepts/cinema-concept-v3.png)
- [`launcher-concept-v3.png`](design/home-concepts/launcher-concept-v3.png)
