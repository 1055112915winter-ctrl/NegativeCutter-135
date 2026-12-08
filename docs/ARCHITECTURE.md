# Architecture

FilmCrop has one detection product with three adapters:

```text
Standalone APP ─┐
Lightroom Lua ──┼─> src/negativecutter_core ─> frames + diagnostics
Capture One AS ─┘
```

## Ownership

- `src/negativecutter_core/detector.py` is the only detector implementation.
- `formats.py` owns film codes, families, and aspect ratios.
- `medium_format.py` owns the decision to enter the isolated 120 route.
- `rotation.py` owns rotation estimation and safety rejection.
- `orientation.py` owns pure AB/BC/CD/DA rectangle and angle transforms.
- `APP/filmcrop/detector.py` and
  `NegativeCutter-135.lrplugin/filmcrop/detector.py` are module aliases. Do not
  add detector policy to either adapter.
- APP GUI/export code stays under `APP/filmcrop`.
- Lightroom metadata, virtual copies, and develop settings stay in Lua.
- Capture One selection, clone variants, pixel crop conversion, and scripting
  installation stay under `NegativeCutter-CaptureOne`. Its bridge invokes the
  same packaged JSON detector; it does not own or copy detector policy.
- `NegativeCutter-135.lrplugin/RecognitionWorkflow.lua` owns the shared
  settings, preview-mode, progress, cancellation, and outcome flow used by
  Detect Frames and Batch Process. The two menu files remain thin entry
  adapters that provide their titles, preference keys, and defaults.
- `src/negativecutter_core/dust.py` owns dust-spot detection, TELEA repair,
  and the opt-in vertical-stripe channel (Epson-style dust lines, disjoint
  from the spot channel by design). The crop APP and crop Lightroom workflow
  do not expose dust repair. The standalone Dust app owns the preview overlay
  (clickable spot markers and cyan stripe bands) and export;
  `NegativeCutter-Dust.lrplugin` owns batch repair. Both call the packaged
  engine, which exposes the same pipeline as
  `detect_thumb.py --dust-remove [--stripes]`. Released binaries ship TELEA
  only; LaMa (torch) stays in the development tool
  `dust/instant_dust_remover.py`.
- `src/negativecutter_core/errors.py` owns the error taxonomy (errorCode →
  category + user-facing hint). `NegativeCutter-135.lrplugin/ErrorCenter.lua`
  and `NegativeCutter-CaptureOne/negativecutter_captureone/diagnostics.py`
  hold adapter-side mirrors kept in sync by contract tests. Adapters record
  classified errors as JSONL beside their logs and bundle them into the
  feedback zip (`FeedbackPack.lua` / APP `diagnostics.py` / C1 `feedback`
  subcommand); no error telemetry ever leaves the machine automatically.

## Compatibility boundary

Callers continue to import `filmcrop.detector`. The adapter aliases that module
to `negativecutter_core.detector`, including private helpers used by existing
tests and `unittest.patch`. PyInstaller specs explicitly include `src` and all
core modules.

Lightroom entry modules load shared Lua code with `dofile()` from the plugin
root and use SDK 5/6-era APIs. This preserves the existing Lightroom Classic
10+ loading boundary without requiring newer module registration behavior.

Capture One's first compatibility boundary is macOS Capture One 23 / 16.1.
The adapter uses the app's AppleScript dictionary for selected variants,
source paths/dimensions, `clone variant`, pixel `crop`, and adjustment
`rotation`. Its stable TSV bridge protocol keeps AppleScript out of JSON and
geometry parsing while the detector remains the existing JSON executable.

## Change rule

Behavior changes start with a failing core test. Adapter tests cover only data
mapping, process invocation, and product-specific UI. Never copy the canonical
detector back into APP or the plugin.
