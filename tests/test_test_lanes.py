from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import test_lanes
from tools import windows_ci_shards as shards
from tools.ci_candidate import verify_candidate_jobs
from tools.test_lanes import (
    ALL_LANE,
    BASE_LANES,
    CI_POLICY,
    CI_PYTHON_VERSIONS,
    DETERMINISTIC_PERFORMANCE_TEST_IDS,
    LANE_MODULES,
    MANUAL_TIMING_QUALIFICATION_TEST_IDS,
    PLATFORM_ORDINARY_HOSTS,
    PLATFORM_ORDINARY_TEST_IDS,
    PLATFORM_RUNNER_GATE_HOSTS,
    PLATFORM_RUNNER_GATE_MODULE,
    PLATFORM_RUNNER_GATE_TEST_IDS,
    PLATFORM_SMOKE_MODULES,
    RELEASE_CANDIDATE_EVENT,
    TestLaneError,
    build_lane_plan,
    ci_matrix,
    discover_tests,
    main as lane_main,
    platform_smoke_suite,
    validate_ci_policy,
    validate_ci_selection,
    validate_ci_test_allocation,
)


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tools" / "test_lanes.py"


def flatten_suite(suite: unittest.TestSuite) -> tuple[unittest.TestCase, ...]:
    cases: list[unittest.TestCase] = []
    stack = [suite]
    while stack:
        item = stack.pop()
        if isinstance(item, unittest.TestSuite):
            stack.extend(reversed(tuple(item)))
        else:
            if not isinstance(item, unittest.TestCase):
                raise AssertionError("standard discovery returned an invalid item")
            cases.append(item)
    return tuple(cases)


def standard_discovery_ids() -> tuple[str, ...]:
    loader = unittest.TestLoader()
    suite = loader.discover(
        start_dir=str(ROOT / "tests"),
        pattern="test*.py",
        top_level_dir=str(ROOT / "tests"),
    )
    if loader.errors:
        raise AssertionError(f"standard discovery failed: {len(loader.errors)}")
    return tuple(case.id() for case in flatten_suite(suite))


def assert_lane_error(
    testcase: unittest.TestCase,
    expected_code: str,
    callback,
) -> None:
    with testcase.assertRaises(TestLaneError) as caught:
        callback()
    testcase.assertEqual(caught.exception.code, expected_code)


