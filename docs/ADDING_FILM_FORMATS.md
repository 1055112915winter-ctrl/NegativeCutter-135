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
| `645` | 120 | 4:3 | single strip or 2–4 parallel strips |
| `6x6` | 120 | 1:1 | single strip or 2–4 parallel strips |
| `6x7` | 120 | 7:6 | single strip or 2–4 parallel strips |
| `6x8` | 120 | 4:3 | single strip or 2–4 parallel strips |
| `6x9` | 120 | 3:2 | single strip or 2–4 parallel strips |

Equal ratios are not aliases: 35mm and 6x9 use different detector families.
120 multi-row scans (e.g. 6×2 double-row scans from Hasselblad labs) are detected
independently of the input container and fall back to the single-strip path when
the multi-band geometry is not confirmed. Multi-row 135 scans and 110 film remain
unsupported.

Hasselblad Flextight 3F `.fff` files (extended big-endian or little-endian TIFF
containers with 16-bit RGB pixels and multiple preview IFDs) are decoded from the
largest image IFD via `negativecutter_core.fff`, preserving 16-bit precision for
standalone GUI export and full-resolution refinement.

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
