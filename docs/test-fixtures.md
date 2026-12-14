# Test fixtures: the environment variables the tests read

Most of Crow-Eye's tests build what they need in a temporary folder and always run. A few check
the parsers against real evidence: a parsed case, a disk image, a set of hives. Real evidence is
never committed to the repository (it belongs to a machine and its user), so those tests read
its location from an environment variable and **skip** without it. Every such skip names its
variable in the skip reason, so a run that skipped them says how to run them.

Rules for a new test that needs private data:

- Name the fixture with a variable `CROW_EYE_<WHAT>` (for example `CROW_EYE_FIXTURE_CASE`).
- Skip when it is not set, and put the variable's name in the skip reason
  (`"set CROW_EYE_FIXTURE_E01 to the first segment of a partial E01"`).
- Never test a hard-coded path (a drive letter, a home folder) in a skip condition, and never
  write a real user, machine or case name into a test. Use placeholders (`analyst`, `Alice`,
  `WORKSTATION-01`).
- Add the variable to this page.

Paths below are placeholders: `<case>` is a case folder, `<case>\Target_Artifacts` the folder
Crow-Eye writes its databases into.

## Cases and case databases

| Variable | Names | Tests that skip without it |
|---|---|---|
| `CROW_EYE_FIXTURE_CASE` | A parsed case folder, `<case>`. | `correlation_engine/tests/test_pipeline_e2e.py`, `test_verify_correlation_engine_launches.py`, `test_verify_timezone_propagation_e2e.py` |
| `CROW_EYE_CASE_ROOT` | A parsed case folder, `<case>`; the newest database of the wanted name under it is used. | `test_artifact_decoders_ground_truth.py`, `test_decoded_values_are_correct.py`, `test_new_case_clears_everything.py`, `test_registry_coverage_gaps.py`, `test_registry_headers_are_named.py`, `test_registry_hive_coverage.py`, `test_registry_raw_values_are_decoded.py`, `test_registry_times_are_utc.py`, `test_registry_user_column_is_meaningful.py`, `test_timestamps_are_populated.py` (all in `correlation_engine/tests`), `eye/tests/test_query_timeline_tool.py`, `timeline/tests/test_timeline_bridge_queries_run.py` |
| `CROW_EYE_CASE_DB` | One case database, `<case>\Target_Artifacts\registry_data.db`. Checked before `CROW_EYE_CASE_ROOT`. | `test_registry_times_are_utc.py`, `test_registry_raw_values_are_decoded.py`, `test_decoded_values_are_correct.py` |
| `CROW_EYE_LIVE_DB` | A `registry_data.db` from a live parse, `<case>\Target_Artifacts\registry_data.db`. | `test_gui_column_counts_match_schema.py`, `test_gui_renders_registry_tabs.py`, `test_live_offline_agree_on_content.py`, `test_stage3_coverage.py` |
| `CROW_EYE_OFFLINE_DB` | A `registry_data.db` from an offline parse of the same machine state as `CROW_EYE_LIVE_DB`. | `test_live_offline_agree_on_content.py`, `test_stage3_coverage.py` |
| `CROW_EYE_RESULTS_DB` | A correlation run's `<case>\output\correlation_results.db`. | `test_gui_renders_correlation_results.py`, `test_no_column_is_written_by_nothing.py` |
| `CROW_EYE_CASES_DIR` | A folder of cases kept outside the repository, `<cases>`; searched for a correlation run when `CROW_EYE_RESULTS_DB` is not set. | `test_gui_renders_correlation_results.py` |
| `CROW_EYE_P4RUN_DB` | A copy of the engine's p4run `correlation_results.db` (the test copies it again; the original is never opened). | `correlation_engine/tests/test_behaviour_results_view.py::test_the_real_p4run_copy` |
| `CROW_EYE_TEST_CASE` | A parsed case's `<case>\Target_Artifacts` folder, for the dashboards' bridges. | `visualizations/tests/test_full_record.py`, `visualizations/tests/test_insights_carry_their_subjects.py` (the case-backed tests) |
| `CROW_EYE_UBA_TEST_CASE` | A parsed case's `<case>\Target_Artifacts` folder. Without it the behaviour checks run over the built-in fixture case only. | `uba/tests/test_e2e_real_case.py` (the "real" parameter) |

