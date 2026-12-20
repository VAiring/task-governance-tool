"""Windows admission and execution of one closed verification Runner request.

Common records and OS selection remain in verification_runner_process. This
module owns Windows environment, quoting, physical-path admission and Job/stdio
lifetime, and returns the existing closed process result without business I/O.
"""

from __future__ import annotations

import os
import stat
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from task_governance_tool import _verification_runner_win32 as _win32
from task_governance_tool.verification_runner import (
    RUNNER_CANDIDATE_POLICY_DIGEST, RUNNER_POLICY_DIGEST,
)
from task_governance_tool._verification_runner_win32 import (
    JobAccounting,
    JobLimits,
    RunnerWin32Error,
)
from task_governance_tool.verification_runner_process import (
    FIXED_BOOTSTRAP,
    MAX_RESULT_INTEGER,
    RunnerProcessError,
    RunnerProcessRequestV1,
    RunnerProcessResultV1,
    RunnerProcessStepResultV1,
    RunnerProcessStepV1,
    RunnerProcessStepV2,
    _ExecutionBudget,
    _ProcessSequence,
    _cpu_limit,
    _current_deployment_launch_guard,
    _denied_step,
    _fail,
    _prelaunch_rejection,
    _result,
    _run_legacy,
)


MAX_COMMAND_LINE_UTF16_UNITS = 24_576
MAX_ENVIRONMENT_BLOCK_UTF16_UNITS = 24_576
_LEGACY_CURRENT_DIRECTORY_BUFFER_UNITS = 260
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

_ENVIRONMENT_KEYS = (
    "APPDATA",
    "HOME",
    "LOCALAPPDATA",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONNOUSERSITE",
    "PYTHONUTF8",
    "SystemRoot",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "WINDIR",
)
_ENVIRONMENT_KEYS_WITH_GIT = (*_ENVIRONMENT_KEYS[:3], "PATH", *_ENVIRONMENT_KEYS[3:])

_NATIVE_REASON_MAP = {
    "sandbox_unavailable": "runtime_unavailable",
    "sandbox_setup_failed": "process_setup_failed",
    "sandbox_boundary_violation": "process_boundary_unproved",
    "process_create_failed": "process_create_failed",
    "process_resume_failed": "process_resume_failed",
    "process_wait_failed": "process_wait_failed",
    "pipe_drain_failed": "pipe_drain_failed",
    "job_state_unproved": "process_tree_unproved",
    "sandbox_cleanup_failed": "process_cleanup_failed",
}

def _utf_lengths(value: object) -> tuple[int, int] | None:
    if type(value) is not str:
        return None
    try:
        return len(value.encode("utf-8", errors="strict")), len(
            value.encode("utf-16-le", errors="strict")
        ) // 2
    except UnicodeError:
        return None


def _valid_unicode(
    value: object,
    *,
    minimum_utf8: int,
    maximum_utf8: int,
    maximum_utf16: int,
) -> bool:
    lengths = _utf_lengths(value)
    return bool(
        lengths is not None
        and minimum_utf8 <= lengths[0] <= maximum_utf8
        and lengths[1] <= maximum_utf16
        and all(unicodedata.category(character) != "Cc" for character in value)
    )


def _valid_absolute_path(path: object) -> bool:
    if not isinstance(path, Path):
        return False
    value = str(path)
    if not _valid_unicode(
        value,
        minimum_utf8=1,
        maximum_utf8=4096,
        maximum_utf16=4096,
    ):
        return False
    try:
        normalized = Path(os.path.normpath(value))
    except (OSError, ValueError):
        return False
    return bool(
        path.is_absolute()
        and normalized == path
        and all(part not in {".", ".."} for part in path.parts)
    )


