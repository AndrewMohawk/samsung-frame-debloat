# Product

## Register

product

## Users

Owners of supported Samsung Frame televisions who want a calm, fast Home screen without advertising, tracking surfaces, or unwanted services. The primary interaction is a remote control from roughly 8 to 12 feet away, often in mixed or dim living-room light.

## Product Purpose

Turn Home into a direct launcher for the owner's apps, in-progress content, and Live TV while keeping Art Mode and SmartThings reachable through Samsung's stock navigation rail. Success means the owner's usual destinations remain visible and predictable while sponsored and recommendation clutter stays absent. Gallery is the calm default; Cinema emphasizes the next programme to resume; Launcher emphasizes fast, labelled access to apps and a readable queue.

## Brand Personality

Calm, cinematic, and deliberate. The interface should feel appropriate on a framed television in a home and remain immediately understandable from the sofa.

## Anti-references

- Samsung's advertising banner and sponsored recommendation rails.
- Large app icons that push useful content below the viewport.
- Themes that only recolor or reorder the same layout instead of changing its information hierarchy.
- Permanent cyan borders that make every app appear focused.
- Generic Live TV clip art, duplicated labels, and tiny metadata.
- Promotional hero carousels, autoplay video, glass panels, and decorative motion.

## Design Principles

1. Keep the owner's app rail visible on every Home theme, within each layout's documented capacity.
2. Give Gallery, Cinema, and Launcher different information hierarchies and first-focus behavior.
3. Reuse native launch and resume actions while owning layout, focus, and visual treatment.
4. Preserve Art Mode and SmartThings through the stock Samsung rail and return cleanly to stock navigation.
5. Use the whole 1920×1080 canvas without clipping focus, labels, or content.

## Home Themes

- **Gallery · default:** owner artwork remains the primary surface. Six app positions and three Continue Watching positions share one bottom lane. Initial focus is Live TV.
- **Cinema:** the selected Continue Watching item supplies a bounded hero, programme details, and progress. Five Continue Watching positions sit above ten app positions. Initial focus is the first available Continue Watching item, with Live TV as fallback.
- **Launcher:** a light, app-first surface removes the hero. Ten app positions remain across the top and five Continue Watching positions become full-width metadata rows. Initial focus is Live TV.

The selector is a persistent three-choice control ordered Gallery, Cinema, Launcher. Each choice is a separate remote-focus target, and Select applies that choice directly. Theme changes preserve the same semantic app or Continue Watching target when it exists; otherwise the destination theme uses its initial-focus rule.

## Accessibility & Inclusion

Use sofa-readable type, high contrast, explicit focus rings, and stable directional navigation. Never communicate focus with color alone. The owned surface uses no custom scale or crossfade effects; keylines and luminance changes keep focus visible.
