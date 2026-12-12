#!/usr/bin/env python3
"""PERF-BENCH-001: golden-gated benchmark for the film detector.

Usage:
    .venv-build312/bin/python scripts/bench_perf001.py [--runs N] [--json OUT]

Per input and stage this prints one JSON line
``{input, stage, median_s, mad_s, frames_ok}`` to stdout (and appends the
same lines to the --json file when given). Stages:

- ``load_mean`` / ``load_max``: ``_load_image_array(channel_mode=...)``.
- ``analyze_fixed`` / ``analyze_auto``: full ``analyze_image`` runs with a
  fixed frame count and with auto detection. The fixed call mirrors the
  golden-truth annotation call for its format, so the correctness gate
  below is meaningful.
- ``cprofile_top15`` is not a timed stage: after the timed runs, one
  cProfile pass over the fixed call prints the top-15 cumulative entries
  to stderr (machine-readable stdout stays clean).

Benchmark inputs (never fabricated: a missing file is skipped with a
message, never timed with invented numbers):

- 135: ``test_files/Image 1  2 4 6 9.jpg`` (472 MP colour scan).
- 120: ``test_files/SHD4001.tif`` (201 MP).
- smoke only: ``tests/fixtures/rgb16.tif`` (tiny synthetic fixture).

Resolution order for ``test_files/`` inputs: ``$NEGATIVECUTTER_BENCH_DIR``
override, then ``test_files/`` next to this script's worktree, then the
main-checkout ``test_files/`` (the worktrees do not carry the large scans).
Golden files are looked up the same way (``--truth-dir`` overrides).

Timing rules (M10 section 5): one untimed warm-up run per stage warms the
page cache, ``gc.collect()`` separates runs, statistics are median ± MAD,
and a stage needs at least ``--runs`` samples (default 3, raised to 5 when
the warm-up takes < 1 s, per the "min 5 for <1 s stages" rule). A change
between two reports is only claimable when it exceeds BOTH 3x MAD and 5%
relative (see ``is_significant_change``; the bench itself only reports
numbers).

Correctness gate: the fixed-frames result for each non-smoke input is
compared against the golden JSON entry recorded for that file
(``tests/fixtures/135_edge_truth.json`` / ``120_edge_truth.json``;
SHD4001's entry lives in the 135 file, so its fixed call and gate point
there). Frame count and every gap and
long edge must sit inside the recorded bands -- i.e. drift > 0 px outside
the bands fails the bench and forces a non-zero exit. An input with no
golden entry (the 472 MP JPG is in neither file) skips its gate with an
explicit message; the smoke fixture is never gated.

Exit codes:
- 0: benchmark completed, every applicable golden gate passed. Inputs
  skipped because their files are missing do NOT fail the run (the skip
  is printed); with no inputs at all the bench warns and still exits 0
  after benchmarking whatever was found (at minimum the smoke fixture).
- 1: golden gate failure (frame-count mismatch or an edge outside its
  band), or an exception escaped a stage.
- 2: argparse usage error.
"""

from __future__ import annotations

import argparse
import cProfile
import gc
import io
import json
import os
import statistics
import sys
import time
import traceback
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core.detector import _load_image_array, analyze_image  # noqa: E402

SCRIPT_MAIN_CHECKOUT = Path(
    "/Users/winter/Documents/临时拷贝/Claude Code/filmcrop"
)

STAGE_LOAD_MEAN = "load_mean"
STAGE_LOAD_MAX = "load_max"
STAGE_ANALYZE_FIXED = "analyze_fixed"
STAGE_ANALYZE_AUTO = "analyze_auto"
STAGE_CPROFILE = "cprofile_top15"
TIMED_STAGES = (
    STAGE_LOAD_MEAN,
    STAGE_LOAD_MAX,
    STAGE_ANALYZE_FIXED,
    STAGE_ANALYZE_AUTO,
)

