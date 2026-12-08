# Adding Film Formats

1. Add one `FilmFormat` entry in `src/negativecutter_core/formats.py`.
2. Choose the real family (`135`, `120`, or another explicitly implemented
   family). Do not infer family from aspect ratio.
3. Add registry tests for normalized code, family, and ratio.
4. Add route tests for horizontal and vertical storage.
5. Add explicit frame-count and auto-mode tests.
6. Add at least one real fixture with independently reviewed frame boundaries.
7. Add the option to both APP and Lightroom selectors only after core tests are
   green.
8. Run unit, fixture, Lua orientation, and packaging gates.

## Current supported matrix

| Code | Family | Ratio | Scope |
|---|---|---:|---|
| `35mm` | 135 | 3:2 | single strip |
| `645` | 120 | 4:3 | single strip |
| `6x6` | 120 | 1:1 | single strip |
| `6x7` | 120 | 7:6 | single strip |
| `6x8` | 120 | 4:3 | single strip |
| `6x9` | 120 | 3:2 | single strip |

Equal ratios are not aliases: 35mm and 6x9 use different detector families.
Multi-row scans and 110 film remain unsupported until real fixtures and a
separate detection model exist.

## Instant film (Instax / 拍立得)

| Code | Family | Ratio | Scope |
|---|---|---:|---|
| `instax` | instant | 86:54 (mini card) | loose cards on a scanner bed |

Instant film does not use the strip detector. When `analyze_image` resolves
`film_format` to family `instant`, it routes to
`negativecutter_core.polaroid.detect_polaroid_cards`, which finds each
white-bordered card as a bright quadrilateral (mini and square cards share
this path). Each card becomes one standard frame dict (bounding box +
`relative*` fields) plus instant-specific metadata:

- `corners`: card quad in TL/TR/BR/BL order, full-image pixels — a
  perspective crop target, not an axis-aligned box.
- `photoBox`: quad of the photo area inside the white border, or `None`.
- `cropAngle`: per-card skew in degrees; the top-level `cropAngle` is the
  median across cards.

Low-confidence results follow the same needsReview fuse as the film
pipelines: suspicious coordinates are withheld unless
`include_review_frames` is set.

The `/crop` API endpoint rectifies any frame carrying `corners` with
`polaroid.rectify_card` (perspective warp); the per-frame `cropTarget`
field (`"card"`, default, or `"photo"`) selects the full card or the
borderless photo. Frames without `corners` still go through the legacy
axis-aligned `crop_and_save` path.