def _validate_clean_environment_shape(
    entries: object,
    scratch_root: Path,
) -> str:
    if type(entries) is not tuple:
        _fail()
    if any(
        type(item) is not tuple
        or len(item) != 2
        or type(item[0]) is not str
        or type(item[1]) is not str
        for item in entries
    ):
        _fail()
    if tuple(key for key, _value in entries) not in (_ENVIRONMENT_KEYS, _ENVIRONMENT_KEYS_WITH_GIT):
        _fail()
    values = dict(entries)
    if any(
        not _valid_unicode(
            value,
            minimum_utf8=1,
            maximum_utf8=4096,
            maximum_utf16=4096,
        )
        for value in values.values()
    ):
        _fail()
    expected = {
        "APPDATA": scratch_root / "roaming",
        "HOME": scratch_root / "home",
        "LOCALAPPDATA": scratch_root / "local",
        "TEMP": scratch_root / "tmp",
        "TMP": scratch_root / "tmp",
        "USERPROFILE": scratch_root / "home",
    }
    if any(
        not _valid_absolute_path(Path(values[key]))
        or Path(values[key]) != path
        for key, path in expected.items()
    ):
        _fail()
    windows = Path(values["SystemRoot"])
    if (
        not _valid_absolute_path(windows)
        or Path(values["WINDIR"]) != windows
        or any(
            values[key] != "1"
            for key in (
                "PYTHONDONTWRITEBYTECODE",
                "PYTHONNOUSERSITE",
                "PYTHONUTF8",
            )
        )
    ):
        _fail()
    if "PATH" in values and not _valid_git_directory(Path(values["PATH"])):
        _fail()
    block = "".join(f"{key}={value}\0" for key, value in entries) + "\0"
    if (
        len(block.encode("utf-16-le", errors="strict")) // 2
        > MAX_ENVIRONMENT_BLOCK_UTF16_UNITS
    ):
        _fail()
    return block


def quote_windows_argument(argument: str) -> str:
    """Quote one argument as the inverse consumed by CommandLineToArgvW."""

    if _utf_lengths(argument) is None or "\0" in argument:
        _fail()
    if argument and not any(character in ' \t"' for character in argument):
        return argument
    quoted: list[str] = ['"']
    backslashes = 0
    for character in argument:
        if character == "\\":
            backslashes += 1
            continue
        if character == '"':
            quoted.append("\\" * (backslashes * 2 + 1))
            quoted.append('"')
        else:
            quoted.append("\\" * backslashes)
            quoted.append(character)
        backslashes = 0
    quoted.append("\\" * (backslashes * 2))
    quoted.append('"')
    return "".join(quoted)


def quote_windows_argv(argv: tuple[str, ...], *, candidate: bool = False) -> str:
    if type(argv) is not tuple or not argv or (not candidate and len(argv) > 76):
        _fail()
    command_line = " ".join(quote_windows_argument(argument) for argument in argv)
    if (
        len(command_line.encode("utf-16-le", errors="strict")) // 2
        > MAX_COMMAND_LINE_UTF16_UNITS
    ):
        _fail()
    return command_line


