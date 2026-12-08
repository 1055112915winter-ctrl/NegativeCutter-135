# Testing

## Environment

Use Python 3.14 and `requirements-dev.txt` to create `.venv` as shown in the root
README. The test commands prefer `.venv/bin/python3`; `NEGATIVECUTTER_PYTHON`
overrides that choice. Missing dependencies fail at preflight with setup steps.
No command implicitly installs dependencies or changes the global Python.

Lua tests prefer a standalone `luajit` on PATH. Alternatively set
`NEGATIVECUTTER_LUAJIT_LIBRARY` to a LuaJIT 5.1 dynamic library. The old IINA/OBS/
Resolve discovery remains a compatibility fallback for existing developer Macs.

## Deterministic unit suite

```bash
scripts/run_unit_tests.sh
```

This runs the deterministic APP/core Python tests, an explicit allow-list of
deterministic plugin tests, Capture One pure Python tests, and standalone LuaJIT tests (including the four-way
production coordinate transform and error diagnostics regressions). Fixture-backed tests
are deliberately excluded here, so a green result has no hidden
"expected skip" cases. It also does not discover Lightroom UI/E2E automation
scripts.

Every root `tests/test_*.py` file must be classified as either deterministic or
fixture-backed. `tests/test_test_commands.py` enforces that classification so a
new test cannot be silently omitted from both gates.

## Unified non-Computer-Use gate

Use the composed entrypoint when handing off a local verification result:

```bash
scripts/verify_non_computer_use.sh all
```

Use `quick` for deterministic checks only, or `fixtures` when the large local
sample corpus is already available. The composed gate also runs shell syntax,
Python compilation with a temporary bytecode prefix, and `git diff --check`.
It does not claim Lightroom UI acceptance or distributable-artifact
verification; those remain separate gates.

## macOS distribution gates

The release workflow is intentionally fail-closed:

```bash
scripts/verify_macos_artifact.sh --root NegativeCutter-135.lrplugin/NegativeCutter \
  --arch arm64 --min-macos 14.0
packaging/build_macos_pkg.sh --source-plugin NegativeCutter-135.lrplugin \
  --output /absolute/path/NegativeCutter.pkg --version 2.4.7
```

The first command requires Developer ID signatures by default; use
`--allow-adhoc` only for local structural diagnostics, never as release
evidence. The PKG command requires Developer ID Application/Installer
identities and a `notarytool` keychain profile. It signs nested Mach-O code,
checks architecture and deployment targets, notarizes, staples, and runs
Gatekeeper/package verification. Missing credentials are a blocked release
gate, not a reason to weaken the checks.

## Real recognition fixtures

```bash
scripts/run_fixture_tests.sh
```

By default a worktree locates `test_files/` beside the shared `.git` directory.
Override with `FILMCROP_FIXTURE_ROOT=/path/to/test_files`.

The fixture gate covers:

- 135: `52191`, `52194`, `SHD4001`, `luckyc20013` — six frames, strict 3:2,
  no review, safe rotation; plus measured pixel-edge truth bands
  (`tests/fixtures/135_edge_truth.json`, asserted by
  `tests/test_135_pixel_accuracy.py`) and a rotation ground-truth baseline
  (`tests/test_rotation_truth.py`: downscaled strips rotated by
  ±1°/±2°, candidate angle must match the applied angle within 0.5°);
- DNG: `raw0014` — automatic six-frame regression;
- 120: `Untitled (3)` and `未标题(1)` — four frames in auto and explicit 645
  modes, plus the reviewed pixel-edge truth bands.

`scripts/evaluate_120_precision.py` and `scripts/evaluate_135_precision.py`
re-run the detectors against the truth-band JSON files directly
(`--fixture-root test_files`, `--json` for machine-readable output) and
report per-edge band distance; both additionally print per-frame scan-axis
IoU against the truth frame intervals as information only (the PASS
criterion is still zero distance to every band). The 135 evaluator resolves
fixtures via `NEGATIVECUTTER_TEST_135_DIR` (directory joined with the
entry's fileName) or `--fixture-root`.

The compatibility probe
`NegativeCutter-135.lrplugin/tests/test_dng_decode_gate.py` is not part of the
standard gates because its `subifd` assertion is environment-specific: an
installed `rawpy` loader is expected to win on machines with rawpy available.
Run it only when validating the no-rawpy fallback environment.

## Lightroom E2E

Lightroom UI automation is opt-in and must be run only with Lightroom open and
the intended catalog selected. It is not imported by unit discovery. Record
the application version, plugin bundle, sample, orientation, and resulting
develop settings when running it.

## Adding a regression

Write the smallest test that fails for the observed symptom, verify RED, make
one change, verify GREEN, then run both scripts. A visual overlay is supporting
evidence, not a substitute for coordinate assertions.

## Capture One host compilation

`NegativeCutter-CaptureOne/run_tests.sh --unit` runs without host automation.
The default command additionally compiles both AppleScripts using the installed
Capture One 23 dictionary. A sandbox/XPC failure is an environment failure;
repeat compilation outside the sandbox without executing the worker. Never
silently turn a compile failure into a passing host gate.

## Explicit developer previews

`.venv-build312/bin/python scripts/build_developer_previews.py` builds the five
isolated arm64 previews (crop Lightroom/standalone, dust Lightroom/standalone,
Capture One) in `release/v2.5.0-developer-preview/`. It preserves installed
bundles and uses the existing Lightroom payload allowlists, a fresh shared
engine, exact manifests, extracted-package checks and temporary installer
targets. The archives are ad-hoc signed and retain
`UNNOTARIZED-DEVELOPER-PREVIEW` in their names; this command does not relax the
formal build scripts or claim Developer ID/notarization/target-Mac acceptance.
Capture One compilation needs access to the host dictionary.