# How the fixed-frames call is made per golden identity. These mirror the
# annotation calls in tests/test_135_pixel_accuracy.py (135 identity, fixed
# 6) and tests/test_medium_format_pixel_accuracy.py (120 identity, auto
# with no aspect hint) so gate results are comparable with the test suite.
# SHD4001's golden entry lives in 135_edge_truth.json (its edges were
# annotated through the 135 pipeline), so its bench identity is "135":
# review option (a) gates it with the 135 annotation call rather than the
# auto-routed 120 call, which resolves to the 135 pipeline at 12 frames
# and matches no recorded band.
FIXED_CALLS = {
    "135": dict(expected_frames=6, aspect_ratio=3 / 2, film_format="35mm"),
    "120": dict(expected_frames=0, aspect_ratio=None, film_format=None),
}
# The auto-stage call: no format push, no frame count. Routing then
# follows the detector's own policy (geometry + signal probe).
AUTO_CALL = dict(expected_frames=0, aspect_ratio=None, film_format=None)


class BenchInput(namedtuple("BenchInput", ["fmt", "relpath", "truth_file", "smoke", "gate_fmt"])):
    __slots__ = ()

    def __new__(cls, fmt, relpath, truth_file, smoke, gate_fmt=None):
        # gate_fmt defaults to the input format; SHD4001 overrides it to
        # "135" because its golden entry lives in the 135 truth file.
        return super().__new__(cls, fmt, relpath, truth_file, smoke, gate_fmt or fmt)


BENCH_INPUTS = (
    BenchInput("135", "Image 1  2 4 6 9.jpg", "135_edge_truth.json", False),
    # SHD4001 is a 120 scan, but its golden entry is recorded in
    # 135_edge_truth.json via the 135 annotation call; gating identity
    # follows the golden, the input label stays 120.
    BenchInput("120", "SHD4001.tif", "135_edge_truth.json", False, gate_fmt="135"),
    BenchInput("smoke", "rgb16.tif", None, True),
)


def resolve_input(spec: BenchInput, bench_dir: Path | None, repo_root: Path) -> Path | None:
    """Locate one benchmark input, or None when it must be skipped."""
    if spec.smoke:
        candidate = repo_root / "tests" / "fixtures" / spec.relpath
        return candidate if candidate.is_file() else None
    override = os.environ.get("NEGATIVECUTTER_BENCH_DIR")
    candidates = []
    if bench_dir is not None:
        candidates.append(bench_dir / spec.relpath)
    if override:
        candidates.append(Path(override) / spec.relpath)
    candidates.append(repo_root / "test_files" / spec.relpath)
    candidates.append(SCRIPT_MAIN_CHECKOUT / "test_files" / spec.relpath)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_truth(truth_dir: Path, filename: str) -> dict | None:
    """Load a golden JSON by name, trying the worktree then the main checkout."""
    for base in (truth_dir, SCRIPT_MAIN_CHECKOUT / "tests" / "fixtures"):
        path = base / filename
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
    return None


def find_truth_entry(truth: dict | None, filename: str) -> dict | None:
    if not truth:
        return None
    for entry in truth.get("fixtures", []):
        if entry.get("fileName") == filename:
            return entry
    return None


def distance_to_band(value, band) -> int:
    low, high = band
    if value < low:
        return low - value
    if value > high:
        return value - high
    return 0


def gate_result(result: dict, entry: dict) -> tuple[bool, list[str]]:
    """Compare an analyze result against one golden entry.

    Returns (passed, problems). Drift of any edge outside its recorded
    band -- i.e. more than 0 px -- is a failure, exactly like the pixel
    accuracy tests.
    """
    problems: list[str] = []
    debug = result.get("debug") or {}
    gaps = debug.get("gapEdges")
    if gaps is None:
        return False, ["result carries no debug.gapEdges"]
    frame_count = result.get("frameCount")
    if frame_count is None:
        frame_count = len(gaps) + 1
    if frame_count != entry.get("frameCount"):
        problems.append(
            f"frameCount {frame_count} != golden {entry.get('frameCount')}"
        )
    expected_gaps = entry.get("gapEdgeBands") or []
    if len(gaps) != len(expected_gaps):
        problems.append(f"gap count {len(gaps)} != golden {len(expected_gaps)}")
    for i, (actual, expected) in enumerate(zip(gaps, expected_gaps)):
        for edge, band in ((actual[0], expected["left"]), (actual[1], expected["right"])):
            drift = distance_to_band(edge, band)
            if drift > 0:
                problems.append(f"gap[{i}] edge {edge} is {drift}px outside band {band}")
    long_edges = debug.get("longEdges")
    cross = entry.get("crossAxisEdgeBands") or {}
    if long_edges is None or "near" not in cross or "far" not in cross:
        problems.append("missing longEdges or crossAxisEdgeBands")
    else:
        for label, value, band in (
            ("near", long_edges[0], cross["near"]),
            ("far", long_edges[1], cross["far"]),
        ):
            drift = distance_to_band(value, band)
            if drift > 0:
                problems.append(f"long.{label} {value} is {drift}px outside band {band}")
    return not problems, problems