def build_clean_environment(
    windows_directory: Path,
    scratch_root: Path,
    *,
    git_directory: Path | None = None,
) -> tuple[tuple[str, str], ...]:
    """Build the exact credential-clean tuple from parent-verified paths."""

    if (
        not _valid_absolute_path(windows_directory)
        or not _valid_absolute_path(scratch_root)
    ):
        _fail()
    try:
        verified_windows = _win32.verified_windows_directory().resolve(strict=True)
        supplied_windows = windows_directory.resolve(strict=True)
    except RunnerWin32Error as error:
        _fail(_native_reason(error))
    except (OSError, RuntimeError, ValueError):
        _fail("process_boundary_unproved")
    if os.path.normcase(str(verified_windows)) != os.path.normcase(
        str(supplied_windows)
    ):
        _fail("process_boundary_unproved")
    values = {
        "APPDATA": str(scratch_root / "roaming"),
        "HOME": str(scratch_root / "home"),
        "LOCALAPPDATA": str(scratch_root / "local"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "SystemRoot": str(windows_directory),
        "TEMP": str(scratch_root / "tmp"),
        "TMP": str(scratch_root / "tmp"),
        "USERPROFILE": str(scratch_root / "home"),
        "WINDIR": str(windows_directory),
    }
    keys = _ENVIRONMENT_KEYS
    if git_directory is not None:
        values["PATH"] = str(git_directory)
        keys = _ENVIRONMENT_KEYS_WITH_GIT
    entries = tuple((key, values[key]) for key in keys)
    _validate_clean_environment_shape(entries, scratch_root)
    return entries


def prepare_clean_environment(
    scratch_root: Path, *, repo: Path | None = None,
) -> tuple[tuple[str, str], ...]:
    """Prepare Windows environment entries without exposing OS inputs upstream."""

    system_root = os.environ.get("SystemRoot")
    if not system_root:
        _fail()
    git_directory = _host_git_directory(repo, scratch_root.parent) if repo is not None else None
    return build_clean_environment(Path(system_root), scratch_root, git_directory=git_directory)


@dataclass(frozen=True, slots=True)
class _PathObservation:
    path: Path
    directory: bool
    chain: tuple[tuple[str, int, int, int], ...]


def _is_reparse(details: os.stat_result) -> bool:
    return stat.S_ISLNK(details.st_mode) or bool(
        int(getattr(details, "st_file_attributes", 0))
        & _FILE_ATTRIBUTE_REPARSE_POINT
    )


def _path_component_identity(
    path: Path,
    details: os.stat_result,
) -> tuple[str, int, int, int]:
    """Return only stable object identity after the separate reparse check."""

    return (
        os.path.normcase(str(path)),
        int(details.st_dev),
        int(details.st_ino),
        int(details.st_mode),
    )


def _observe_physical_path(
    path: Path,
    *,
    directory: bool,
) -> _PathObservation:
    if not _valid_absolute_path(path):
        _fail("process_boundary_unproved")
    parts = path.parts
    if not parts:
        _fail("process_boundary_unproved")
    current = Path(parts[0])
    chain: list[tuple[str, int, int, int]] = []
    try:
        for part in (None, *parts[1:]):
            if part is not None:
                current = current / part
            details = current.lstat()
            if _is_reparse(details):
                _fail("process_boundary_unproved")
            chain.append(_path_component_identity(current, details))
        final = path.lstat()
        resolved = path.resolve(strict=True)
    except RunnerProcessError:
        raise
    except (OSError, RuntimeError, ValueError):
        _fail("process_boundary_unproved")
    if (
        _is_reparse(final)
        or os.path.normcase(str(resolved)) != os.path.normcase(str(path))
        or (directory and not stat.S_ISDIR(final.st_mode))
        or (not directory and not stat.S_ISREG(final.st_mode))
    ):
        _fail("process_boundary_unproved")
    return _PathObservation(path, directory, tuple(chain))


def _ensure_same_observation(observation: _PathObservation) -> None:
    if (
        _observe_physical_path(
            observation.path,
            directory=observation.directory,
        ).chain
        != observation.chain
    ):
        _fail("process_boundary_unproved")


def _is_beneath(path: Path, root: Path) -> bool:
    try:
        return os.path.normcase(
            os.path.commonpath((str(path), str(root)))
        ) == os.path.normcase(str(root))
    except ValueError:
        return False


def _valid_git_directory(path: Path) -> bool:
    return _valid_absolute_path(path) and not (
        path.drive.startswith("\\\\") or ";" in str(path) or '"' in str(path)
    )


def _host_git_directory(repo: Path, attempt_root: Path) -> Path | None:
    """Select one physical host directory without including the target in lookup."""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry)
        if (
            not _valid_git_directory(directory)
            or _is_beneath(directory, repo)
            or _is_beneath(directory, attempt_root)
        ):
            continue
        try:
            local_drive = _win32.is_local_drive(directory.anchor)
        except RunnerWin32Error:
            # The required Windows environment check still classifies native
            # setup failures through the existing process-result boundary.
            return None
        if not local_drive:
            continue
        try:
            _observe_physical_path(directory / "git.exe", directory=False)
        except RunnerProcessError:
            continue
        return directory
    return None


def _contained_path(
    root: Path,
    relative: str,
    *,
    directory: bool,
) -> tuple[Path, _PathObservation]:
    candidate = (
        root if relative == "." else root.joinpath(*relative.split("/"))
    )
    if not _is_beneath(candidate, root):
        _fail("process_boundary_unproved")
    observation = _observe_physical_path(candidate, directory=directory)
    return candidate, observation


@dataclass(frozen=True, slots=True)
class _AdmittedStep:
    step: RunnerProcessStepV1 | RunnerProcessStepV2
    raw_argv: tuple[str, ...]
    command_line: str
    cwd: Path
    native_cwd: Path
    observations: tuple[_PathObservation, ...]


@dataclass(frozen=True, slots=True)
class _AdmittedRequest:
    request: RunnerProcessRequestV1
    environment_block: str
    observations: tuple[_PathObservation, ...]
    steps: tuple[_AdmittedStep, ...]


