#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"
. "$ROOT/scripts/dev_env.sh"

# Core-package tests import negativecutter_core; make src importable for
# test modules that do not insert it into sys.path themselves.
PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH

# Keep fixture-backed tests out of the deterministic gate.  They are run by
# run_fixture_tests.sh with their required assets and must not appear as an
# apparently-green suite full of expected skips here.
for pattern in \
  test_120_rotation.py \
  test_120_scan_edges.py \
  test_120_stage2_anchors.py \
  test_135_multiband_consensus.py \
  test_app_diagnostics.py \
  test_core_compatibility.py \
  test_detector_dead_code.py \
  test_development_tools.py \
  test_dust_app.py \
  test_dust_cli.py \
  test_dust_core.py \
  test_dust_stripes.py \
  test_error_taxonomy.py \
  test_format_api_routing.py \
  test_format_registry.py \
  test_fff_loading.py \
  test_multi_strip_120.py \
  test_frame_count_limits.py \
  test_gap_adaptive_threshold.py \
  'test_gui_*.py' \
  test_light_leak_mask.py \
  test_lua_adapter_contracts.py \
  test_maxchannel_projection.py \
  test_medium_format_confidence.py \
  test_medium_format_gap_refinement.py \
  test_orientation_contract.py \
  test_property_boundaries_corners.py \
  test_package_app.py \
  test_polaroid.py \
  test_property_batch.py \
  test_property_hairs.py \
  test_property_polaroid_parity.py \
  test_property_zoom_parse.py \
  test_refine_boundary_pairs.py \
  test_rotation_presmooth_fusion.py \
  test_rotation_safety.py \
  test_routing_signal_features.py \
  test_scale_invariant_constants.py \
  test_test_commands.py
do
  python3 -m unittest discover -s tests -p "$pattern" -v
done

"$ROOT/NegativeCutter-CaptureOne/run_tests.sh" --unit

for pattern in \
  test_plugin_hardening.py \
  test_live_crop_preview.py \
  test_preview_dialog_contract.py \
  test_recognition_ui_contract.py \
  test_medium_format_detection.py
do
  PYTHONPATH=NegativeCutter-135.lrplugin python3 -m unittest discover \
    -s NegativeCutter-135.lrplugin/tests -p "$pattern" -v
done

python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_applier_rotation_safety.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_error_center.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_json_unicode.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_direction_align_fourway.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_process_agent_orientation.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_multi_strip_crop.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_preview_agent.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_preview_runtime.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_process_pipeline.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_recognition_progress.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_property_parse.lua
python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_property_crop.lua
python3 scripts/run_lua_test.py tests/dust_render.lua
python3 scripts/run_lua_test.py tests/lightroom_dropdowns.lua
python3 scripts/run_lua_test.py tests/drag_review_workflow.lua
python3 scripts/run_lua_test.py tests/win_adapter_contract.lua