def is_significant_change(old_median: float, old_mad: float,
                          new_median: float, new_mad: float) -> bool:
    """M10 noise rule: a change counts only past BOTH 3x MAD and 5% relative."""
    if old_median <= 0:
        return False
    delta = abs(new_median - old_median)
    return delta > 3 * max(old_mad, new_mad) and delta > 0.05 * old_median


def effective_runs(requested: int, warmup_s: float) -> int:
    """At least 5 samples for sub-second stages (M10 section 5)."""
    if warmup_s < 1.0:
        return max(requested, 5)
    return max(requested, 1)


def time_stage(fn, runs: int) -> tuple[list[float], object]:
    """Warm up untimed once, then time ``runs`` samples with gc between them."""
    gc.collect()
    started = time.perf_counter()
    last = fn()
    warmup_s = time.perf_counter() - started
    samples = []
    for _ in range(effective_runs(runs, warmup_s)):
        gc.collect()
        started = time.perf_counter()
        last = fn()
        samples.append(time.perf_counter() - started)
    return samples, last


def median_mad(samples: list[float]) -> tuple[float, float]:
    median = statistics.median(samples)
    mad = statistics.median([abs(s - median) for s in samples])
    return median, mad


def make_load_fn(path: Path, channel_mode: str):
    def run():
        arr = _load_image_array(str(path), channel_mode=channel_mode)
        return arr.shape
    return run


def make_analyze_fn(path: Path, call_kwargs: dict):
    def run():
        return analyze_image(
            str(path),
            original_path=str(path),
            include_review_frames=True,
            **call_kwargs,
        )
    return run


