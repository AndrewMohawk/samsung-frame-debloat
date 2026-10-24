# Design System

## Overview

The Frame Home has one source-owned shell and two distinct themes. Gallery treats owner-selected art as the main surface and places apps plus Continue Watching in a quiet bottom dock. Cinema treats the selected native Continue Watching item as the main surface and keeps a compact app shelf fixed at the bottom.

Both themes preserve Samsung's 112 px stock navigation rail and provide a focusable theme control at the upper right. Art Mode and SmartThings remain reachable by returning to the stock rail.

## Canvas and Navigation

- Native output: 1920×1080.
- The stock Samsung rail occupies x=0 to 111. Source-owned painting begins at x=112.
- Primary labels and cards begin at x=168, leaving 56 px inside the rail boundary.
- The theme control occupies x=1608 to 1856 and y=58 to 110. It switches themes and persists the selection.
- Focus chrome is drawn in independent overlays and never reflows neighboring content.
- Directional navigation uses an explicit focus graph. Back always returns control to stock navigation. In Gallery, Left at the start of an owned row also returns to stock navigation; in Cinema, that Left exit is available from Live TV while the theme control and Continue Watching row retain focus at their left edges.

## Gallery

- Owner artwork fills the source-owned canvas from x=112.
- Static alpha bands form the bottom fade, with no glass or opaque hero card.
- Section headings begin at y=716; interactive cards begin at y=780.
- Six 112×112 app cards remain visible: Live TV plus five native app presentations. Persistent labels appear below them.
- Three 260×146 native Continue Watching cards remain fully visible. Each available card shows artwork, title, provider, and progress.
- Palette: background `#071318`, surface `#0C2229`, text `#EEF3F0`, focus `#5FDEE8`.
- Initial focus is Live TV.

## Cinema

- The selected native Continue Watching artwork fills the hero region from x=112 to 1920 and y=0 to 842. Gallery artwork remains underneath as a fallback.
- Static left and bottom scrims protect the hero text and filmstrip.
- The hero derives its eyebrow, title, subtitle, progress, and remaining time from the selected native presentation.
- Five 304×171 Continue Watching cards begin at y=590. Each available card shows artwork, title, provider, and progress.
- The fixed app shelf occupies y=842 to 1080 and contains ten 96×96 app cards: Live TV plus nine native app presentations.
- Palette: canvas `#080B0D`, shelf `#10171A`, text `#F6EADB`, secondary `#D8CFC3`, progress and selection `#C78B56`.
- Initial focus is the first available Continue Watching item. If none is available, focus falls back to Live TV.
- The hero updates when a Continue Watching card gains focus. It never rotates, advertises, or autoplays.

## Focus

- Gallery uses a 5 px sea-glass outer ring with a 2 px dark inner keyline.
- Cinema uses a 4 px ivory outer ring with a 2 px dark inner keyline. A separate bronze ring marks the card supplying the hero.
- The owned surface uses no custom scale, crossfade, or focus animation.
- Theme switching restores the same semantic focus target when it exists; otherwise the theme's initial focus rule applies.

## Assets and Native Data

- App artwork and labels come from ordered native app presentations. Missing or unbound presentations stay hidden.
- Continue Watching artwork, titles, providers, progress, and duration come from ordered native presentations. Gallery uses the first three slots and Cinema uses all five.
- Live TV uses the project-owned broadcast-ribbon artwork with a coral live indicator while retaining the native Live TV action when available.
- Gallery artwork uses the platform `Fill` fitting mode. Dynamic app, Continue Watching, and Cinema hero images use `ScaleToFill`; the Cinema fallback uses `ShrinkToFit`.
- Service artwork retains its native brand treatment. Cyan appears only in Gallery focus chrome, not as a permanent app border.

## Implementation Boundaries

`OwnedTabMediaView` derives directly from `PageViewBase`, attaches the source-owned `FrameRendererSurface` to the page layout, and drives the stock `MultiViewModel` lifecycle. If the owned surface cannot be created or shown, lifecycle and focus handling pass to a stock `TabMediaView` fallback.

Tizen NUI owns every visible card, label, scrim, border, focus overlay, and hero element. Fades use deterministic alpha plates rather than shaders. Native model traversal supplies presentation data, and renderer-free action bindings retain the stock app-launch and resume behavior. The direct surface makes bounded focus-acquisition attempts; failure returns focus to the stock sidebar.

The implemented bridge supports six Gallery app cards and ten Cinema app cards, including Live TV in each total, plus three Gallery Continue Watching cards and five Cinema Continue Watching cards. A missing native presentation hides its card. The selected Cinema presentation drives the hero without a separate promotional asset or renderer.

Live proof is limited to the owned reference TV on its recorded firmware. The repository installer migrated that TV from the legacy Home overlay to the packaged plugin with SHA-256 `644231addf148e6a7bf503dcfbe59695dcaa598aedb1c89a21c09b2c046be6fe`, verified the resulting managed state, and completed a real Gallery-to-Cinema switch. Those checks occurred in one boot session; this exact plugin has no reboot or physical power-cycle proof, clean second-device proof, or proof on another firmware.