def _prepare_step(
    request: RunnerProcessRequestV1,
    step: RunnerProcessStepV1 | RunnerProcessStepV2,
    windows_directory: Path,
) -> _AdmittedStep:
    cwd, cwd_observation = _contained_path(
        request.materialized_root,
        step.cwd,
        directory=True,
    )
    observations = [cwd_observation]
    if step.mode == "script":
        resolved, entry_observation = _contained_path(
            request.materialized_root,
            step.entrypoint,
            directory=False,
        )
        resolved_entry = str(resolved)
        observations.append(entry_observation)
    else:
        resolved_entry = step.entrypoint
    # Reserve space for the native directory's trailing separator and NUL.
    cwd_units = len(str(cwd).encode("utf-16-le")) // 2
    native_cwd = cwd if cwd_units + 2 <= _LEGACY_CURRENT_DIRECTORY_BUFFER_UNITS else windows_directory
    raw = (
        str(request.executable),
        "-I",
        "-B",
        "-X",
        "utf8",
        "-c",
        FIXED_BOOTSTRAP,
        str(request.materialized_root),
        str(cwd),
        step.mode,
        resolved_entry,
        step.entrypoint,
        *step.argv,
    )
    return _AdmittedStep(
        step,
        raw,
        quote_windows_argv(raw, candidate=type(step) is RunnerProcessStepV2),
        cwd,
        native_cwd,
        tuple(observations),
    )


def _admit_request(request: RunnerProcessRequestV1) -> _AdmittedRequest:
    if type(request) is not RunnerProcessRequestV1:
        _fail()
    if any(
        not _valid_unicode(
            argument,
            minimum_utf8=0,
            maximum_utf8=4096,
            maximum_utf16=4096,
        )
        for step in request.steps
        for argument in step.argv
    ):
        _fail()
    executable = _observe_physical_path(request.executable, directory=False)
    target = _observe_physical_path(request.materialized_root, directory=True)
    scratch = _observe_physical_path(request.scratch_root, directory=True)
    attempt_root = _observe_physical_path(
        request.materialized_root.parent,
        directory=True,
    )
    if (
        request.executable.name.casefold() != "python.exe"
        or _is_beneath(
            request.executable,
            request.materialized_root.parent,
        )
    ):
        _fail("process_boundary_unproved")
    environment_block = _validate_clean_environment_shape(
        request.clean_environment,
        request.scratch_root,
    )
    values = dict(request.clean_environment)
    try:
        verified_windows = _win32.verified_windows_directory().resolve(strict=True)
    except RunnerWin32Error as error:
        _fail(_native_reason(error))
    except (OSError, RuntimeError, ValueError):
        _fail("process_boundary_unproved")
    if os.path.normcase(str(verified_windows)) != os.path.normcase(
        str(Path(values["SystemRoot"]))
    ):
        _fail("process_boundary_unproved")
    windows_directory = Path(values["SystemRoot"])
    environment_paths = (
        _observe_physical_path(windows_directory, directory=True),
        _observe_physical_path(request.scratch_root / "tmp", directory=True),
        _observe_physical_path(request.scratch_root / "home", directory=True),
        _observe_physical_path(request.scratch_root / "local", directory=True),
        _observe_physical_path(request.scratch_root / "roaming", directory=True),
    )
    if "PATH" in values:
        git_directory = Path(values["PATH"])
        if (
            _is_beneath(git_directory, request.materialized_root.parent)
            or not _win32.is_local_drive(git_directory.anchor)
        ):
            _fail("process_boundary_unproved")
        environment_paths += (_observe_physical_path(git_directory / "git.exe", directory=False),)
    steps = tuple(_prepare_step(request, step, windows_directory) for step in request.steps)
    return _AdmittedRequest(
        request,
        environment_block,
        (executable, target, scratch, attempt_root, *environment_paths),
        steps,
    )


