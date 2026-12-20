"""Shared structural project admission for review handoff operations.

This resolves the existing canonical state binding only. Callers retain their
own operation, route, ownership, lease and effect permissions; resolution never
performs setup, migration, file publication or finalization admission.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from .project_scope import inspect_project_scope, STRUCTURAL_CODES
from .review_wait_runtime.review_wait_repository import ReviewAdmissionError
from .sqlite_connection import record_sqlite_read_error
from .state_resolver import resolve_project_state
from .state_paths import observe_path_read_availability, record_path_read_error


class ReviewHandoffScopeError(ReviewAdmissionError):
    def __init__(self, code="finalization_project_unavailable"):
        super().__init__(code)


class ReviewHandoffIgnoreRequired(ReviewHandoffScopeError):
    """State writes require a positive ignore observation."""

    def __init__(self, *, observed):
        self.observed = observed
        super().__init__()


class ReviewHandoffFileReadUnavailable(ReviewHandoffScopeError):
    """A physical handoff file read could not establish presence or absence."""


@dataclass
class _ReportPathObservation:
    ignore_failures: set[bool] = field(default_factory=set)


_report_path_observation = ContextVar("report_path_observation", default=None)


def record_ignore_failure(*, observed):
    """Keep the Git decision even when an original reader reports a partial result."""
    observation = _report_path_observation.get()
    if observation is not None:
        observation.ignore_failures.add(observed)


@contextmanager
def observe_report_file_read():
    """Retain uncertain I/O inside a delegated report, including a caught batch failure."""
    try:
        yield
    except OSError as error:
        record_path_read_error(error)
        raise


@contextmanager
def require_ignored_report_paths(*, require_file_reads=False):
    """Reject observed ignore loss before considering any pending file or Git read."""
    parent = _report_path_observation.get()
    observation = _ReportPathObservation()
    token = _report_path_observation.set(observation)
    try:
        with observe_path_read_availability(enabled=require_file_reads) as reads:
            try:
                yield
            except ReviewHandoffIgnoreRequired as error:
                observation.ignore_failures.add(error.observed)
            except Exception as error:
                record_sqlite_read_error(error)
                record_path_read_error(error)
                if not observation.ignore_failures and not (reads and reads.unavailable):
                    raise
    finally:
        _report_path_observation.reset(token)
        if parent is not None:
            parent.ignore_failures.update(observation.ignore_failures)
    if observation.ignore_failures:
        raise ReviewHandoffIgnoreRequired(observed=True in observation.ignore_failures)
    if reads and reads.unavailable:
        raise ReviewHandoffFileReadUnavailable()


def resolve(repo, *, writing, retain_read_connection=False, validation_reuse=None):
    """Resolve the existing project; writing additionally requires ignored state."""
    skill = Path(__file__).absolute().parents[2]
    inspection = inspect_project_scope(repo=repo, repo_explicit=True,
        script_path=skill / "scripts/review_handoff.py", include_runtime=False,
        include_package=False, include_ignore=writing)
    codes = STRUCTURAL_CODES | ({"state_ignore_required"} if writing else set())
    issue = inspection.first_issue(allowed_codes=codes)
    if issue and issue.code == "state_ignore_required":
        observed = inspection.state_ignored is False
        record_ignore_failure(observed=observed)
        raise ReviewHandoffIgnoreRequired(observed=observed)
    if issue or inspection.scope is None:
        raise ReviewHandoffScopeError()
    resolution = resolve_project_state(skill_root=inspection.scope.skill_root, repo=inspection.scope.canonical_repo,
        operation_local=True,
        **({"retain_read_connection": True} if retain_read_connection else {}),
        **({"validation_reuse": validation_reuse} if validation_reuse is not None else {}))
    if (resolution.error_code or resolution.binding != "matching" or resolution.target is None
            or retain_read_connection and resolution.read_connection is None):
        if resolution.read_connection is not None:
            resolution.read_connection.close()
        if resolution.error_code == "database_busy":
            raise ReviewHandoffScopeError("database_busy")
        raise ReviewHandoffScopeError()
    from .debug_log import allow_output
    allow_output()
    return resolution


def error_code(exc, *, fallback="finalization_unavailable"):
    """Preserve the existing closed-code response without exposing exception text."""
    from .review_answer import AnswerError
    if isinstance(exc, AnswerError):
        from .review_answer_transport import answer_input_error
        return answer_input_error(exc).code
    code = getattr(exc, "code", None)
    return code if type(code) is str and code and all(c.islower() or c.isdigit() or c == "_" for c in code) else fallback
