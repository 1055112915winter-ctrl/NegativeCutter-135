# Tilted and Coloured Scanner Stripes

## Symptom

Some scans carry faint vertical banding that becomes **tilted** after the
polaroid card is perspective-rectified.  On the rectified crop the line drifts
across columns by roughly the card's rotation angle (typically 0.5–1.5°), and
it is often a single-channel colour line only a few levels strong.  The
vertical stripe pass in `dust.detect_stripes` compares fixed columns, so the
deviation is spread over several columns and the line is missed.  Lowering
`sensitivity` does not help: the failure is geometric, not a threshold.

## Pipeline

`negativecutter_core.tilted_stripes` keeps the per-segment column-statistics
idea but tracks a narrow chroma peak across row segments:

1. For each channel (`green = G-(R+B)/2`, `red = R-(G+B)/2`,
   `blue = B-(R+G)/2`), split the image into 256-row segments.
2. In each segment compute the column mean, subtract a 41-column median
   baseline, and keep local maxima that are narrow peaks with quiet flanks at
   ±8 px.
3. Link peaks across segments with a 10 px prediction window, fit
   `x = slope*y + intercept` per track, and keep tracks that span at least
   `max(600, 0.15 * height)` rows with a median deviation above `min_dev`.
4. Deduplicate the same line across channels by slope and intercept.
5. Repair each track with `dust.repair_stripes`, using an 11 px mask that
   follows the fitted trajectory in 512-row chunks.  The row-evidence checks
   inside `repair_stripes` then decide which rows are actually repaired.

## Gates and pitfalls

**Photo / white-border junctions.**  The boundary between the image area and
the card border is a strong luminance step.  Its colour fringe is a narrow
chroma peak and looks exactly like a stripe to a chroma-only detector.
Repairing it feathers the border into the photo.  Two gates are mandatory:

- `max_width=40`: a broad plateau (`_peak_width` near the whole image width)
  is a step, not a line.
- `max_step=25`: the mean luminance 12–40 px on each side of the peak must not
  differ by more than 25 levels.  A real stripe sits on a locally flat
  background; a border junction does not.

Both gates are covered by `TiltedStripeTest.test_photo_border_step_is_not_tracked`.
Do not raise `max_step` for card output; a line that only exists at the border
is not worth damaging the edge.

**Parallel lines.**  Banding often comes in groups.  Deduplicate only when
slope differs by <0.0025 and intercept by <max(12, 0.004*width); adjacent
parallel lines are usually 30–60 px apart.

**Split tracks.**  Content can hide a line for several segments, so the tracker
returns disjoint pieces of the same line.  Repair each piece; run the detector
again after the first pass to pick up residual segments that were previously
below the tracking threshold.

**Card mode.**  The white border is part of the deliverable.  Never repair a
track whose peak lies on the photo/border transition; the step gate above is
the safeguard, not a post-crop trim.

**Orientation.**  The pass only repairs pixels; it does not rotate content.
Cards scanned sideways or upside down stay that way.

## Parameters

| Parameter | Default | Meaning |
|---|---|---|
| `min_dev` | 4.5 | Median chroma deviation in 8-bit levels |
| `min_span_ratio` | 0.15 | Minimum track length as a fraction of height |
| `max_slope` | 0.03 | Pixels per row; about 1.7° |
| `max_width` | 40 | Reject broad plateaus / steps |
| `max_step` | 25.0 | Reject photo/border luminance steps |
| `max_tracks` | 24 | Upper bound per crop |

The CLI exposes these as `--tilted-min-dev`, `--tilted-min-span-ratio`,
`--tilted-max-width`, and `--tilted-max-step` on
`detect_thumb.py --dust-remove --tilted-stripes`.

## Usage

```bash
# engine CLI, together with dust and vertical stripes
./NegativeCutter --dust-remove --input crop.png --output dusted.png \
  --stripes --tilted-stripes --sensitivity 30

# batch pipeline used for real scans
python3 scripts/process_polaroid_batch.py \
  --input-dir /path/to/originals \
  --output-dir /path/to/cards \
  --engine /path/to/NegativeCutter \
  --modes card --allow-review
```

The batch keeps one JSON manifest per worker so several shards can write into
the same output directory; the parent merges them after all workers finish.

## Verification

- `tests/test_dust_stripes.py::TiltedStripeTest` covers detection of tilted
  green/red lines, repair fidelity (far pixels unchanged), rejection of a
  vertical step, and rejection of a photo/border fringe while a real line in
  the same image is still detected.
- Real 41-scan batch: after adding the step gate, the same card that produced
  four tracks (two on the photo borders) produces only the two real banding
  lines, and the 1:1 border comparison shows the original edge instead of a
  feathered band.
