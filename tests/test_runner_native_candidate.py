"""Candidate process policies against both adapters and the current native host."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import test_m242_runner_process as windows_fixture
from tests import test_os_runner_process_failures as posix_fixture
from tests import test_runner_procedure_input as inputs
from tests.test_os_runner_preparation import ATTEMPT_ID, _attempt
from task_governance_tool import (
    _verification_runner_process_posix as posix,
    _verification_runner_process_win32 as windows,
    _verification_runner_win32 as native,
    runner_execution as execution,
    verification_runner_lifecycle as lifecycle,
    verification_runner_process as process,
    verification_runner_runtime as runtime,
)
from task_governance_tool.verification_runner import (
    RUNNER_CANDIDATE_POLICY_DIGEST as WINDOWS,
    RUNNER_CANDIDATE_POSIX_POLICY_DIGEST as POSIX,
    RUNNER_MAX_OUTPUT_BYTES,
)


SECOND = 1_000_000_000


def _step(ordinal=1, argv=()):
    return process.RunnerProcessStepV2(
        ordinal, f"step-{ordinal}", "script", "checks/run.py", tuple(argv),
        ".", 256, 4, RUNNER_MAX_OUTPUT_BYTES,
    )


def _drive(request, *, guard=lambda: nullcontext()):
    sequence = process.iter_process_request(request)
    ordinals = []
    with process._bind_deployment_launch_guard(guard):
        while True:
            try:
                ordinals.append(next(sequence))
            except StopIteration as done:
                return ordinals, done.value


def _limits_argv(request, windows_directory, size):
    # Compute the filler after quoting the fixed bootstrap, paths and literals.
    first = ("",) * 128 + ('"abc', 'trailing \\', '😀')
    line = windows._prepare_step(request, _step(argv=first), windows_directory).command_line
    remainder = size - len(line.encode("utf-16-le")) // 2
    count = (remainder + 4096) // 4097
    width, extra = divmod(remainder - count, count)
    return first + tuple("a" * (width + (i < extra)) for i in range(count))


class NativeArgumentTests(unittest.TestCase):
    def test_only_candidate_policy_takes_literal_steps_without_time_overrides(self):
        legacy = posix_fixture._request()
        selected = replace(legacy, steps=(_step(argv=("",) * 128),), runner_policy_digest=POSIX)
        with self.assertRaises(process.RunnerProcessError):
            replace(legacy, steps=selected.steps)
        with self.assertRaises(process.RunnerProcessError):
            replace(selected, steps=legacy.steps)
        with self.assertRaises(process.RunnerProcessError):
            replace(legacy.steps[0], argv=("",) * 65)
        with self.assertRaises(TypeError):
            replace(selected.steps[0], timeout_seconds=10)
        with self.assertRaises(process.RunnerProcessError):
            process.run_process_request(selected)
        with self.assertRaises(process.RunnerProcessError):
            process.iter_process_request(legacy)
        for literal in ("x" * 4097, "a\x00", "\ud802"):
            with self.assertRaises(process.RunnerProcessError):
                _step(argv=(literal,))

    def test_windows_final_utf16_bound_including_paths_and_empty_quoted_args(self):
        with tempfile.TemporaryDirectory() as root:
            layout = windows_fixture._make_layout(Path(root).resolve())
            request = replace(windows_fixture._request(layout), steps=(_step(),),
                              runner_policy_digest=WINDOWS)
            for size in (24575, 24576, 24577):
                args = _limits_argv(request, layout.windows, size)
                current = replace(request, steps=(_step(), _step(2, args)))
                if size <= 24576:
                    prepared = windows_fixture._admit(current, layout).steps[1]
                    self.assertEqual(prepared.raw_argv[-len(args):], args)
                    self.assertEqual(len(prepared.command_line.encode("utf-16-le")) // 2, size)
                else:
                    with (patch.object(native, "verified_windows_directory", return_value=layout.windows),
                          patch.object(native, "create_job") as create):
                        with self.assertRaises(StopIteration) as done:
                            next(windows.iter_process_request(current))
                        self.assertEqual(done.exception.value.reason, "process_setup_failed")
                        create.assert_not_called()

    def test_posix_final_bytes_and_pointer_slots_include_empty_args_and_environment(self):
        request = posix_fixture._request()
        step = _step(argv=("",) * 2000 + ("漢", "quoted string", "\\"))
        with patch.object(posix, "inspect_physical_directory"), patch.object(posix, "inspect_physical_file"):
            argv, _ = posix._prepare_step(request, step)
        self.assertEqual(argv[8], "1800")
        self.assertEqual(argv[-len(step.argv):], step.argv)
        values = (*argv, *(f"{k}={v}" for k, v in request.clean_environment))
        size = len(values) * struct.calcsize("P") + len(os.fsencode("\x00".join(values))) + 1
        for platform in ("linux", "darwin"):
            exact = size + (len(os.fsencode(argv[0])) + 1 if platform == "linux" else 0)
            for delta in (-1, 0, 1):
                with (self.subTest(platform=platform, delta=delta),
                      patch.object(sys, "platform", platform),
                      patch.object(os, "sysconf", return_value=exact + delta, create=True),
                      self.assertRaises(process.RunnerProcessError) if delta < 0 else nullcontext()):
                    posix._check_exec_capacity(argv, request.clean_environment)

    def test_native_child_receives_ordered_literals_and_fixed_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            paths, tree = _attempt(Path(temp).resolve())
            try:
                policy = WINDOWS if sys.platform == "win32" else POSIX
                request = process.RunnerProcessRequestV1(
                    1, ATTEMPT_ID, runtime.observe_fixed_package_runtime(tree.target, tree.scratch),
                    tree.target, tree.scratch, process.build_clean_environment(tree.scratch),
                    (_step(),), process.RunnerCancelSignal(), policy,
                )
                script = tree.target / "checks" / "run.py"
                script.parent.mkdir()
                script.touch()
                args = [(str(n), 'a "b"', "😀", "x\\") + ("",) * (n - 4) for n in (64, 65, 128, 2048)]
                if policy == WINDOWS:
                    args.append(_limits_argv(request, Path(dict(request.clean_environment)["SystemRoot"]), 24576))
                script.write_text(
                    f"import sys\nassert tuple(sys.argv[1:]) in {args!r}\n"
                    "if sys.platform != 'win32':\n"
                    "    import resource\n"
                    "    assert resource.getrlimit(resource.RLIMIT_CPU) == (1800, 1801)\n",
                    encoding="utf-8",
                )
                steps = tuple(_step(i, row) for i, row in enumerate(args, 1))
                ordinals, result = _drive(replace(request, steps=steps))
                self.assertEqual((result.outcome, result.reason), ("pass", None), result)
                self.assertEqual(ordinals, list(range(1, len(steps) + 1)))
                self.assertTrue(all(item.runner_policy_digest == policy for item in result.steps))
                self.assertTrue(result.process_zero and result.handles_closed and result.raw_output_discarded)
                self.assertIsNotNone(result.cpu_time_ms)
                self.assertEqual(result.peak_job_memory_bytes is None, policy == POSIX)
                for size in (65535, 65536, 65537):
                    draft = inputs.sized_draft(size)
                    if size == 65537:
                        with self.assertRaises(inputs.TaskValidationError):
                            inputs.resolve_input(inputs.inline(draft))
                        continue
                    step = inputs.resolve_input(inputs.inline(draft)).steps[0]
                    (tree.target / step.entrypoint).write_text(
                        f"import sys\nassert tuple(sys.argv[1:]) == {step.argv!r}\n", encoding="utf-8",
                    )
                    checked = process.RunnerProcessStepV2(
                        step.ordinal, step.step_id, step.mode, step.entrypoint, step.argv, step.cwd,
                        step.memory_mib, step.process_limit, step.output_byte_limit,
                    )
                    ordinals, result = _drive(replace(request, steps=(checked,)))
                    expected = ([], "blocked_prelaunch") if policy == WINDOWS else ([1], "pass")
                    self.assertEqual((ordinals, result.outcome), expected, result)
            finally:
                self.assertEqual(lifecycle.cleanup_attempt_tree(paths, ATTEMPT_ID).state, "absent")

    def test_posix_overflow_in_later_step_blocks_request_before_first_creation(self):
        with tempfile.TemporaryDirectory() as temp:
            request = replace(
                posix_fixture._request(root=Path(temp).resolve()),
                runner_policy_digest=POSIX, steps=(_step(), _step(2, ("",) * 4096)),
            )
            for platform in ("linux", "darwin"):
                with (
                    self.subTest(platform=platform),
                    patch.object(sys, "platform", platform),
                    patch.object(posix, "os", SimpleNamespace(
                        name="posix", sysconf=Mock(return_value=16_384), fsencode=os.fsencode,
                    )),
                    patch.object(posix, "inspect_physical_file"),
                    patch.object(posix, "inspect_physical_directory"),
                    patch.object(posix, "prepare_clean_environment", return_value=request.clean_environment),
                    patch.object(posix.subprocess, "Popen") as create,
                ):
                    ordinals, result = _drive(request)
                    self.assertEqual((ordinals, result.reason), ([], "process_setup_failed"))
                    self.assertEqual(posix.os.sysconf.call_count, 2)
                    create.assert_not_called()


class _Clock:
    now = 0
    grants = 0

    @contextmanager
    def grant(self):
        self.grants += 1
        self.now += 3000 * SECOND  # Authorization is outside the execution interval.
        yield


@contextmanager
def _windows_resources(request, clock, intervals, *, cleanup, cpu, exit_code):
    prepared = tuple(
        windows._AdmittedStep(step, (), "", request.materialized_root, request.materialized_root, ())
        for step in request.steps
    )
    admission = windows._AdmittedRequest(request, "", (), prepared)
    accounting = native.JobAccounting(cpu * 10_000_000, 128, 1, 0)
    job, child, drain = Mock(), Mock(), Mock()
    drain.failed.is_set.return_value = drain.overflow.is_set.return_value = False
    child.wait.return_value = True
    child.poll.return_value = exit_code
    job.limit_violation_reason.side_effect = lambda observed: native.NativeJob.limit_violation_reason(job, observed)

    def create_job(limits):
        job.limits = limits
        return job

    def create_suspended(*, launch_guard, **kwargs):
        with launch_guard():
            return child

    def observe():
        clock.now += next(intervals)
        return accounting

    def retire(**kwargs):
        clock.now += 3000 * SECOND  # Neither proof nor cleanup time consumes a later step.
        if not cleanup:
            raise native.RunnerWin32Error("job_state_unproved")
        return accounting

    job.accounting.side_effect = observe
    job.wait_for_zero.side_effect = retire
    with (
        patch.object(windows, "_admit_request", return_value=admission),
        patch.object(native, "create_job", side_effect=create_job) as created,
        patch.object(native, "create_stdio_pipes"),
        patch.object(native, "create_suspended_child", side_effect=create_suspended),
        patch.object(windows, "_DiscardingDrain", return_value=drain),
    ):
        yield SimpleNamespace(started=child.resume_once, root=child.wait,
                              tree=job.accounting, retire=job.wait_for_zero)
        for call in created.call_args_list:
            assert call.args[0].cpu_seconds == 1800 and call.args[0].timeout_seconds is None


@contextmanager
def _posix_resources(request, clock, intervals, *, cleanup, cpu, exit_code):
    def observe(_):
        clock.now += next(intervals)
        return True

    def retire(*args):
        clock.now += 3000 * SECOND
        return cleanup

    with (
        patch.object(posix, "_admit_request"),
        posix_fixture._step_resources(request, cpu=cpu * 1000, returncode=exit_code) as resources,
        patch.object(posix, "_group_absent", side_effect=observe),
        patch.object(posix.signal, "SIGXCPU", 24, create=True),
    ):
        resources.retire.side_effect = retire
        yield SimpleNamespace(started=resources.create, root=posix._poll_root, tree=posix._group_absent,
                              retire=resources.retire)


@contextmanager
def creation_request(policy, *, cleanup=True, cpu=0, exit_code=0):
    request = replace(posix_fixture._request(), runner_policy_digest=policy, steps=(_step(), _step(2)))
    simulate = _windows_resources if policy == WINDOWS else _posix_resources
    with (
        patch.object(sys, "platform", "win32" if policy == WINDOWS else "linux"),
        simulate(request, _Clock(), iter((0, 0)), cleanup=cleanup, cpu=cpu, exit_code=exit_code),
    ):
        yield request


@contextmanager
def deployment_target():
    """Use real manifest and core identities without a project database or Git checkout."""
    from tests.test_m242_runner_runtime import _write_minimal_manifest
    from task_governance_tool import review_handoff_git_inputs as git_inputs
    from task_governance_tool import verification_runner_service as service

    with (
        tempfile.TemporaryDirectory() as temp,
        patch.object(service, "_observe_runner_git_inputs"),
        patch.object(git_inputs, "observe_worktree_ignore_rules", return_value=git_inputs.WorktreeIgnoreRules(())),
        patch.object(service, "_require_effective_grant"),
        patch.object(service, "_physical_basis_matches", return_value=True),
        patch.object(service, "_require_deployment_clear"),
        patch.object(service, "runner_plan_mutation_lock"),
        patch.object(service, "task_effect"),
    ):
        root = Path(temp).resolve()
        _write_minimal_manifest(root)
        yield SimpleNamespace(skill_root=root, project=SimpleNamespace(canonical_repo=root))


def _track_children(policy):
    # Windows enters the guard inside the native call. Count only returned children.
    create = native.create_suspended_child if policy == WINDOWS else posix.subprocess.Popen
    simulate = create.side_effect
    children = []

    def track(*args, **kwargs):
        child = simulate(*args, **kwargs) if simulate else create.return_value
        children.append(child)
        return child

    create.side_effect = track
    return children


class NativeCreationTests(unittest.TestCase):
    def _run(self, request, checks=None, *, confirm=lambda: None):
        facts = execution.ExecutionFacts(request.attempt_id)
        prepared = SimpleNamespace(authority=SimpleNamespace(ownership=None))
        with patch.object(execution, "require_current_attempt", side_effect=checks):
            result = execution.run_authorized_steps(
                request, None, prepared, None, lambda: nullcontext(confirm), facts,
            )
        facts.observe(result, len(request.steps))
        return result, facts

    def test_creation_reports_the_service_refusal_independently_of_native_accounting(self):
        from task_governance_tool import verification_runner_service as service

        deployment = Mock(skill_root=".", project=Mock(canonical_repo="."))
        def marker_error(observations):
            with (patch.object(service, "canonical_state_paths"),
                  patch.object(service, "path_lexically_exists", side_effect=observations),
                  self.assertRaises(process.RunnerProcessError) as refused):
                service._require_deployment_clear(deployment)
            return refused.exception

        cases = (
            (service.TaskEffectBusy(), "inspect_required_state", True),
            (service._service_error("target_stale", "stale"), "inspect_saved_target", False),
            (marker_error(service.StatePathError()), "inspect_required_state", True),
            (marker_error([False, True]), "inspect_required_state", False),
        )
        for policy in (WINDOWS, POSIX):
            for error, action, interrupted in cases:
                for final in (False, True):
                    with self.subTest(policy=policy, final=final, code=error.code), creation_request(policy) as request:
                        confirm = Mock(side_effect=error)
                        result, facts = self._run(request, None if final else error, confirm=confirm)
                        self.assertEqual(confirm.call_count, int(final))
                        self.assertEqual((result.reason, facts.launch), ("process_boundary_unproved", "no_launch"))
                        self.assertEqual((facts.obstruction.reason, facts.obstruction.next_action), (error.code, action))
                        self.assertEqual(facts.authorization_interrupted, interrupted)
                        self.assertTrue(result.process_zero and result.handles_closed)

    def test_refusal_precedes_native_setup_and_preserves_earlier_launch(self):
        for policy in (WINDOWS, POSIX):
            for prior in (0, 1):
                with self.subTest(policy=policy, prior=prior), creation_request(policy) as request:
                    setup = native.create_job if policy == WINDOWS else posix._prepare_step
                    if not prior:
                        setup.side_effect = process.RunnerProcessError("process_setup_failed")
                    result, facts = self._run(request, [None] * prior + [execution.ExecutionRightDenied()])
                    self.assertEqual(setup.call_count, prior)
                    self.assertEqual(facts.obstruction.reason, "authorization_unconfirmed")
                    self.assertFalse(facts.authorization_interrupted)
                    self.assertEqual(facts.launch, "launched" if prior else "no_launch")
                    self.assertEqual(result.reason, "process_boundary_unproved")
                    self.assertEqual(result.outcome, "process_error" if prior else "blocked_prelaunch")
                    self.assertEqual([s.launch_state for s in result.steps], ["launched", "no_launch"] if prior else [])
                    self.assertTrue(result.process_zero and result.handles_closed and result.raw_output_discarded)

    def test_deployment_change_during_authorization_prevents_creation(self):
        from task_governance_tool import verification_runner_service as service

        cases = [(name, prior) for name in ("core.py", "release-manifest.json") for prior in (0, 1)]
        cases.append((None, 2))  # Both steps must run with an unchanged deployment.
        for policy in (WINDOWS, POSIX):
            for name, prior in cases:
                with self.subTest(policy=policy, name=name, prior=prior), deployment_target() as target:
                    prepared, admission = Mock(), Mock()

                    def authorize(*args):
                        if name and len(children) == prior:
                            path = target.skill_root / name
                            path.write_bytes(path.read_bytes() + b"\n")

                    def fence():
                        return service._candidate_fence(target, prepared, admission, facts=facts)

                    with (
                        creation_request(policy) as request,
                        patch.object(execution, "require_current_attempt", side_effect=authorize) as check,
                    ):
                        children = _track_children(policy)
                        facts = execution.ExecutionFacts(request.attempt_id)
                        result = execution.run_authorized_steps(request, target, prepared, None, fence, facts)
                    self.assertEqual(len(children), prior)
                    self.assertEqual(check.call_count, prior + 1 if name else prior)
                    self.assertEqual(result.launch_state, "launched" if prior else "no_launch")
                    self.assertEqual([s.outcome for s in result.steps[:prior]], ["pass"] * prior)
                    if name:
                        self.assertEqual(result.reason, "process_boundary_unproved")
                    else:
                        self.assertEqual(result.outcome, "pass")
                    self.assertTrue(result.process_zero and result.handles_closed and result.raw_output_discarded)

    def test_cancellation_during_final_confirmation_prevents_creation(self):
        for policy in (WINDOWS, POSIX):
            for prior in (0, 1):
                with self.subTest(policy=policy, prior=prior), creation_request(policy) as request:
                    children = _track_children(policy)

                    def confirm():
                        if len(children) == prior:
                            request.cancel_signal.request()

                    result, facts = self._run(request, confirm=confirm)
                    self.assertTrue(request.cancel_signal.requested())
                    self.assertEqual(len(children), prior)
                    self.assertEqual(facts.obstruction.reason, "authorization_unconfirmed")
                    self.assertEqual(facts.launch, "launched" if prior else "no_launch")
                    self.assertEqual(result.reason, "process_boundary_unproved")
                    self.assertEqual([s.launch_state for s in result.steps], ["launched", "no_launch"] if prior else [])
                    self.assertTrue(result.process_zero and result.handles_closed and result.raw_output_discarded)

    def test_interruption_during_final_confirmation_preserves_only_prior_launches(self):
        for policy in (WINDOWS, POSIX):
            for prior in (0, 1):
                with self.subTest(policy=policy, prior=prior), creation_request(policy) as request:
                    confirm = Mock(side_effect=[None] * prior + [KeyboardInterrupt()])
                    result, facts = self._run(request, confirm=confirm)
                    self.assertEqual(confirm.call_count, prior + 1)
                    self.assertEqual(result.reason, "controller_interrupted")
                    self.assertTrue(facts.authorization_interrupted)
                    self.assertEqual(facts.obstruction.reason, "controller_interrupted")
                    self.assertEqual(result.launch_state, "launched" if prior else "no_launch")
                    self.assertEqual(facts.launch, result.launch_state)
                    self.assertEqual([s.outcome for s in result.steps], ["pass"] * prior)
                    self.assertIsNone(result.failed_step_ordinal)
                    self.assertTrue(result.process_zero and result.handles_closed and result.raw_output_discarded)
                    self.assertTrue(facts.stopped)

    def test_posix_interruption_before_and_after_receiving_child(self):
        for prior in (0, 1):
            with self.subTest(prior=prior), creation_request(POSIX) as request:
                create = posix.subprocess.Popen
                create.side_effect = [create.return_value] * prior + [KeyboardInterrupt()]
                result, facts = self._run(request)
                self.assertEqual((result.outcome, result.launch_state), ("cleanup_failed", "launched"))
                self.assertEqual(facts.launch, "launched" if prior else "unknown")
                self.assertIsNone(facts.stopped)
        with creation_request(POSIX) as request:
            posix.subprocess.Popen.side_effect = OSError()
            result, facts = self._run(request)
            self.assertEqual((result.reason, facts.launch), ("process_create_failed", "no_launch"))
        with creation_request(POSIX) as request:
            posix._DiscardingPipes.side_effect = KeyboardInterrupt()
            result, facts = self._run(request)
            self.assertEqual((result.reason, facts.launch), ("controller_interrupted", "launched"))

    def test_windows_interruption_and_post_creation_failure_are_distinct(self):
        with creation_request(WINDOWS) as request:
            native.create_suspended_child.side_effect = KeyboardInterrupt()
            confirm = Mock()
            result, facts = self._run(request, confirm=confirm)
            confirm.assert_not_called()
            self.assertEqual((result.reason, facts.launch), ("controller_interrupted", "no_launch"))
            self.assertTrue(facts.stopped)

        for interrupted in (True, False):
            def fail(*, launch_guard, **kwargs):
                with launch_guard():
                    if interrupted:
                        raise KeyboardInterrupt()
                raise native.RunnerWin32Error("sandbox_cleanup_failed", after_create=True)

            with self.subTest(interrupted=interrupted), creation_request(WINDOWS) as request:
                native.create_suspended_child.side_effect = fail
                result, facts = self._run(request)
                self.assertEqual(result.launch_state, "launched")
                self.assertEqual(facts.launch, "unknown" if interrupted else "launched")
                self.assertTrue(facts.stopped)


class NativeBudgetTests(unittest.TestCase):
    def _run(self, policy, intervals, *, cleanup=True, cpu=0, exit_code=0, deny=None, second_step=None):
        request = replace(
            posix_fixture._request(), runner_policy_digest=policy,
            steps=tuple(_step(i) for i in range(1, len(intervals) + 1)),
        )
        clock = _Clock()
        simulate = _windows_resources if policy == WINDOWS else _posix_resources

        def guard():
            if clock.grants + 1 == deny:
                raise process.RunnerProcessError("process_boundary_unproved")
            if second_step and clock.grants == 1:
                second_step(clock, resources)
            return clock.grant()

        with (
            patch.object(sys, "platform", "win32" if policy == WINDOWS else "linux"),
            patch.object(process.time, "monotonic_ns", side_effect=lambda: clock.now),
            simulate(request, clock, iter(intervals), cleanup=cleanup, cpu=cpu, exit_code=exit_code) as resources,
        ):
            ordinals, result = _drive(request, guard=guard)
        self.assertEqual(resources.started.call_count, clock.grants)
        self.assertEqual(ordinals, list(range(1, len(result.steps) + 1)))
        return result

    def test_cumulative_budget_charges_descendants_without_per_step_rounding(self):
        for policy in (WINDOWS, POSIX):
            for delta in (-1, 0, 1):
                with self.subTest(policy=policy, delta=delta):
                    # The first step alone exceeds the legacy 900s wall limit.
                    intervals = [1000 * SECOND + 1, 800 * SECOND - 1 + delta]
                    if delta >= 0:
                        intervals.append(0)
                    result = self._run(policy, intervals)
                    self.assertEqual(len(result.steps), 2)
                    self.assertEqual(result.outcome, "pass" if delta < 0 else "timeout")
                    self.assertEqual(result.failed_step_ordinal, None if delta < 0 else 2)
                    self.assertTrue(result.process_zero and result.handles_closed and result.raw_output_discarded)

    def test_timeout_cannot_clear_an_unproved_retirement(self):
        for policy in (WINDOWS, POSIX):
            result = self._run(policy, [1800 * SECOND, 1], cleanup=False)
            self.assertFalse(result.process_zero)
            self.assertEqual(result.outcome, "cleanup_failed")
            self.assertEqual([step.outcome for step in result.steps], ["timeout"])

    def test_failed_exit_observation_at_cumulative_deadline_preserves_timeout(self):
        remaining = 5_000_000

        def configure(clock, resources):
            probe = resources.root if root else resources.tree
            if policy == WINDOWS:
                error = native.RunnerWin32Error("process_wait_failed" if root else "job_state_unproved")
                if not stopped:
                    resources.retire.side_effect = native.RunnerWin32Error("job_state_unproved")
            else:
                error = process.RunnerProcessError(reason)
                if not stopped:
                    resources.retire.side_effect = lambda *args: False

            def fail(*args):
                clock.now += remaining + delta
                raise error

            def wake(_):
                clock.now += remaining + delta
                probe.side_effect = error
                return True

            if phase != "wake":
                probe.side_effect = fail
            elif policy == WINDOWS:
                resources.root.side_effect = wake  # Job accounting follows this wait.
            else:
                resources.tree.side_effect = lambda pid: False  # Descendants keep the group active.
                posix.time.sleep.side_effect = wake

        for policy in (WINDOWS, POSIX):
            for phase in ("root", "tree", "wake"):
                root = phase == "root" or (phase == "wake" and policy == POSIX)
                reason = "process_wait_failed" if root else "process_tree_unproved"
                for delta in (-1, 0, 1):
                    for stopped in (True, False):
                        with self.subTest(policy=policy, phase=phase, delta=delta, stopped=stopped):
                            result = self._run(policy, [1800 * SECOND - remaining, 0, 0], second_step=configure)
                            expected = "process_error" if delta < 0 else "timeout"
                            self.assertEqual(result.outcome, expected if stopped else "cleanup_failed")
                            self.assertEqual([s.outcome for s in result.steps], ["pass", expected])
                            self.assertEqual(result.process_zero, stopped)
                            facts = execution.ExecutionFacts(result.attempt_id)
                            facts.observe(result, 3)
                            self.assertEqual(facts.process_reason, reason if delta < 0 else "timeout")
                            self.assertEqual(facts.timeout, None if delta < 0 else execution.Timeout(
                                (1,), (2,) if stopped else None, (3,), "unconfirmed",
                            ))

    def test_windows_native_cleanup_failure_preserves_creation_and_job_observation(self):
        request = replace(posix_fixture._request(), steps=(_step(), _step(2)), runner_policy_digest=WINDOWS)
        for created, zero in ((False, True), (True, True), (True, False)):
            with (
                self.subTest(created=created, zero=zero),
                patch.object(sys, "platform", "win32"),
                _windows_resources(request, _Clock(), iter(()), cleanup=zero, cpu=0, exit_code=0) as resources,
                patch.object(native, "create_suspended_child", side_effect=native.RunnerWin32Error(
                    "sandbox_cleanup_failed", after_create=created,
                )) as create,
            ):
                ordinals, result = _drive(request)
                self.assertEqual(ordinals, [1])
                create.assert_called_once()
                resources.started.assert_not_called()
                self.assertEqual((result.outcome, result.reason), ("cleanup_failed", "process_cleanup_failed"))
                self.assertEqual(result.launch_state, "launched" if created else "no_launch")
                self.assertEqual([s.outcome for s in result.steps], ["cleanup_failed"] if created else [])
                self.assertEqual(result.process_zero, zero)
                self.assertFalse(result.handles_closed)

    def test_next_launch_denial_cannot_relabel_an_earlier_launch(self):
        for policy in (WINDOWS, POSIX):
            result = self._run(policy, [1, 2, 3], deny=2)
            self.assertEqual((result.outcome, result.reason, result.launch_state), (
                "process_error", "process_boundary_unproved", "launched",
            ))
            self.assertEqual([step.launch_state for step in result.steps], ["launched", "no_launch"])

    def test_cpu_exhaustion_differs_from_wall_and_unattributed_kill(self):
        for policy, cpu, code in ((WINDOWS, 1800, 0), (POSIX, 1, -24)):
            result = self._run(policy, [1, 2], cpu=cpu, exit_code=code)
            self.assertEqual((result.outcome, result.reason), ("resource_exceeded", "cpu_limit"))
            self.assertEqual(len(result.steps), 1)
        killed = self._run(POSIX, [1], cpu=1900, exit_code=-9)
        self.assertEqual((killed.outcome, killed.reason), ("fail", "step_nonzero"))
        waited = self._run(POSIX, [1], cpu=1900)
        self.assertEqual((waited.outcome, waited.cpu_time_ms), ("pass", 1_900_000))

    def test_windows_completed_job_limit_survives_drain_failure(self):
        for joined in (True, False):
            with (self.subTest(joined=joined), creation_request(WINDOWS, cpu=1800) as request):
                drain = windows._DiscardingDrain.return_value
                drain.failed.is_set.side_effect = [False, True]
                drain.join.return_value = joined
                ordinals, result = _drive(request)
                self.assertEqual(ordinals, [1])
                self.assertEqual(result.steps[0].reason, "cpu_limit")
                self.assertTrue(result.process_zero and result.handles_closed)
                self.assertEqual(result.raw_output_discarded, joined)
                self.assertEqual(result.outcome, "resource_exceeded" if joined else "cleanup_failed")

    def test_unbound_guard_and_withdrawal_immediately_after_creation(self):
        for policy, simulate in ((WINDOWS, _windows_resources), (POSIX, _posix_resources)):
            request = replace(posix_fixture._request(), steps=(_step(), _step(2)), runner_policy_digest=policy)

            @contextmanager
            def withdraw():
                yield
                request.cancel_signal.request()

            with (
                patch.object(sys, "platform", "win32" if policy == WINDOWS else "linux"),
                simulate(request, _Clock(), iter(()), cleanup=True, cpu=0, exit_code=0) as resources,
            ):
                ordinals, denied = _drive(request, guard=None)
                self.assertEqual((ordinals, denied.launch_state, denied.reason), (
                    [1], "no_launch", "process_boundary_unproved",
                ))
                resources.started.assert_not_called()
                ordinals, stopped = _drive(request, guard=withdraw)
                self.assertEqual((ordinals, stopped.launch_state, stopped.outcome), (
                    [1], "launched", "cancelled",
                ))
                self.assertEqual(resources.started.call_count, 0 if policy == WINDOWS else 1)
                self.assertTrue(stopped.process_zero and stopped.handles_closed and stopped.raw_output_discarded)