def cprofile_top15(path: Path, call_kwargs: dict, topn: int = 15) -> str:
    profiler = cProfile.Profile()
    profiler.enable()
    analyze_image(
        str(path),
        original_path=str(path),
        include_review_frames=True,
        **call_kwargs,
    )
    profiler.disable()
    stream = io.StringIO()
    import pstats

    merged = pstats.Stats(profiler).stats
    rows = []
    for (filename, line, name), (cc, nc, tottime, cumtime, _callers) in merged.items():
        rows.append((filename, line, name, max(cc, nc), tottime, cumtime))
    rows.sort(key=lambda row: row[5], reverse=True)
    for filename, line, name, ncalls, tottime, cumtime in rows[:topn]:
        stream.write(
            f"{cumtime:9.3f}s cum {tottime:9.3f}s tot {ncalls:>10} calls "
            f"{Path(filename).name}:{line}({name})\n"
        )
    return stream.getvalue()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="PERF-BENCH-001 golden-gated detector benchmark"
    )
    parser.add_argument("--runs", type=int, default=3,
                        help="timed samples per stage (default 3; sub-second stages use at least 5)")
    parser.add_argument("--json", default=None,
                        help="also append the JSON result lines to this file")
    parser.add_argument("--bench-dir", default=None,
                        help="directory holding the large benchmark inputs (default: auto-detect)")
    parser.add_argument("--truth-dir", default=None,
                        help="directory holding the golden edge-truth JSON files")
    parser.add_argument("--only", default=None,
                        help="comma-separated subset of input formats: 135,120,smoke")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")

    repo_root = ROOT
    bench_dir = Path(args.bench_dir) if args.bench_dir else None
    truth_dir = Path(args.truth_dir) if args.truth_dir else repo_root / "tests" / "fixtures"
    only = None
    if args.only:
        only = {part.strip() for part in args.only.split(",") if part.strip()}

    lines: list[dict] = []
    gate_failures = 0
    stage_failures = 0
    benchmarked_any = False

    for spec in BENCH_INPUTS:
        if only is not None and spec.fmt not in only:
            continue
        path = resolve_input(spec, bench_dir, repo_root)
        label = spec.relpath
        if path is None:
            print(
                f"[skip] {label}: input not found (looked in --bench-dir, "
                "$NEGATIVECUTTER_BENCH_DIR, worktree test_files/, main checkout "
                "test_files/); skipping without fabricating numbers",
                file=sys.stderr,
            )
            continue

        truth_entry = None
        gate_applies = False
        gate_reason = "smoke fixture: never gated"
        if spec.truth_file and not spec.smoke:
            truth = load_truth(truth_dir, spec.truth_file)
            truth_entry = find_truth_entry(truth, label)
            if truth_entry is not None:
                gate_applies = True
                gate_reason = f"golden {spec.truth_file}"
            elif truth is None:
                gate_reason = f"golden file {spec.truth_file} not found; gate skipped"
            else:
                gate_reason = f"no golden entry for {label} in {spec.truth_file}; gate skipped"
        print(f"[bench] {label} ({spec.fmt}) gate: {gate_reason}", file=sys.stderr)

        fixed_kwargs = FIXED_CALLS.get(spec.gate_fmt, AUTO_CALL) if not spec.smoke else AUTO_CALL
        stage_funcs = {
            STAGE_LOAD_MEAN: make_load_fn(path, "mean"),
            STAGE_LOAD_MAX: make_load_fn(path, "max"),
            STAGE_ANALYZE_FIXED: make_analyze_fn(path, fixed_kwargs),
            STAGE_ANALYZE_AUTO: make_analyze_fn(path, AUTO_CALL),
        }

        fixed_result = None
        for stage in TIMED_STAGES:
            try:
                samples, last = time_stage(stage_funcs[stage], args.runs)
            except Exception:
                stage_failures += 1
                print(f"[error] {label} {stage}: stage raised", file=sys.stderr)
                traceback.print_exc(file=sys.stderr)
                continue
            benchmarked_any = True
            median, mad = median_mad(samples)
            if stage == STAGE_ANALYZE_FIXED:
                fixed_result = last
            frames_ok = None
            if stage in (STAGE_ANALYZE_FIXED, STAGE_ANALYZE_AUTO) and isinstance(last, dict):
                frames_ok = int(last.get("frameCount") or 0)
            record = {
                "input": label,
                "stage": stage,
                "median_s": round(median, 6),
                "mad_s": round(mad, 6),
                "frames_ok": frames_ok,
                "runs": len(samples),
                "samples_s": [round(s, 6) for s in samples],
            }
            lines.append(record)
            print(json.dumps(record), flush=True)

        if gate_applies and truth_entry is not None and fixed_result is not None:
            passed, problems = gate_result(fixed_result, truth_entry)
            if not passed:
                gate_failures += 1
                print(f"[gate FAIL] {label}: " + "; ".join(problems), file=sys.stderr)
            else:
                print(f"[gate ok] {label}: frameCount and every edge inside golden bands", file=sys.stderr)

        try:
            gc.collect()
            top = cprofile_top15(path, fixed_kwargs)
            print(f"[cprofile] {label} {STAGE_CPROFILE} top15 (cumulative):\n{top}", file=sys.stderr)
        except Exception:
            print(f"[error] {label} {STAGE_CPROFILE}: profiling raised", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)

    if args.json:
        out_path = Path(args.json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("a", encoding="utf-8") as handle:
            for record in lines:
                handle.write(json.dumps(record) + "\n")

    if not benchmarked_any:
        print("[warn] no benchmark input was available; nothing was timed", file=sys.stderr)

    if gate_failures or stage_failures:
        print(
            f"[bench] FAILED gate_failures={gate_failures} stage_failures={stage_failures}",
            file=sys.stderr,
        )
        return 1
    print("[bench] OK (missing inputs were skipped, see [skip] lines)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