## Evidence and images

| Variable | Names | Tests that skip without it |
|---|---|---|
| `CROW_EYE_FIXTURE_E01` | A partial E01: its first segment only, `<images>\<name>.E01`. | `correlation_engine/tests/test_custody_and_integrity.py::ImageIntegrityTests::test_partial_e01_is_reported` |
| `CROW_EYE_EVIDENCE_DIR` | A private evidence folder from a live acquisition, `<evidence>`. | `correlation_engine/tests/test_round21_reparse_guards.py` (the SRUM and browser copies) |
| `CROW_EYE_EVIDENCE_PROFILE` | The user profile inside `CROW_EYE_EVIDENCE_DIR` (default `analyst`). | Used with `CROW_EYE_EVIDENCE_DIR`. |
| `CROW_EYE_DIRTY_HIVES` | A folder of hives with their `.LOG1` / `.LOG2`, taken from one VSS snapshot, `<hives>`. | `correlation_engine/tests/test_transaction_log_replay.py` (the oracle test) |

## Release and privacy checks

| Variable | Names | Tests that skip without it |
|---|---|---|
| `CROW_EYE_RELEASE_OPS` | The Release-Ops folder holding the Start-Here template, `<release-ops>`. Found by walking up from the tests when not set. | `correlation_engine/tests/test_d152_start_here.py` |
| `CROW_EYE_PRIVATE_LITERALS` | An untracked text file, `<private-literals.txt>`, with one more private word per line for the privacy scan. Optional: nothing skips without it. | `correlation_engine/tests/test_d152_privacy.py` reads it. |
| `CROW_EYE_SRC` | The Crow-Eye source tree (the open-source `Crow-Eye` folder), `<crow-eye-src>`. When not set, the `Crow-Eye` folder beside the EXE repository is used. | `Artifacts_Collectors/tests/test_prb_schema_checklist.py::TestTheSourceTree` (the source tree carries the same browser columns) |

## Switches (not fixtures)

| Variable | Means | Tests that skip without it |
|---|---|---|
| `CROWEYE_NO_SELF_ELEVATE` | `1`: Crow-Eye does not ask to restart elevated, so a GUI test can build its windows. | The GUI tests in `test_app_fonts.py`, `test_app_theme.py`, `test_artifact_icons.py`, `test_behaviour_steps_editor.py`, `test_case_setup_dialog.py`, `test_column_colors.py`, `test_custody_ledger.py`, `test_elevation.py`, `test_engine_wing_icons.py`, `test_eye_settings_fit.py`, `test_logs_shortcut.py` (in `correlation_engine/tests`), `eye/tests/test_export_approval.py` |
| `CROWEYE_NO_BOOTSTRAP` | Set by `test_spawn_child_is_side_effect_free.py` for the child it starts. | Nothing skips. |
| `CROWEYE_NO_WELCOME` | Set by `test_welcome_dialog.py` to keep the welcome dialog closed. | Nothing skips. |
| `CROWEYE_MFT_WORKERS` | The MFT parser's worker count, set by `test_mft_parallel_parse.py`. | Nothing skips. |
| `CROW_EYE_MANIFEST_URL` | The update manifest's address, for the update simulations in `scratch/` (`test_live_update_sim.py`, `test_update_lifecycle.py`): `http://127.0.0.1:<port>/version.json`. | Not part of the test suites. |

## Running with fixtures

In a Windows command prompt, from the `Crow-Eye` folder:

    set CROW_EYE_FIXTURE_CASE=<case>
    set CROW_EYE_CASE_ROOT=<case>
    set CROW_EYE_FIXTURE_E01=<images>\<name>.E01
    python -m pytest correlation_engine/tests/test_custody_and_integrity.py -q -p no:cacheprovider

A test that still skips prints the variable it wants in its skip reason (`pytest -rs` lists the
reasons).
