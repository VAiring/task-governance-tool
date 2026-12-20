"""Validate explicit Task verification procedures before approval is recorded."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import InitVar, dataclass, field
from functools import cache
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import unicodedata

from task_governance_tool.evidence_ledger import contract_criterion_digest
from task_governance_tool.git_snapshot import GitSnapshotError, parse_tree_entries, run_git_bytes
from task_governance_tool.task_values import reject_private_or_raw_content, validation_error
from task_governance_tool.verification_runner_plan import (
    PLAN_BLOB_UTF8_BYTE_LIMIT,
    ProcedureStep,
    VerificationRunnerPlanError,
    decode_bounded_runner_json,
)
from task_governance_tool.verification_runner_plan_authoring import (
    PROCEDURE_VERSION,
    RunnerPlanDraft,
    check_draft_literals,
    decode_procedure_draft,
    decode_runner_plan_draft,
)


_FIELD = "verification_procedure"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PROCEDURE_DOCUMENT_LIMIT = 262_144
PROCEDURE_DRAFT_LIMIT = 65_536


@dataclass(frozen=True)
class ApprovedVerificationProcedure:
    draft: RunnerPlanDraft
    shared_path: str | None = None
    shared_digest: str | None = None

    def __post_init__(self) -> None:
        if type(self.draft) is not RunnerPlanDraft or (self.shared_path is None) != (self.shared_digest is None):
            raise _invalid()
        if self.shared_path is not None:
            _shared_path(self.shared_path)
            if type(self.shared_digest) is not str or not _DIGEST.fullmatch(self.shared_digest):
                raise _invalid()

    def draft_bytes(self) -> bytes:
        return _json_bytes({
            "version": self.draft.version,
            "steps": [step.physical_value(self.draft.version) for step in self.draft.steps],
        })


def _invalid():
    return validation_error("invalid_argument", "verification procedure is invalid", _FIELD)


def _format_guidance():
    return validation_error(
        "invalid_argument",
        "use an inline or shared version 3 procedure without timeout_seconds or cpu_seconds",
        _FIELD,
    )


def _legacy_syntax(draft: object) -> bool:
    if type(draft) is not dict or type(draft.get("version")) is not int:
        return False
    if draft["version"] in (1, 2):
        return True
    steps = draft.get("steps")
    return type(steps) is list and any(
        type(step) is dict and ("timeout_seconds" in step or "cpu_seconds" in step)
        for step in steps
    )


def _json_bytes(value: object) -> bytes:
    try:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise _invalid() from exc


def _decode_json(raw: bytes, limit: int) -> object:
    try:
        return decode_bounded_runner_json(raw, limit)
    except VerificationRunnerPlanError as exc:
        raise _invalid() from exc


def _draft(value: object) -> RunnerPlanDraft:
    try:
        return decode_runner_plan_draft(_json_bytes(value))
    except VerificationRunnerPlanError as exc:
        raise _invalid() from exc


def _shared_path(value: object) -> str:
    if type(value) is not str:
        raise _invalid()
    reject_private_or_raw_content(_FIELD, value)
    path = PurePosixPath(value)
    if (
        not 1 <= len(value) <= 240
        or path.suffix != ".json"
        or path.is_absolute()
        or path.as_posix() != value
        or any(part.casefold() in {"..", ".git"} for part in path.parts)
        or any(character in '\\:<>"|?*' or unicodedata.category(character) in {"Cc", "Cs"}
               for character in value)
    ):
        raise _invalid()
    return value


def _read_shared_document(repo: Path, path: str, digest: str, *, limit: int) -> object:
    message = "approved shared verification procedure could not be read from Git"
    error = {"code": "verification_procedure_unavailable", "field": _FIELD, "message": message}
    try:
        entries = parse_tree_entries(run_git_bytes(
            repo, ["--literal-pathspecs", "ls-tree", "--full-tree", "-z", "HEAD", "--", path],
            output_limit=4096, **error,
        ))
        if (len(entries) != 1 or entries[0].path != path.encode("utf-8")
                or entries[0].mode not in {b"100644", b"100755"}):
            raise validation_error(error["code"], message, _FIELD)
        raw = run_git_bytes(
            repo, ["cat-file", "blob", entries[0].object_id.decode("ascii")],
            output_limit=limit, **error,
        )
    except GitSnapshotError as exc:
        raise validation_error(error["code"], message, _FIELD) from exc
    if "sha256:" + sha256(raw).hexdigest() != digest:
        raise validation_error("verification_procedure_changed", "shared verification procedure does not match its approved digest", _FIELD)
    return _decode_json(raw, limit)


def _validate_criteria(criteria: tuple[str, ...]) -> None:
    if (type(criteria) is not tuple or not 1 <= len(criteria) <= 64
            or any(type(item) is not str or not _DIGEST.fullmatch(item) for item in criteria)
            or len(set(criteria)) != len(criteria)):
        raise _invalid()


def _require_scope(criteria: tuple[str, ...], digest: str) -> None:
    if type(digest) is not str or not _DIGEST.fullmatch(digest):
        raise _invalid()
    if criteria and digest not in criteria:
        raise validation_error("verification_procedure_scope_mismatch", "shared verification procedure does not cover this verification criterion", _FIELD)


def _procedure_source(value: object) -> tuple[object, tuple[str, str] | None]:
    """Validate each envelope before using its draft or pinned shared identity."""
    if type(value) is not dict:
        raise _invalid()
    if value.get("kind") == "inline" and set(value) == {"kind", "draft"}:
        return value["draft"], None
    if value.get("kind") != "shared" or set(value) != {"kind", "path", "digest"}:
        raise _invalid()
    path = _shared_path(value["path"])
    digest = value["digest"]
    if type(digest) is not str or not _DIGEST.fullmatch(digest):
        raise _invalid()
    return None, (path, digest)


def _shared_definition(repo: Path, path: str, digest: str, *, limit: int) -> tuple[object, tuple[str, ...]]:
    document = _read_shared_document(repo, path, digest, limit=limit)
    if (type(document) is not dict or set(document) != {"version", "criteria", "draft"}
            or type(document["version"]) is not int or document["version"] != 1):
        raise _invalid()
    if type(document["criteria"]) is not list:
        raise _invalid()
    return document["draft"], tuple(document["criteria"])


def approve_verification_procedure(
    value: object, *, repo: Path, verification: str,
) -> ApprovedVerificationProcedure:
    """Resolve explicit steps or a pinned shared procedure covering this criterion."""
    if type(value) is not dict or not verification.strip():
        raise _invalid()
    draft, reference = _procedure_source(value)
    if reference is None:
        return ApprovedVerificationProcedure(_draft(draft))
    draft, criteria = _shared_definition(repo, *reference, limit=PLAN_BLOB_UTF8_BYTE_LIMIT)
    _validate_criteria(criteria)
    _require_scope(criteria, contract_criterion_digest("verification", verification))
    return ApprovedVerificationProcedure(_draft(draft), *reference)


def decode_verification_procedure_input(raw: bytes) -> object:
    """Read the same closed JSON input used by the Task-registration envelope."""
    return _decode_json(raw, PLAN_BLOB_UTF8_BYTE_LIMIT)


@dataclass(frozen=True)
class ResolvedProcedure:
    """Validated steps and pinned source. Approval also requires the Task basis."""

    version = PROCEDURE_VERSION
    draft: InitVar[object]
    shared_path: str | None = None
    shared_digest: str | None = None
    criteria: tuple[str, ...] = ()
    steps: tuple[ProcedureStep, ...] = field(init=False, repr=False)
    _raw: bytes = field(init=False, repr=False, compare=False)

    def __post_init__(self, draft: object) -> None:
        if self.shared_path is None:
            if self.shared_digest is not None or type(self.criteria) is not tuple or self.criteria:
                raise _invalid()
        else:
            _shared_path(self.shared_path)
            if type(self.shared_digest) is not str or not _DIGEST.fullmatch(self.shared_digest):
                raise _invalid()
            _validate_criteria(self.criteria)
        try:
            steps = decode_procedure_draft(draft)
        except VerificationRunnerPlanError as exc:
            if _legacy_syntax(draft):
                raise _format_guidance() from exc
            raise _invalid() from exc
        raw = _json_bytes({"version": self.version, "steps": [step.physical_value() for step in steps]})
        if len(raw) > PROCEDURE_DRAFT_LIMIT:
            raise _invalid()
        object.__setattr__(self, "steps", steps)
        object.__setattr__(self, "_raw", raw)

    def require_scope(self, criterion_digest: str) -> None:
        _require_scope(self.criteria, criterion_digest)

    def draft_bytes(self) -> bytes:
        return self._raw


def decode_procedure_document(raw: bytes) -> object:
    """Decode the full input document before resolving a procedure."""
    return _decode_json(raw, PROCEDURE_DOCUMENT_LIMIT)


def procedure_resolver(*, repo: Path, before_git: Callable[[], None]) -> Callable[[object], ResolvedProcedure]:
    """Share validated definitions only within this repository's current preflight."""
    @cache
    def shared(path: str, digest: str) -> ResolvedProcedure:
        before_git()
        draft, criteria = _shared_definition(repo, path, digest, limit=PROCEDURE_DOCUMENT_LIMIT)
        return ResolvedProcedure(draft, path, digest, criteria)

    def resolve(value: object) -> ResolvedProcedure:
        if type(value) is dict and "steps" in value:
            with suppress(VerificationRunnerPlanError):
                check_draft_literals(value, procedure=True)
            raise _format_guidance()
        draft, reference = _procedure_source(value)
        return ResolvedProcedure(draft) if reference is None else shared(*reference)

    return resolve


def restore_procedure(
    raw: bytes, *, shared_path: str | None = None, shared_digest: str | None = None,
    criteria: tuple[str, ...] = (),
) -> ResolvedProcedure:
    """Revalidate a stored canonical draft and its retained scope without Git."""
    draft = _decode_json(raw, PROCEDURE_DRAFT_LIMIT)
    procedure = ResolvedProcedure(draft, shared_path, shared_digest, criteria)
    if procedure.draft_bytes() != raw:
        raise _invalid()
    return procedure