class TestLanePolicyTests(unittest.TestCase):
    def test_candidate_requires_each_finished_job_from_one_attempt(self):
        identity = {"sha": "candidate", "run_id": 42, "attempt": 2}
        names = [
            "Repository test policy",
            "Platform checks (ubuntu-24.04, Python 3.12)",
            "Platform checks (macos-15, Python 3.12)",
            "Check shard coverage (Python 3.12)",
            "Check shard coverage (Python 3.14)",
            *(f"Windows shard {n} (Python {v})" for v in ("3.12", "3.14") for n in (1, 2, 3)),
        ]
        jobs = [
            {"name": name, "head_sha": "candidate", "run_id": 42, "run_attempt": 2,
             "status": "completed", "conclusion": "success"} for name in names
        ]
        gate = {"name": "Full release-candidate gate", "status": "in_progress"}
        verify_candidate_jobs([{"jobs": jobs[:4]}, {"jobs": [*jobs[4:], gate]}], **identity)

        for i, job in enumerate(jobs):
            others = jobs[:i] + jobs[i + 1:]
            for label, replacements in (
                ("missing", []), ("duplicate", [job, job]),
                ("wrong SHA", [{**job, "head_sha": "other"}]),
                ("wrong run", [{**job, "run_id": 41}]),
                ("previous attempt", [{**job, "run_attempt": 1}]),
                ("unfinished", [{**job, "status": "in_progress", "conclusion": None}]),
                *((outcome, [{**job, "conclusion": outcome}])
                  for outcome in ("failure", "skipped", "cancelled", "timed_out")),
            ):
                with self.subTest(job=job["name"], condition=label), self.assertRaises(ValueError):
                    verify_candidate_jobs([{"jobs": others + replacements}], **identity)

    def test_windows_shards_partition_each_runtimes_actual_discovery(self):
        inventory = discover_tests(ROOT)
        plan = inventory.plan
        selections = shards.shard_ids(plan)
        self.assertEqual(tuple(selections), (1, 2, 3))
        self.assertCountEqual([test for group in selections.values() for test in group], standard_discovery_ids())
        modules = {}
        for shard, selected in selections.items():
            ids = set(selected)
            self.assertEqual(selected, [test for test in plan.test_ids if test in ids])
            for test in selected:
                module = test.split(".", 1)[0]
                self.assertEqual(modules.setdefault(module, shard), shard)
        for group in shards.MODULE_GROUPS:
            self.assertEqual(len({modules[module] for module in group}), 1)
        self.assertTrue(set(MANUAL_TIMING_QUALIFICATION_TEST_IDS).issubset(
            selections[modules["test_backup_performance"]]))
        self.assertEqual(len({modules[module] for module in (
            "test_review_finalization", "test_review_handoff_preparation", "test_review_workspace")}), 3)

    def test_shard_reports_use_actual_execution_and_reject_incomplete_or_mixed_results(self):
        class Fixture(unittest.TestCase):
            def test_first(self):
                self.assertEqual(os.environ["CODEX_THREAD_ID"], "00000000-0000-4000-8000-000000000001")

            @unittest.skip("POSIX executable mode")
            def test_second(self):
                self.fail("should be skipped")

            def test_third(self):
                self.assertTrue(True)

        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Fixture)
        cases = tuple(suite)
        ids = [case.id() for case in cases]
        plan = mock.Mock(test_ids=ids)
        inventory = mock.Mock(cases=cases, plan=plan)
        selections = {n: [test] for n, test in enumerate(ids, 1)}
        identity = {"python": "3.12", "GITHUB_SHA": "candidate", "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1"}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            directory = Path(tmp)
            for shard, selected in selections.items():
                artifact = directory / f"windows-1-3.12-{shard}"
                shards.run_shard(inventory, selected, identity, shard, artifact)
            shards.verify_reports(inventory, selections, identity, directory)
            path = directory / "windows-1-3.12-2" / "shard-2.json"
            original = path.read_text(encoding="utf-8")
            report = json.loads(original)
            self.assertEqual(report["tests"][0]["outcome"], "skip")
            for label, changed in (
                ("missing ID", {**report, "tests": []}),
                ("duplicate", {**report, "tests": 2 * report["tests"]}),
                ("wrong ID", {**report, "tests": [{**report["tests"][0], "id": ids[0]}]}),
                ("failure", {**report, "success": False}),
                ("wrong shard", {**report, "shard": 1}),
                ("unexplained skip", {**report, "tests": [{"id": ids[1], "ms": 0, "outcome": "skip"}]}),
                ("different reason", {**report, "tests": [
                    {**report["tests"][0], "skip_reason": "test temporarily disabled"}]}),
                ("expected failure", {**report, "tests": [{**report["tests"][0], "outcome": "expected_failure"}]}),
                *((key, {**report, "identity": {**identity, key: "different"}}) for key in identity),
            ):
                with self.subTest(label):
                    path.write_text(json.dumps(changed), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        shards.verify_reports(inventory, selections, identity, directory)
            path.unlink()
            with self.assertRaises(ValueError):
                shards.verify_reports(inventory, selections, identity, directory)
            path.write_text(original, encoding="utf-8")
            (directory / "windows-1-3.12-4").mkdir()
            with self.assertRaises(ValueError):
                shards.verify_reports(inventory, selections, identity, directory)

    def test_shard_rejects_unapproved_skips_including_subtests(self):
        class Fixture(unittest.TestCase):
            @unittest.skip("temporarily disabled")
            def test_undecided(self):
                self.fail()

            def test_runtime(self):
                self.skipTest("POSIX executable mode")

            def test_subtest(self):
                with self.subTest(case="one"):
                    self.skipTest("temporarily disabled")

        cases = tuple(unittest.defaultTestLoader.loadTestsFromTestCase(Fixture))
        ids = [case.id() for case in cases]
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()):
            directory = Path(tmp)
            with self.assertRaisesRegex(ValueError, "invalid test result"):
                shards.run_shard(mock.Mock(cases=cases), ids, {}, 1, directory)
            report = json.loads((directory / "shard-1.json").read_text(encoding="utf-8"))
            self.assertIs(report["success"], False)
            self.assertEqual([(row["id"], row["outcome"]) for row in report["tests"]],
                             [(test_id, "unexpected_skip") for test_id in ids])

    def test_shard_refuses_an_unexecuted_or_skipped_timing_qualifier(self):
        qualifier = MANUAL_TIMING_QUALIFICATION_TEST_IDS[0]
        report = {"identity": {}, "shard": 1, "success": True, "tests": []}
        with self.assertRaises(ValueError):
            shards.check_report(report, {}, 1, [qualifier], {})
        report["tests"] = [{"id": qualifier, "outcome": "skip", "ms": 0, "skip_reason": "POSIX executable mode"}]
        with self.assertRaises(ValueError):
            shards.check_report(report, {}, 1, [qualifier], {qualifier: "POSIX executable mode"})

    def test_runtime_timezone_skip_is_limited_to_the_specific_test_and_reason(self):
        case = unittest.FunctionTestCase(lambda: None)
        zone_case = ("test_review_wait_controller.ReviewWaitControllerTests."
                     "test_named_zone_matches_actual_wall_clock")
        with mock.patch.object(case, "id", return_value=zone_case):
            allowed = shards.windows_skip_reasons([case])
        reason = "system IANA timezone database unavailable"
        row = {"id": zone_case, "ms": 0, "outcome": "skip", "skip_reason": reason}
        report = {"identity": {}, "shard": 1, "success": True, "tests": [row]}
        shards.check_report(report, {}, 1, [zone_case], allowed)
        row["skip_reason"] = "unrelated reason"
        with self.assertRaisesRegex(ValueError, "unqualified Windows skip"):
            shards.check_report(report, {}, 1, [zone_case], allowed)
        row.update(id="unrelated.test", skip_reason=reason)
        with self.assertRaisesRegex(ValueError, "unqualified Windows skip"):
            shards.check_report(report, {}, 1, ["unrelated.test"], allowed)

    def test_check_discovery_does_not_require_git_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = {
                key: value
                for key, value in os.environ.items()
                if not key.upper().startswith("GIT_")
            }
            environment["GIT_DIR"] = str(Path(temporary) / "missing-git-dir")

            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(RUNNER),
                    "--repo",
                    str(ROOT),
                    "--check",
                ],
                cwd=ROOT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
                timeout=30,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, "")
        self.assertRegex(
            completed.stdout,
            r"\Atest lanes: PASS \(all=\d+; fast=\d+; "
            r"integration=\d+; release=\d+\)\n\Z",
        )

    def test_current_inventory_exactly_matches_standard_discovery(self):
        inventory = discover_tests(ROOT)
        standard_ids = standard_discovery_ids()
        expected_functional = (
            "test_backup_performance.BackupPerformanceTests."
            "test_copied_fixture_has_own_evidence_identity_and_preserves_source",
            "test_backup_performance.BackupPerformanceTests."
            "test_small_and_large_backup_only_functional_contract",
            "test_backup_performance.BackupPerformanceTests."
            "test_small_and_large_viewer_and_combined_functional_contract",
        )
        expected_qualification = (
            "test_backup_performance.BackupPerformanceTests."
            "test_small_and_large_backup_only_performance_contract",
            "test_backup_performance.BackupPerformanceTests."
            "test_small_and_large_viewer_and_combined_performance_contract",
        )

        self.assertEqual(inventory.plan.test_ids, standard_ids)
        self.assertEqual(len(standard_ids), len(set(standard_ids)))
        self.assertEqual(
            sum(len(inventory.plan.ids_for(lane)) for lane in BASE_LANES),
            len(standard_ids),
        )
        self.assertEqual(inventory.plan.ids_for(ALL_LANE), standard_ids)
        self.assertEqual(
            dict(inventory.plan.module_owners)["test_test_lanes"],
            "release",
        )
        self.assertEqual(
            dict(inventory.plan.module_owners)["test_backup_performance"],
            "release",
        )
        self.assertEqual(
            dict(inventory.plan.module_owners)["test_review_wait_failure_boundaries"],
            "integration",
        )
        self.assertEqual(DETERMINISTIC_PERFORMANCE_TEST_IDS, expected_functional)
        self.assertEqual(
            MANUAL_TIMING_QUALIFICATION_TEST_IDS,
            expected_qualification,
        )
        self.assertEqual(
            tuple(
                test_id
                for test_id, module in zip(
                    inventory.plan.test_ids,
                    inventory.plan.test_modules,
                    strict=True,
                )
                if module == "test_backup_performance"
            ),
            tuple(sorted((*expected_functional, *expected_qualification))),
        )
        validate_ci_test_allocation(inventory.plan)

    def test_ci_event_selection_defers_only_manual_timing_qualification(self):
        inventory = discover_tests(ROOT)
        release_ids = inventory.plan.ids_for("release")
        full_ids = inventory.plan.test_ids
        qualification = frozenset(MANUAL_TIMING_QUALIFICATION_TEST_IDS)
        expected_nonmanual = tuple(
            test_id for test_id in release_ids if test_id not in qualification
        )

        self.assertEqual(inventory.ids_for("release"), release_ids)
        self.assertTrue(
            set(DETERMINISTIC_PERFORMANCE_TEST_IDS).issubset(release_ids)
        )
        self.assertTrue(qualification.issubset(release_ids))
        for event in ("pull_request", "push"):
            with self.subTest(event=event):
                selected = inventory.ids_for("release", ci_event=event)
                selected_suite = tuple(
                    case.id()
                    for case in flatten_suite(
                        inventory.suite_for("release", ci_event=event)
                    )
                )
                self.assertEqual(selected, expected_nonmanual)
                self.assertEqual(selected_suite, expected_nonmanual)
                self.assertEqual(set(release_ids) - set(selected), qualification)
                self.assertTrue(
                    set(DETERMINISTIC_PERFORMANCE_TEST_IDS).issubset(selected)
                )

        for version in CI_PYTHON_VERSIONS:
            with self.subTest(event=RELEASE_CANDIDATE_EVENT, version=version):
                observed_version = tuple(int(part) for part in version.split("."))
                validate_ci_selection(
                    event=RELEASE_CANDIDATE_EVENT,
                    expected_python=version,
                    lane=ALL_LANE,
                    runtime_version=observed_version,
                )
                self.assertEqual(
                    inventory.ids_for(
                        ALL_LANE,
                        ci_event=RELEASE_CANDIDATE_EVENT,
                    ),
                    full_ids,
                )
                self.assertTrue(qualification.issubset(full_ids))

    def test_cli_event_wiring_executes_the_event_selected_suite(self):
        inventory = discover_tests(ROOT)
        runtime_version = f"{sys.version_info.major}.{sys.version_info.minor}"
        self.assertIn(runtime_version, CI_PYTHON_VERSIONS)

        for event, lane in (
            ("push", "release"),
            (RELEASE_CANDIDATE_EVENT, ALL_LANE),
        ):
            with self.subTest(event=event, lane=lane):
                expected = inventory.ids_for(lane, ci_event=event)
                observed: list[tuple[str, ...]] = []

                def record_suite(suite: unittest.TestSuite):
                    selected = tuple(
                        case.id() for case in flatten_suite(suite)
                    )
                    observed.append(selected)
                    result = mock.Mock()
                    result.wasSuccessful.return_value = True
                    result.testsRun = len(selected)
                    return result

                stderr = io.StringIO()
                with mock.patch(
                    "tools.test_lanes.unittest.TextTestRunner"
                ) as runner:
                    runner.return_value.run.side_effect = record_suite
                    with mock.patch("sys.stderr", stderr):
                        exit_code = lane_main(
                            [
                                "--repo",
                                str(ROOT),
                                "--lane",
                                lane,
                                "--ci-event",
                                event,
                                "--expected-python",
                                runtime_version,
                            ]
                        )

                self.assertEqual(exit_code, 0)
                self.assertEqual(observed, [expected])
                self.assertEqual(
                    stderr.getvalue(),
                    f"test lane: {lane} ({len(expected)} tests)\n",
                )

    def test_ci_test_allocation_fails_closed(self):
        plan = discover_tests(ROOT).plan
        invalid_groups = (
            (
                "missing",
                DETERMINISTIC_PERFORMANCE_TEST_IDS,
                MANUAL_TIMING_QUALIFICATION_TEST_IDS[:1],
            ),
            (
                "extra",
                DETERMINISTIC_PERFORMANCE_TEST_IDS,
                (*MANUAL_TIMING_QUALIFICATION_TEST_IDS, "test_missing.Case.test_x"),
            ),
            (
                "duplicate",
                DETERMINISTIC_PERFORMANCE_TEST_IDS,
                (
                    MANUAL_TIMING_QUALIFICATION_TEST_IDS[0],
                    MANUAL_TIMING_QUALIFICATION_TEST_IDS[0],
                ),
            ),
            (
                "overlap",
                DETERMINISTIC_PERFORMANCE_TEST_IDS,
                (
                    DETERMINISTIC_PERFORMANCE_TEST_IDS[0],
                    *MANUAL_TIMING_QUALIFICATION_TEST_IDS,
                ),
            ),
            (
                "renamed",
                (DETERMINISTIC_PERFORMANCE_TEST_IDS[0] + "_renamed",),
                MANUAL_TIMING_QUALIFICATION_TEST_IDS,
            ),
        )
        for label, deterministic, qualification in invalid_groups:
            with self.subTest(label=label):
                assert_lane_error(
                    self,
                    "ci_test_allocation_invalid",
                    lambda: validate_ci_test_allocation(
                        plan,
                        deterministic_ids=deterministic,
                        qualification_ids=qualification,
                    ),
                )

    def test_each_lane_is_an_ordered_disjoint_subsequence(self):
        inventory = discover_tests(ROOT)
        all_ids = inventory.plan.test_ids
        owners = dict(inventory.plan.module_owners)
        observed: set[str] = set()

        for lane in BASE_LANES:
            expected = tuple(
                test_id
                for test_id, module in zip(
                    inventory.plan.test_ids,
                    inventory.plan.test_modules,
                    strict=True,
                )
                if owners[module] == lane
            )
            selected = inventory.plan.ids_for(lane)
            selected_suite = tuple(
                case.id() for case in flatten_suite(inventory.suite_for(lane))
            )
            self.assertEqual(selected, expected)
            self.assertEqual(selected_suite, expected)
            self.assertTrue(observed.isdisjoint(selected))
            observed.update(selected)

        self.assertEqual(observed, set(all_ids))
        self.assertEqual(
            tuple(case.id() for case in flatten_suite(inventory.suite_for("all"))),
            all_ids,
        )

    def test_manifest_rejects_unassigned_missing_and_duplicate_modules(self):
        base_manifest = {
            "fast": ("test_a",),
            "integration": ("test_b",),
            "release": ("test_c",),
        }
        assert_lane_error(
            self,
            "test_module_unassigned",
            lambda: build_lane_plan(
                (
                    "test_a.Case.test_one",
                    "test_b.Case.test_one",
                    "test_c.Case.test_one",
                    "test_new.Case.test_one",
                ),
                ("test_a", "test_b", "test_c", "test_new"),
                lane_modules=base_manifest,
            ),
        )
        assert_lane_error(
            self,
            "test_module_missing",
            lambda: build_lane_plan(
                ("test_a.Case.test_one", "test_b.Case.test_one"),
                ("test_a", "test_b"),
                lane_modules=base_manifest,
            ),
        )
        duplicate_manifest = {
            "fast": ("test_a",),
            "integration": ("test_a", "test_b"),
            "release": ("test_c",),
        }
        assert_lane_error(
            self,
            "test_module_duplicate",
            lambda: build_lane_plan(
                (
                    "test_a.Case.test_one",
                    "test_b.Case.test_one",
                    "test_c.Case.test_one",
                ),
                ("test_a", "test_b", "test_c"),
                lane_modules=duplicate_manifest,
            ),
        )

    def test_manifest_rejects_invalid_order_ids_and_module_identity(self):
        unsorted_manifest = {
            "fast": ("test_z", "test_a"),
            "integration": ("test_b",),
            "release": ("test_c",),
        }
        assert_lane_error(
            self,
            "test_lane_manifest_invalid",
            lambda: build_lane_plan(
                (
                    "test_z.Case.test_one",
                    "test_a.Case.test_one",
                    "test_b.Case.test_one",
                    "test_c.Case.test_one",
                ),
                ("test_z", "test_a", "test_b", "test_c"),
                lane_modules=unsorted_manifest,
            ),
        )
        manifest = {
            "fast": ("test_a",),
            "integration": ("test_b",),
            "release": ("test_c",),
        }
        assert_lane_error(
            self,
            "test_id_duplicate",
            lambda: build_lane_plan(
                (
                    "test_a.Case.test_one",
                    "test_a.Case.test_one",
                    "test_b.Case.test_one",
                    "test_c.Case.test_one",
                ),
                ("test_a", "test_a", "test_b", "test_c"),
                lane_modules=manifest,
            ),
        )
        assert_lane_error(
            self,
            "test_discovery_invalid",
            lambda: build_lane_plan(
                (
                    "test_wrong.Case.test_one",
                    "test_b.Case.test_one",
                    "test_c.Case.test_one",
                ),
                ("test_a", "test_b", "test_c"),
                lane_modules=manifest,
            ),
        )
        malformed_manifest = {
            "fast": ("test_a", 7),
            "integration": ("test_b",),
            "release": ("test_c",),
        }
        assert_lane_error(
            self,
            "test_lane_manifest_invalid",
            lambda: build_lane_plan(
                (
                    "test_a.Case.test_one",
                    "test_b.Case.test_one",
                    "test_c.Case.test_one",
                ),
                ("test_a", "test_b", "test_c"),
                lane_modules=malformed_manifest,
            ),
        )

    def test_loader_error_fails_before_partition_selection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_broken_lane_fixture.py").write_text(
                "def invalid syntax\n",
                encoding="utf-8",
            )

            assert_lane_error(
                self,
                "test_discovery_failed",
                lambda: discover_tests(root, _allow_test_root=True),
            )

    def test_ci_policy_has_exact_event_python_and_lane_matrix(self):
        validate_ci_policy()
        self.assertEqual(
            ci_matrix("pull_request"),
            {
                "include": [
                    {"lane": "fast", "python-version": "3.12"},
                    {"lane": "integration", "python-version": "3.12"},
                    {"lane": "release", "python-version": "3.12"},
                    {"lane": "fast", "python-version": "3.14"},
                ]
            },
        )
        self.assertEqual(
            ci_matrix("push"),
            {
                "include": [
                    {"lane": lane, "python-version": version}
                    for version in CI_PYTHON_VERSIONS
                    for lane in BASE_LANES
                ]
            },
        )
        self.assertEqual(
            ci_matrix(RELEASE_CANDIDATE_EVENT),
            {
                "include": [
                    {"lane": "all", "python-version": version}
                    for version in CI_PYTHON_VERSIONS
                ]
            },
        )
        self.assertEqual(tuple(CI_POLICY), ("pull_request", "push", "workflow_dispatch"))

    def test_initial_platform_selection_preserves_the_exhaustive_partition(self):
        inventory = discover_tests(ROOT)
        self.assertEqual(
            PLATFORM_SMOKE_MODULES,
            (
                "test_async_backup_mcp_process", "test_async_backup_opportunity",
                "test_async_backup_process", "test_async_backup_runtime", "test_async_backup_service",
                "test_cli_help", "test_os_artifact_operations",
                "test_os_runner_preparation",
                "test_os_runner_process", "test_os_runner_process_failures",
                "test_runner_native_candidate",
                "test_setup_state_separation", "test_state_resolver",
                "test_state_separation",
                "test_state_transition_primitives", "test_review_handoff",
                "test_review_handoff_preparation", "test_review_workspace",
                "test_task_preapproval", "test_task_validation",
            ),
        )
        expected = tuple(
            test_id
            for test_id, module in zip(
                inventory.plan.test_ids, inventory.plan.test_modules, strict=True
            )
            if module in PLATFORM_SMOKE_MODULES
        )
        self.assertTrue(expected)
        self.assertEqual(
            tuple(case.id() for case in flatten_suite(
                platform_smoke_suite(inventory, runtime_platform="win32")
            )),
            expected,
        )
        self.assertEqual(inventory.plan.ids_for(ALL_LANE), standard_discovery_ids())
        with mock.patch("tools.test_lanes.PLATFORM_SMOKE_MODULES", ("test_missing",)):
            assert_lane_error(
                self, "platform_smoke_invalid", lambda: platform_smoke_suite(inventory)
            )

    def test_platform_selection_reuses_exact_existing_cases(self):
        inventory = discover_tests(ROOT)
        self.assertEqual(PLATFORM_ORDINARY_HOSTS, ("linux", "darwin"))
        self.assertEqual(PLATFORM_RUNNER_GATE_HOSTS, ("linux", "darwin"))
        self.assertEqual(PLATFORM_RUNNER_GATE_MODULE, "test_os_runner_gate")
        self.assertEqual(
            PLATFORM_RUNNER_GATE_TEST_IDS,
            (
                "test_m242_runner_service.VerificationRunnerServiceTests."
                "test_false_process_proof_is_pending_then_restart_cleanup_allows_next_generation",
                "test_m243c_runner_gate.M243CRunnerGateTests."
                "test_posix_pending_cleanup_only_and_stale_target_refuse_completion",
            ),
        )
        self.assertTrue(PLATFORM_ORDINARY_TEST_IDS)
        self.assertIn(
            "test_m224_package_forward.M224PackageForwardTests."
            "test_qualified_old_executables_refuse_real_setup_retirement_barrier",
            PLATFORM_ORDINARY_TEST_IDS,
        )
        folder_cases = {
            "test_task_work_folders.WorkFolderBoundaryTests."
            "test_parent_substitution_at_mkdir_cannot_redirect_creation",
            "test_task_work_folders.WorkFolderBoundaryTests."
            "test_posix_work_root_stays_bound_to_the_pinned_project",
        }
        for platform in ("win32", "linux", "darwin"):
            with self.subTest(platform=platform):
                expected = tuple(
                    test_id
                    for test_id, module in zip(
                        inventory.plan.test_ids, inventory.plan.test_modules, strict=True
                    )
                    if module in PLATFORM_SMOKE_MODULES or (
                        platform in PLATFORM_ORDINARY_HOSTS
                        and test_id in PLATFORM_ORDINARY_TEST_IDS
                    ) or (
                        platform in PLATFORM_RUNNER_GATE_HOSTS
                        and (
                            module == PLATFORM_RUNNER_GATE_MODULE
                            or test_id in PLATFORM_RUNNER_GATE_TEST_IDS
                        )
                    )
                )
                selected = tuple(case.id() for case in flatten_suite(
                    platform_smoke_suite(inventory, runtime_platform=platform)
                ))
                self.assertEqual(selected, expected)
                self.assertEqual(
                    folder_cases.intersection(selected),
                    folder_cases if platform in ("linux", "darwin") else set(),
                )
        with mock.patch("tools.test_lanes.PLATFORM_ORDINARY_TEST_IDS", ("missing.test",)):
            assert_lane_error(
                self, "platform_smoke_invalid", lambda: platform_smoke_suite(inventory)
            )
        with mock.patch("tools.test_lanes.PLATFORM_RUNNER_GATE_MODULE", "test_missing"):
            assert_lane_error(
                self, "platform_smoke_invalid", lambda: platform_smoke_suite(inventory)
            )
        with mock.patch("tools.test_lanes.PLATFORM_RUNNER_GATE_TEST_IDS", ("missing.test",)):
            assert_lane_error(
                self, "platform_smoke_invalid", lambda: platform_smoke_suite(inventory)
            )
        self.assertEqual(inventory.plan.ids_for(ALL_LANE), standard_discovery_ids())

    def test_handoff_portable_and_windows_transport_allocation(self):
        inventory = discover_tests(ROOT)
        portable = {
            case.id() for case in inventory.cases
            if case.__class__.__module__ in {"test_review_handoff", "test_review_handoff_preparation", "test_review_workspace"}
        }
        windows = {
            case.id() for case in inventory.cases
            if case.__class__.__module__ == "test_review_handoff_windows"
        }
        self.assertTrue(portable)
        self.assertEqual(len(windows), 4)
        self.assertTrue((portable | windows).issubset(inventory.plan.ids_for("fast")))
        for platform in ("linux", "darwin"):
            selected = {
                case.id() for case in flatten_suite(
                    platform_smoke_suite(inventory, runtime_platform=platform)
                )
            }
            self.assertTrue(portable.issubset(selected))
            self.assertTrue(windows.isdisjoint(selected))

    def test_platform_cli_runs_selected_suite_and_rejects_applicable_skips(self):
        inventory = discover_tests(ROOT)
        for platform in ("win32", "linux", "darwin"):
            selected = flatten_suite(
                platform_smoke_suite(inventory, runtime_platform=platform)
            )
            expected = tuple(case.id() for case in selected)
            for skipped in (False, True):
                with self.subTest(platform=platform, skipped=skipped):
                    result = unittest.TestResult()
                    result.testsRun = len(expected)
                    if skipped:
                        result.addSkip(selected[0], "injected native requirement")
                    self.assertTrue(result.wasSuccessful())
                    stderr = io.StringIO()
                    with (
                        mock.patch("tools.test_lanes.discover_tests", return_value=inventory),
                        mock.patch("tools.test_lanes.unittest.TextTestRunner") as runner,
                        mock.patch("sys.platform", platform),
                        mock.patch("sys.stderr", stderr),
                    ):
                        runner.return_value.run.return_value = result
                        exit_code = lane_main(["--platform-smoke"])
                    runner.return_value.run.assert_called_once()
                    self.assertEqual(
                        tuple(case.id() for case in flatten_suite(
                            runner.return_value.run.call_args.args[0]
                        )),
                        expected,
                    )
                    rejected = skipped and platform in ("linux", "darwin")
                    self.assertEqual(exit_code, 2 if rejected else 0)
                    self.assertEqual(
                        stderr.getvalue(),
                        f"platform checks ({len(expected)} tests; not release qualification)\n"
                        + ("test lanes: ERROR (platform_smoke_skipped)\n" if rejected else ""),
                    )

    def test_windows_base_and_all_lanes_allow_os_inapplicable_skips(self):
        inventory = discover_tests(ROOT)
        posix_case = next(
            case for case in inventory.cases
            if case.__class__.__module__ == PLATFORM_RUNNER_GATE_MODULE
        )
        for lane in ("integration", ALL_LANE):
            with self.subTest(lane=lane):
                selected_ids = inventory.ids_for(lane)
                self.assertIn(posix_case.id(), selected_ids)
                result = unittest.TestResult()
                result.testsRun = len(selected_ids)
                result.addSkip(posix_case, "requires the actual public POSIX Runner")
                self.assertTrue(result.wasSuccessful())
                stderr = io.StringIO()
                with (
                    mock.patch("tools.test_lanes.discover_tests", return_value=inventory),
                    mock.patch("tools.test_lanes.unittest.TextTestRunner") as runner,
                    mock.patch("sys.platform", "win32"),
                    mock.patch("sys.stderr", stderr),
                ):
                    runner.return_value.run.return_value = result
                    self.assertEqual(lane_main(["--lane", lane]), 0)
                self.assertEqual(
                    stderr.getvalue(), f"test lane: {lane} ({len(selected_ids)} tests)\n",
                )

    def test_r3_platform_selection(self):
        inventory = discover_tests(ROOT)
        modules = {
            "test_os_runner_process", "test_os_runner_process_failures",
            "test_runner_native_candidate",
        }
        checks = {
            "test_test_lanes.TestLanePolicyTests.test_r3_platform_selection",
            "test_test_lanes.TestLanePolicyTests.test_r3_platform_outcomes",
            "test_test_lanes.TestLanePolicyTests.test_r3_platform_cli",
            "test_release_contract.ReleaseContractCheckerTests.test_r3_dispatch_isolated",
            "test_release_contract.ReleaseContractCheckerTests.test_ci_initial_platform_and_full_candidate_boundaries_fail_closed",
            "test_release_contract.ReleaseContractCheckerTests.test_ci_policy_wiring_event_and_candidate_drift_fail",
            "test_release_contract.ReleaseContractCheckerTests.test_manual_shard_comparison_keeps_matrix_history_reports_and_candidate_isolation",
            "test_skill_self_containment.SkillSelfContainmentTests.test_ci_uses_the_shared_release_checker_and_keeps_runtime_smokes",
        }
        expected = tuple(
            name for name in inventory.plan.test_ids
            if name.partition(".")[0] in modules or name in checks
        )
        self.assertTrue(checks.issubset(expected))
        self.assertEqual(len(expected), 50 + len(checks))
        self.assertEqual(test_lanes.R3_PLATFORM_TEST_IDS, expected)
        suite = test_lanes.r3_platform_suite(inventory)
        self.assertEqual(tuple(case.id() for case in flatten_suite(suite)), expected)
        for missing in sorted(checks):
            with self.subTest(missing=missing):
                cases = tuple(case for case in inventory.cases if case.id() != missing)
                incomplete = replace(inventory, cases=cases)
                assert_lane_error(
                    self, "r3_platform_invalid",
                    lambda: test_lanes.r3_platform_suite(incomplete),
                )
        for invalid in ((), expected + expected[:1], expected + ("missing.Case.test_x",)):
            with mock.patch.object(test_lanes, "R3_PLATFORM_TEST_IDS", invalid):
                assert_lane_error(
                    self, "r3_platform_invalid",
                    lambda: test_lanes.r3_platform_suite(inventory),
                )

    def test_r3_platform_outcomes(self):
        class Fixture(unittest.TestCase):
            def test_ok(self):
                pass

            def test_failure(self):
                self.fail()

            def test_skip(self):
                self.skipTest("skipped")

            def test_partial_skip(self):
                with self.subTest():
                    self.skipTest("skipped")

            @unittest.expectedFailure
            def test_expected_failure(self):
                self.fail()

            def test_interrupt(self):
                raise KeyboardInterrupt

        def run(case):
            return test_lanes._run_r3_platform(unittest.TestSuite([case]))

        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            self.assertEqual(run(Fixture("test_failure")), 1)
            for name in ("test_skip", "test_partial_skip", "test_expected_failure"):
                assert_lane_error(self, "r3_platform_incomplete", lambda: run(Fixture(name)))
            omitted = Fixture("test_ok")
            with mock.patch.object(omitted, "run"):
                assert_lane_error(self, "r3_platform_incomplete", lambda: run(omitted))
            with self.assertRaises(KeyboardInterrupt):
                run(Fixture("test_interrupt"))
            self.assertEqual(output.getvalue(), "")
            passed = Fixture("test_ok")
            self.assertEqual(run(passed), 0)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertEqual(json.loads(output.getvalue()), {"r3_platform_passed": [passed.id()]})

    def test_r3_platform_cli(self):
        with (
            mock.patch.object(test_lanes, "discover_tests") as discover,
            mock.patch.object(test_lanes, "r3_platform_suite") as select,
            mock.patch.object(test_lanes, "_run_r3_platform", return_value=0) as run,
            redirect_stderr(io.StringIO()) as errors,
        ):
            with self.assertRaises(SystemExit) as caught:
                lane_main(["--r3-platform", "--platform-smoke"])
            self.assertEqual(caught.exception.code, 2)
            self.assertEqual(lane_main([
                "--r3-platform", "--ci-event", "push", "--expected-python", "3.12",
            ]), 2)
            self.assertIn("test_lane_arguments_invalid", errors.getvalue())
            for host, version in (("win32", (3, 12)), ("linux", (3, 14))):
                with (
                    mock.patch.object(sys, "platform", host),
                    mock.patch.object(sys, "version_info", version),
                    redirect_stderr(io.StringIO()) as error,
                ):
                    self.assertEqual(lane_main(["--r3-platform"]), 2)
                    self.assertIn("r3_platform_host_invalid", error.getvalue())
            discover.assert_not_called()
            run.assert_not_called()
            for host in ("linux", "darwin"):
                with mock.patch.object(sys, "platform", host), mock.patch.object(sys, "version_info", (3, 12, 1)):
                    self.assertEqual(lane_main(["--r3-platform"]), 0)
            self.assertEqual(discover.call_args_list, [mock.call(ROOT)] * 2)
            self.assertEqual(select.call_args_list, [mock.call(discover.return_value)] * 2)
            self.assertEqual(run.call_args_list, [mock.call(select.return_value)] * 2)

    def test_initial_platform_mode_rejects_mixed_event_options_before_discovery(self):
        with (
            mock.patch("tools.test_lanes.discover_tests") as discovery,
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(
                lane_main([
                    "--platform-smoke", "--ci-event", "push",
                    "--expected-python", "3.12",
                ]),
                2,
            )
            discovery.assert_not_called()

    def test_ci_selection_rejects_unknown_rows_and_runtime_mismatch(self):
        validate_ci_selection(
            event="pull_request",
            expected_python="3.12",
            lane="integration",
            runtime_version=(3, 12),
        )
        assert_lane_error(
            self,
            "ci_selection_invalid",
            lambda: validate_ci_selection(
                event="pull_request",
                expected_python="3.14",
                lane="release",
                runtime_version=(3, 14),
            ),
        )
        assert_lane_error(
            self,
            "ci_runtime_mismatch",
            lambda: validate_ci_selection(
                event="workflow_dispatch",
                expected_python="3.12",
                lane="all",
                runtime_version=(3, 14),
            ),
        )
        assert_lane_error(
            self,
            "ci_event_invalid",
            lambda: ci_matrix("schedule"),
        )

    def test_matrix_cli_is_compact_and_deterministic(self):
        command = [
            sys.executable,
            "-B",
            str(RUNNER),
            "--repo",
            str(ROOT),
            "--matrix-event",
            "workflow_dispatch",
        ]
        first = subprocess.run(
            command,
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        second = subprocess.run(
            command,
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stderr, "")
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first.stdout.count("\n"), 1)
        self.assertEqual(json.loads(first.stdout), ci_matrix("workflow_dispatch"))

    def test_invalid_cli_option_combination_fails_before_discovery(self):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(RUNNER),
                "--repo",
                str(ROOT / "missing-repository"),
                "--check",
                "--ci-event",
                "push",
                "--expected-python",
                "3.12",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr,
            "test lanes: ERROR (test_lane_arguments_invalid)\n",
        )

        with tempfile.TemporaryDirectory() as temporary:
            foreign_root = Path(temporary)
            foreign_tests = foreign_root / "tests"
            foreign_tests.mkdir()
            sentinel = foreign_root / "imported.txt"
            (foreign_tests / "test_foreign_side_effect.py").write_text(
                "from pathlib import Path\n"
                f"Path({str(sentinel)!r}).write_text('imported')\n",
                encoding="utf-8",
            )

            foreign = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(RUNNER),
                    "--repo",
                    str(foreign_root),
                    "--check",
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(foreign.returncode, 2)
            self.assertEqual(foreign.stdout, "")
            self.assertEqual(
                foreign.stderr,
                "test lanes: ERROR (test_repository_mismatch)\n",
            )
            self.assertFalse(sentinel.exists())

    def test_manifest_contains_only_sorted_owned_test_modules(self):
        self.assertEqual(tuple(LANE_MODULES), BASE_LANES)
        all_modules = [
            module for lane in BASE_LANES for module in LANE_MODULES[lane]
        ]
        self.assertEqual(len(all_modules), len(set(all_modules)))
        for lane in BASE_LANES:
            self.assertEqual(LANE_MODULES[lane], tuple(sorted(LANE_MODULES[lane])))

if __name__ == "__main__":
    unittest.main()