class _DiscardingDrain:
    __slots__ = (
        "_handles",
        "_limit",
        "_lock",
        "_count",
        "overflow",
        "failed",
        "_threads",
    )

    def __init__(
        self,
        handles: tuple[_win32.OwnedHandle, _win32.OwnedHandle],
        limit: int,
    ) -> None:
        self._handles = handles
        self._limit = limit
        self._lock = threading.Lock()
        self._count = 0
        self.overflow = threading.Event()
        self.failed = threading.Event()
        self._threads = tuple(
            threading.Thread(target=self._drain, args=(handle,), daemon=True)
            for handle in handles
        )

    def _drain(self, handle: _win32.OwnedHandle) -> None:
        try:
            while True:
                chunk = _win32.read_pipe_chunk(handle)
                if chunk is None:
                    return
                size = len(chunk)
                del chunk
                with self._lock:
                    self._count += size
                    if self._count > self._limit:
                        self.overflow.set()
        except BaseException:
            self.failed.set()

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def join(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            try:
                thread.join(max(0.0, deadline - time.monotonic()))
            except RuntimeError:
                return False
        return all(not thread.is_alive() for thread in self._threads)


@dataclass(frozen=True, slots=True)
class _StepExecution:
    result: RunnerProcessStepResultV1
    accounting: JobAccounting | None
    process_zero: bool
    handles_closed: bool
    raw_output_discarded: bool


@dataclass(frozen=True, slots=True)
class _RequestOnlyCreateFailure:
    ordinal: int
    process_zero: bool
    handles_closed: bool
    raw_output_discarded: bool


def _native_reason(error: RunnerWin32Error) -> str:
    return _NATIVE_REASON_MAP.get(error.code, "process_boundary_unproved")


def _flatten_accounting(
    ordinal: int,
    outcome: str,
    reason: str | None,
    launch_state: str,
    accounting: JobAccounting | None,
    runner_policy_digest: str = RUNNER_POLICY_DIGEST,
) -> RunnerProcessStepResultV1:
    if accounting is None:
        values = (None, None, None)
    else:
        try:
            if (
                type(accounting.total_user_time_100ns) is not int
                or accounting.total_user_time_100ns < 0
                or type(accounting.peak_job_memory_bytes) is not int
                or accounting.peak_job_memory_bytes < 0
                or type(accounting.total_processes) is not int
                or not 1 <= accounting.total_processes <= MAX_RESULT_INTEGER
                or accounting.active_processes != 0
            ):
                _fail("process_tree_unproved")
            values = (
                accounting.total_user_time_100ns // 10_000,
                accounting.peak_job_memory_bytes,
                accounting.total_processes,
            )
        except (AttributeError, TypeError, OverflowError):
            _fail("process_tree_unproved")
    return RunnerProcessStepResultV1(
        ordinal,
        outcome,
        reason,
        launch_state,
        values[0],
        values[1],
        values[2],
        runner_policy_digest,
    )


def _resource_failure(job: _win32.NativeJob, accounting: JobAccounting) -> tuple[str, str] | None:
    violation = job.limit_violation_reason(accounting)
    # ActiveProcessLimit prevents creation but supplies no deterministic
    # terminal classification. The trusted program's exit remains authoritative.
    if violation is None or violation == "process_limit":
        return None
    return "resource_exceeded", violation


def _execute_step(
    *,
    admitted: _AdmittedStep,
    admitted_request: _AdmittedRequest,
    budget: _ExecutionBudget | None = None,
) -> _StepExecution | _RequestOnlyCreateFailure:
    step = admitted.step
    job = None
    pipes = None
    child = None
    drain = None
    create_started = False
    launched = False
    process_zero = True
    handles_closed = True
    raw_output_discarded = True
    accounting: JobAccounting | None = None
    terminal: tuple[str, str | None, str] | None = None
    failure: tuple[str, str] | None = None
    cleanup_error = False
    try:
        for observation in (
            *admitted_request.observations,
            *admitted.observations,
        ):
            _ensure_same_observation(observation)
        job = _win32.create_job(
            JobLimits(
                step.timeout_seconds if budget is None else None,
                _cpu_limit(step),
                step.memory_mib,
                step.process_limit,
            )
        )
        pipes = _win32.create_stdio_pipes()
        for observation in (
            *admitted_request.observations,
            *admitted.observations,
        ):
            _ensure_same_observation(observation)
        launch_guard = _current_deployment_launch_guard()
        if budget is None:
            create_started = True
        else:
            if launch_guard is None:
                _fail("process_boundary_unproved")
            confirm = launch_guard

            @contextmanager
            def guarded_creation():
                nonlocal create_started
                with confirm():
                    # Final confirmation can be interrupted before CreateProcessW.
                    create_started = True
                    yield

            launch_guard = guarded_creation
        child = _win32.create_suspended_child(
            application=admitted_request.request.executable,
            command_line=admitted.command_line,
            environment_block=admitted_request.environment_block,
            cwd=admitted.native_cwd,
            job=job,
            stdio=pipes,
            **({"launch_guard": launch_guard} if launch_guard is not None else {}),
        )
        launched = True
        process_zero = False
        pipes.close_child_ends()
        for observation in (
            *admitted_request.observations,
            *admitted.observations,
        ):
            _ensure_same_observation(observation)
        if not job.contains(child.process):
            _fail("process_tree_unproved")
        drain = _DiscardingDrain(
            (pipes.stdout_parent, pipes.stderr_parent),
            step.output_byte_limit,
        )
        drain.start()
        if budget is not None and admitted_request.request.cancel_signal.requested():
            # Creation already succeeded. Retire the suspended child without
            # running target code and preserve its launched status.
            failure = ("cancelled", "cancelled")
        else:
            if budget is not None:
                budget.begin()
            child.resume_once()
        deadline = time.monotonic() + step.timeout_seconds if budget is None else None
        while failure is None:
            if budget is not None and budget.expired():
                failure = ("timeout", "timeout")
                break
            if drain.failed.is_set():
                failure = ("process_error", "pipe_drain_failed")
                break
            if drain.overflow.is_set():
                failure = ("output_rejected", "output_limit")
                break
            if admitted_request.request.cancel_signal.requested():
                failure = ("cancelled", "cancelled")
                break
            if budget is None and time.monotonic() >= deadline:
                failure = ("timeout", "timeout")
                break
            try:
                if not child.wait(10):
                    continue
                if budget is not None and budget.expired():
                    failure = ("timeout", "timeout")
                    break
                observed = job.accounting()
            except (RunnerWin32Error, RunnerProcessError, OSError):
                # Charge a failed exit observation up to the stop decision,
                # never through termination or final Job accounting.
                if budget is not None and budget.expired():
                    failure = ("timeout", "timeout")
                raise
            if observed.active_processes == 0:
                if budget is not None and budget.finish():
                    failure = ("timeout", "timeout")
                break
            # A signaled root handle returns immediately even while Job
            # descendants remain. Preserve the 10 ms observation cadence.
            remaining = budget.seconds_left() if budget is not None else deadline - time.monotonic()
            if remaining <= 0.0:
                failure = ("timeout", "timeout")
                break
            time.sleep(min(0.01, remaining))
        if failure is not None:
            job.terminate()
            accounting = job.wait_for_zero(deadline=time.monotonic() + 5.0)
            process_zero = True
            if not drain.join(5.0):
                raw_output_discarded = False
                _fail("pipe_drain_failed")
            if drain.failed.is_set():
                _fail("pipe_drain_failed")
        else:
            cleanup_deadline = time.monotonic() + 5.0
            accounting = job.wait_for_zero(
                deadline=cleanup_deadline if budget is not None else min(deadline, cleanup_deadline)
            )
            process_zero = True
            # Final Job accounting establishes a limit independently of
            # pipe retirement. Legacy requests retain drain-first ordering.
            if budget is not None:
                failure = _resource_failure(job, accounting)
            if not drain.join(5.0) or drain.failed.is_set():
                if not drain.join(0.0):
                    raw_output_discarded = False
                _fail("pipe_drain_failed")
            if failure is None and drain.overflow.is_set():
                failure = ("output_rejected", "output_limit")
            if budget is None and failure is None:
                failure = _resource_failure(job, accounting)
            if failure is None:
                exit_code = child.poll()
                if exit_code is None:
                    _fail("process_wait_failed")
                terminal = (
                    "pass" if exit_code == 0 else "fail",
                    None if exit_code == 0 else "step_nonzero",
                    "launched",
                )
    except (RunnerWin32Error, RunnerProcessError) as error:
        if isinstance(error, RunnerWin32Error):
            reason = _native_reason(error)
            if error.after_create:
                launched = True
                process_zero = False
        else:
            reason = error.code
        if not launched and reason == "process_tree_unproved":
            reason = "process_boundary_unproved"
        if reason == "process_cleanup_failed":
            cleanup_error = True
            # A native cleanup failure is itself an unclosed-handle proof,
            # even if a later best-effort close happens to succeed.
            handles_closed = False
        if launched and job is not None:
            try:
                job.terminate()
                accounting = job.wait_for_zero(
                    deadline=time.monotonic() + 5.0
                )
                process_zero = True
            except BaseException:
                accounting = None
                process_zero = False
                cleanup_error = True
            terminal = ("process_error", reason, "launched")
        else:
            terminal = ("blocked_prelaunch", reason, "no_launch")
    except BaseException:
        if create_started:
            # An unknown interruption after CreateProcess entry cannot prove
            # that no process was created. Conservatively retire the Job and
            # require a fresh zero observation before returning.
            launched = True
            process_zero = False
        if launched and job is not None:
            try:
                job.terminate()
                accounting = job.wait_for_zero(
                    deadline=time.monotonic() + 5.0
                )
                process_zero = True
            except BaseException:
                accounting = None
                process_zero = False
                cleanup_error = True
        terminal = (
            "controller_interrupted",
            "controller_interrupted",
            "launched" if launched else "no_launch",
        )
    finally:
        if child is not None:
            try:
                child.close()
            except BaseException:
                handles_closed = False
                cleanup_error = True
        if pipes is not None:
            try:
                child_ends_open = any(
                    not handle.closed
                    for handle in (
                        pipes.stdin_child,
                        pipes.stdout_child,
                        pipes.stderr_child,
                    )
                )
            except BaseException:
                child_ends_open = True
                handles_closed = False
                cleanup_error = True
            if child_ends_open:
                try:
                    pipes.close_child_ends()
                except BaseException:
                    handles_closed = False
                    cleanup_error = True
            try:
                pipes.close_parent_ends()
            except BaseException:
                handles_closed = False
                cleanup_error = True
        if drain is not None:
            try:
                if not drain.join(1.0):
                    raw_output_discarded = False
                    cleanup_error = True
            except BaseException:
                raw_output_discarded = False
                cleanup_error = True
        if job is not None:
            try:
                job.close()
            except BaseException:
                handles_closed = False
                cleanup_error = True
    if not process_zero or not handles_closed or not raw_output_discarded:
        cleanup_error = True
    if failure is not None and (budget is not None or terminal is None):
        terminal = (*failure, "launched")
    if cleanup_error and (
        budget is None or terminal is None or terminal[0] == "pass" or not launched
        or terminal[1] == "process_cleanup_failed"
    ):
        terminal = (
            "cleanup_failed",
            "process_cleanup_failed",
            "launched" if launched else "no_launch",
        )
        accounting = None
    if terminal is None:
        _fail("process_wait_failed")
    if terminal == ("process_error", "process_create_failed", "launched"):
        return _RequestOnlyCreateFailure(
            step.ordinal,
            process_zero,
            handles_closed,
            raw_output_discarded,
        )
    public_accounting = accounting if terminal[0] in {"pass", "fail"} else None
    result = _flatten_accounting(
        step.ordinal,
        terminal[0],
        terminal[1],
        terminal[2],
        public_accounting,
        admitted_request.request.runner_policy_digest,
    )
    return _StepExecution(
        result,
        accounting,
        process_zero,
        handles_closed,
        raw_output_discarded,
    )


def run_process_request(
    request: RunnerProcessRequestV1,
) -> RunnerProcessResultV1:
    """Execute one fully admitted request and return only its closed result."""
    return _run_legacy(request, iter_process_request(request))


def iter_process_request(request: RunnerProcessRequestV1) -> _ProcessSequence:
    if request.runner_policy_digest not in {RUNNER_POLICY_DIGEST, RUNNER_CANDIDATE_POLICY_DIGEST}:
        _fail()
    if any(step.memory_mib is None for step in request.steps):
        # A supported common value can omit Windows-only settings. Reject the
        # whole request before admission or resources, not after an earlier step.
        return _prelaunch_rejection(request, "process_setup_failed")
    candidate = request.runner_policy_digest == RUNNER_CANDIDATE_POLICY_DIGEST
    try:
        admitted = _admit_request(request)
    except RunnerProcessError as exc:
        if not candidate:
            raise
        return _prelaunch_rejection(request, exc.code)
    budget = _ExecutionBudget() if candidate else None
    started = time.monotonic()
    completed: list[RunnerProcessStepResultV1] = []
    launched_any = False
    process_zero = True
    handles_closed = True
    raw_output_discarded = True
    for admitted_step in admitted.steps:
        proceed = yield admitted_step.step.ordinal
        try:
            cancelled = request.cancel_signal.requested()
        except BaseException:
            cancelled = None
        if cancelled is not False:
            duration = min(
                MAX_RESULT_INTEGER,
                max(0, int((time.monotonic() - started) * 1000)),
            )
            if launched_any:
                return _result(
                    request,
                    outcome=(
                        "cancelled"
                        if cancelled is True
                        else "controller_interrupted"
                    ),
                    reason=(
                        "cancelled"
                        if cancelled is True
                        else "controller_interrupted"
                    ),
                    launch_state="launched",
                    failed_step_ordinal=None,
                    duration_ms=duration,
                    steps=tuple(completed),
                    process_zero=process_zero,
                    handles_closed=handles_closed,
                    raw_output_discarded=raw_output_discarded,
                )
            return _result(
                request,
                outcome="blocked_prelaunch",
                reason=(
                    "cancelled"
                    if cancelled is True
                    else "controller_interrupted"
                ),
                launch_state="no_launch",
                failed_step_ordinal=None,
                duration_ms=duration,
                steps=(),
                process_zero=True,
                handles_closed=True,
                raw_output_discarded=True,
            )
        if proceed is False:
            execution = _StepExecution(
                _denied_step(request, admitted_step.step.ordinal), None, True, True, True,
            )
        else:
            execution = _execute_step(
                admitted=admitted_step,
                admitted_request=admitted,
                budget=budget,
            )
        if isinstance(execution, _RequestOnlyCreateFailure):
            process_zero = process_zero and execution.process_zero
            handles_closed = handles_closed and execution.handles_closed
            raw_output_discarded = (
                raw_output_discarded
                and execution.raw_output_discarded
            )
            duration = min(
                MAX_RESULT_INTEGER,
                max(0, int((time.monotonic() - started) * 1000)),
            )
            return _result(
                request,
                outcome="process_error",
                reason="process_create_failed",
                launch_state="launched",
                failed_step_ordinal=execution.ordinal,
                duration_ms=duration,
                steps=tuple(completed),
                process_zero=process_zero,
                handles_closed=handles_closed,
                raw_output_discarded=raw_output_discarded,
                accounting_complete=False,
            )
        step_result = execution.result
        process_zero = process_zero and execution.process_zero
        handles_closed = handles_closed and execution.handles_closed
        raw_output_discarded = (
            raw_output_discarded
            and execution.raw_output_discarded
        )
        if step_result.launch_state == "no_launch" and not launched_any:
            duration = min(
                MAX_RESULT_INTEGER,
                max(0, int((time.monotonic() - started) * 1000)),
            )
            return _result(
                request,
                outcome=step_result.outcome,
                reason=step_result.reason,
                launch_state="no_launch",
                failed_step_ordinal=None,
                duration_ms=duration,
                steps=(),
                process_zero=process_zero,
                handles_closed=handles_closed,
                raw_output_discarded=raw_output_discarded,
            )
        if step_result.launch_state == "no_launch" and launched_any:
            if step_result.outcome in {
                "controller_interrupted",
                "cleanup_failed",
            }:
                duration = min(
                    MAX_RESULT_INTEGER,
                    max(0, int((time.monotonic() - started) * 1000)),
                )
                return _result(
                    request,
                    outcome=step_result.outcome,
                    reason=step_result.reason,
                    launch_state="launched",
                    failed_step_ordinal=None,
                    duration_ms=duration,
                    steps=tuple(completed),
                    process_zero=process_zero,
                    handles_closed=handles_closed,
                    raw_output_discarded=raw_output_discarded,
                )
            completed.append(step_result)
            duration = min(
                MAX_RESULT_INTEGER,
                max(0, int((time.monotonic() - started) * 1000)),
            )
            return _result(
                request,
                outcome="process_error",
                reason=step_result.reason,
                launch_state="launched",
                failed_step_ordinal=step_result.ordinal,
                duration_ms=duration,
                steps=tuple(completed),
                process_zero=process_zero,
                handles_closed=handles_closed,
                raw_output_discarded=raw_output_discarded,
            )
        completed.append(step_result)
        launched_any = (
            launched_any or step_result.launch_state == "launched"
        )
        if step_result.outcome != "pass":
            duration = min(
                MAX_RESULT_INTEGER,
                max(0, int((time.monotonic() - started) * 1000)),
            )
            return _result(
                request,
                outcome=step_result.outcome,
                reason=step_result.reason,
                launch_state=(
                    "launched" if launched_any else "no_launch"
                ),
                failed_step_ordinal=step_result.ordinal,
                duration_ms=duration,
                steps=tuple(completed),
                process_zero=process_zero,
                handles_closed=handles_closed,
                raw_output_discarded=raw_output_discarded,
            )
    duration = min(
        MAX_RESULT_INTEGER,
        max(0, int((time.monotonic() - started) * 1000)),
    )
    return _result(
        request,
        outcome="pass",
        reason=None,
        launch_state="launched",
        failed_step_ordinal=None,
        duration_ms=duration,
        steps=tuple(completed),
        process_zero=process_zero,
        handles_closed=handles_closed,
        raw_output_discarded=raw_output_discarded,
    )



__all__ = [
    "build_clean_environment",
    "prepare_clean_environment",
    "quote_windows_argument",
    "quote_windows_argv",
    "run_process_request",
    "iter_process_request",
]
