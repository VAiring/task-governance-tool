"""Canonical, read-only Git snapshot capture and completion comparison."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from task_governance_tool.completion import (
    CompletionEvidenceError,
    FULL_GIT_OBJECT_ID,
    call_git_reader,
    record_unavailable_git_read,
    resolve_git_commit,
    safe_git_command,
    safe_git_environment,
)


MANIFEST_PREFIX = b"taskgov-git-snapshot-v1\0"
OBJECT_ID_BYTES = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SNAPSHOT_FINGERPRINT = re.compile(r"sha256:[0-9a-f]{64}\Z")
INDEX_LEAF_MODES = {b"100644", b"100755", b"120000", b"160000"}
SPARSE_DIRECTORY_MODES = {b"040000", b"40000"}
INDEX_HEADER = re.compile(
    rb"(?P<mode>[0-9]{6}) "
    rb"(?P<object_id>(?:[0-9a-f]{40}|[0-9a-f]{64})) "
    rb"(?P<stage>[0-3])\Z"
)
TREE_HEADER = re.compile(
    rb"(?P<mode>[0-9]{5,6}) "
    rb"(?P<object_type>blob|commit|tree) "
    rb"(?P<object_id>(?:[0-9a-f]{40}|[0-9a-f]{64}))\Z"
)
RAW_DIFF_HEADER = re.compile(
    rb":(?P<before_mode>[0-7]{6}) (?P<after_mode>[0-7]{6}) "
    rb"(?P<before_object_id>(?:[0-9a-f]{40}|[0-9a-f]{64})) "
    rb"(?P<after_object_id>(?:[0-9a-f]{40}|[0-9a-f]{64})) "
    rb"(?P<status>[ACDMRTUXB])(?P<score>[0-9]*)\Z"
)

GIT_COMMAND_TIMEOUT_SECONDS = 15
GIT_TERMINATION_GRACE_SECONDS = 2
GIT_CAPTURE_BYTE_LIMIT = 16_777_216
GIT_STREAM_CHUNK_SIZE = 64 * 1024
GIT_RECORD_BYTE_LIMIT = 1_048_576
_FS_MONITOR_DISABLED = ("-c", "core.fsmonitor=false")


@dataclass
class GitSnapshotError(Exception):
    code: str
    message: str
    field: str
    # Set only for an observed nonzero command exit after successful I/O and cleanup.
    exit_status: int | None = field(default=None, repr=False, compare=False)

    def __str__(self) -> str:
        return self.message


class GitSnapshotMismatch(GitSnapshotError):
    """Observed Git material cannot match a previously captured valid snapshot."""


class GitSnapshotUnavailable(GitSnapshotError):
    """The expected snapshot could not be observed for comparison."""


@dataclass(frozen=True)
class GitSnapshotEntry:
    mode: bytes
    object_id: bytes
    path: bytes


@dataclass(frozen=True)
class GitSnapshot:
    base_revision: str
    fingerprint: str
    entry_count: int
    changed_paths: tuple[bytes, ...] = field(
        default=(),
        repr=False,
        compare=False,
    )


@dataclass(frozen=True)
class GitStreamIdentity:
    byte_count: int
    digest: str


@dataclass(frozen=True)
class GitIndexObservation:
    identity: GitStreamIdentity
    fingerprint: str
    entry_count: int


@dataclass(frozen=True)
class GitTreeObservation:
    identity: GitStreamIdentity
    entry_count: int


class _SnapshotCommitValidation:
    """One lexical execution's successful immutable-content observation only."""

    def __init__(self):
        self.thread = threading.get_ident()
        self.active = True
        self.key = None
        self.snapshot = None

    def clear(self):
        self.key = self.snapshot = None


@contextmanager
def snapshot_commit_validation():
    """Internal finalizer scope; never inherited by standalone/manual calls."""
    validation = _SnapshotCommitValidation()
    try:
        yield validation
    finally:
        validation.clear()
        validation.active = False


def _snapshot_source_identity(repo: Path) -> tuple:
    # Resolve the real worktree/common repository each time. The path alone is
    # insufficient after a .git file redirect or replacement of a directory.
    try:
        return _read_snapshot_source_identity(repo)
    except (OSError, ValueError, RuntimeError) as exc:
        # Filesystem races, invalid path encoding and strict-resolution failures
        # are failed completion observations, never an unbounded host exception.
        raise snapshot_error("review_target_mismatch", "Git source identity is unavailable",
                             "completion_revision") from exc


def _read_snapshot_source_identity(repo: Path) -> tuple:
    root = Path(repo).resolve(strict=True)

    def directory(option: str) -> Path:
        # One path per command: embedded LF and Unicode line separators belong
        # to the filename. Remove only Git's final byte, using filesystem decoding.
        raw = run_git_bytes(root, ["rev-parse", "--path-format=absolute", option],
                            code="review_target_mismatch", field="completion_revision",
                            message="Git source identity is unavailable")
        if not raw.endswith(b"\n") or raw == b"\n" or b"\0" in raw:
            raise snapshot_error("review_target_mismatch", "Git source identity is unavailable", "completion_revision")
        path = Path(os.fsdecode(raw[:-1]))
        if not path.is_absolute():
            raise snapshot_error("review_target_mismatch", "Git source identity is unavailable", "completion_revision")
        return path.resolve(strict=True)

    identities = []
    for path in (root, directory("--git-dir"), directory("--git-common-dir")):
        details = path.stat()
        if not stat.S_ISDIR(details.st_mode):
            raise snapshot_error("review_target_mismatch", "Git source identity is unavailable", "completion_revision")
        identities.append((str(path), details.st_dev, details.st_ino))
    return (*identities, run_git_bytes(root, ["rev-parse", "--show-prefix"],
                                      code="review_target_mismatch", field="completion_revision",
                                      message="Git source identity is unavailable"))


def snapshot_error(code: str, message: str, field: str) -> GitSnapshotError:
    return GitSnapshotError(code=code, message=message, field=field)


def run_git_stream(
    repo: Path,
    arguments: list[str],
    consume: Callable[[bytes], None],
    *,
    code: str = "invalid_review_evidence",
    field: str = "review_target_value",
    message: str = "Git snapshot data could not be read safely",
) -> GitStreamIdentity:
    """Consume stdout incrementally with a fixed timeout and no stderr retention."""
    from task_governance_tool.debug_log import aggregate
    with aggregate(run_git_stream, unit='bytes') as measurement:

        try:
            process = call_git_reader(subprocess.Popen,
                [*safe_git_command(repo), *arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                env=safe_git_environment(),
                unavailable=GitSnapshotUnavailable(code, message, field),
            )
        except (OSError, subprocess.SubprocessError):
            raise snapshot_error(code, message, field) from GitSnapshotUnavailable(code, message, field)

        digest = hashlib.sha256()
        byte_count = 0
        reader_error: Exception | None = None
        stdout_failure: OSError | ValueError | None = None

        def read_stdout() -> None:
            nonlocal byte_count, reader_error, stdout_failure
            try:
                assert process.stdout is not None
                while True:
                    try:
                        chunk = process.stdout.read(GIT_STREAM_CHUNK_SIZE)
                    except (OSError, ValueError) as exc:
                        stdout_failure = exc
                        raise
                    if not chunk:
                        break
                    byte_count += len(chunk)
                    digest.update(chunk)
                    consume(chunk)
            except Exception as exc:  # Propagated on the calling thread below.
                reader_error = exc
                try:
                    process.kill()
                except OSError:
                    pass

        reader = threading.Thread(
            target=read_stdout,
            name="taskgov-git-stdout",
            daemon=True,
        )
        reader.start()
        timed_out = False
        cleanup_incomplete = False
        try:
            returncode = process.wait(timeout=GIT_COMMAND_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            timed_out = True
            measurement.mark('deadline')
            try:
                process.kill()
            except OSError:
                pass
            try:
                returncode = process.wait(timeout=GIT_TERMINATION_GRACE_SECONDS)
            except (OSError, subprocess.SubprocessError):
                cleanup_incomplete = True
                returncode = -1
        except (OSError, subprocess.SubprocessError):
            cleanup_incomplete = True
            returncode = -1
            try:
                process.kill()
            except OSError:
                pass
        finally:
            reader.join(timeout=GIT_TERMINATION_GRACE_SECONDS)
            if reader.is_alive():
                cleanup_incomplete = True
                if process.stdout is not None:
                    try:
                        process.stdout.close()
                    except (OSError, ValueError):
                        pass
                reader.join(timeout=GIT_TERMINATION_GRACE_SECONDS)
            elif process.stdout is not None:
                try:
                    process.stdout.close()
                except (OSError, ValueError):
                    cleanup_incomplete = True

        if cleanup_incomplete or reader.is_alive() or isinstance(stdout_failure, ValueError):
            # Preserve the failed observation without authorizing a retry after incomplete cleanup.
            raise snapshot_error(code, message, field) from GitSnapshotUnavailable(code, message, field)
        if timed_out or stdout_failure is not None:
            raise record_unavailable_git_read(GitSnapshotUnavailable(code, message, field)) from stdout_failure
        if reader_error is not None:
            # A rejected record can itself stop Git. Once cleanup is confirmed,
            # preserve the parser's diagnosis ahead of that nonzero exit.
            if isinstance(reader_error, (OSError, ValueError)):
                raise snapshot_error(code, message, field) from reader_error
            raise reader_error
        if returncode != 0:
            raise GitSnapshotError(code, message, field, exit_status=returncode)
        measurement.count(byte_count)
        return GitStreamIdentity(
            byte_count=byte_count,
            digest="sha256:" + digest.hexdigest(),
        )


def run_git_bytes(
    repo: Path,
    arguments: list[str],
    *,
    code: str = "invalid_review_evidence",
    field: str = "review_target_value",
    message: str = "Git snapshot data could not be read safely",
    output_limit: int = GIT_CAPTURE_BYTE_LIMIT,
) -> bytes:
    if (
        isinstance(output_limit, bool)
        or not isinstance(output_limit, int)
        or output_limit < 0
    ):
        raise ValueError("output_limit must be a non-negative integer")
    payload = bytearray()

    def collect(chunk: bytes) -> None:
        if len(payload) > output_limit - len(chunk):
            raise snapshot_error(code, message, field)
        payload.extend(chunk)

    run_git_stream(
        repo,
        arguments,
        collect,
        code=code,
        field=field,
        message=message,
    )
    return bytes(payload)


def validate_object_id(
    value: bytes,
    *,
    code: str,
    field: str,
    message: str,
) -> bytes:
    if not OBJECT_ID_BYTES.fullmatch(value) or set(value) == {ord("0")}:
        raise snapshot_error(code, message, field)
    return value


def validate_entries(
    entries: list[GitSnapshotEntry],
    *,
    code: str = "invalid_review_evidence",
    field: str = "review_target_value",
    message: str = "Git snapshot contains unsupported repository entries",
    object_id_length: int | None = None,
) -> list[GitSnapshotEntry]:
    ordered = sorted(entries, key=lambda entry: entry.path)
    if any(
        not entry.path
        or entry.mode not in INDEX_LEAF_MODES
        or (
            object_id_length is not None
            and len(entry.object_id) != object_id_length
        )
        for entry in ordered
    ):
        raise snapshot_error(code, message, field)
    for entry in ordered:
        validate_object_id(
            entry.object_id,
            code=code,
            field=field,
            message=message,
        )
    if any(
        left.path == right.path
        for left, right in zip(ordered, ordered[1:])
    ):
        raise snapshot_error(code, message, field)
    return ordered


def split_nul_records(
    payload: bytes,
    *,
    code: str,
    field: str,
    message: str,
) -> list[bytes]:
    if not payload:
        return []
    if not payload.endswith(b"\0"):
        raise snapshot_error(code, message, field)
    records = payload[:-1].split(b"\0")
    if any(not record for record in records):
        raise snapshot_error(code, message, field)
    return records


def parse_raw_diff_paths(payload: bytes) -> tuple[bytes, ...]:
    records = split_nul_records(
        payload,
        code="invalid_review_evidence",
        field="review_target_value",
        message="Git snapshot change output is malformed",
    )
    if len(records) % 2 != 0:
        raise snapshot_error(
            "invalid_review_evidence",
            "Git snapshot change output is malformed",
            "review_target_value",
        )
    paths: list[bytes] = []
    for index in range(0, len(records), 2):
        metadata, path = records[index : index + 2]
        if RAW_DIFF_HEADER.fullmatch(metadata) is None or not path:
            raise snapshot_error(
                "invalid_review_evidence",
                "Git snapshot change output is malformed",
                "review_target_value",
            )
        paths.append(path)
    return tuple(paths)


def _parse_index_header(
    record: bytes,
    *,
    object_id_length: int | None,
    code: str,
    field: str,
    message: str,
) -> tuple[GitSnapshotEntry, bytes, bool]:
    try:
        metadata, path = record.split(b"\t", 1)
    except ValueError as exc:
        raise snapshot_error(code, message, field) from exc
    match = INDEX_HEADER.fullmatch(metadata)
    if match is None or not path:
        raise snapshot_error(code, message, field)
    mode = match.group("mode")
    object_id = match.group("object_id")
    stage = match.group("stage")
    sparse = mode in SPARSE_DIRECTORY_MODES
    if (
        (object_id_length is not None and len(object_id) != object_id_length)
        or not object_id.strip(b"0")
        or (not sparse and mode not in INDEX_LEAF_MODES)
        or (sparse and stage != b"0")
    ):
        raise snapshot_error(code, message, field)
    return GitSnapshotEntry(mode=mode, object_id=object_id, path=path), stage, sparse


def _parse_index_record(
    record: bytes,
    *,
    object_id_length: int | None = None,
    code: str,
    field: str,
    message: str,
) -> GitSnapshotEntry:
    entry, stage, sparse = _parse_index_header(
        record, object_id_length=object_id_length, code=code, field=field, message=message,
    )
    # Only a complete record can prove that a stage-zero snapshot changed.
    # Intent-to-add is established independently by the two diff-index views.
    if sparse != entry.path.endswith(b"/"):
        raise snapshot_error(code, message, field)
    if stage != b"0":
        raise GitSnapshotMismatch(
            code,
            (
                "Git snapshot requires a fully merged stage-0 index"
                if code == "invalid_review_evidence"
                else message
            ),
            field,
        )
    if sparse:
        raise GitSnapshotMismatch(
            code,
            (
                "Git snapshot does not support sparse-directory index entries"
                if code == "invalid_review_evidence"
                else message
            ),
            field,
        )
    return entry


def parse_index_entries(payload: bytes) -> list[GitSnapshotEntry]:
    entries = [
        _parse_index_record(
            record,
            code="invalid_review_evidence",
            field="review_target_value",
            message="Git index snapshot output is malformed",
        )
        for record in split_nul_records(
            payload,
            code="invalid_review_evidence",
            field="review_target_value",
            message="Git index snapshot output is malformed",
        )
    ]
    return validate_entries(entries)


def _parse_tree_record(
    record: bytes,
    *,
    code: str,
    field: str,
    message: str,
) -> GitSnapshotEntry:
    try:
        metadata, path = record.split(b"\t", 1)
    except ValueError as exc:
        raise snapshot_error(code, message, field) from exc
    match = TREE_HEADER.fullmatch(metadata)
    if match is None or not path:
        raise snapshot_error(code, message, field)
    mode = match.group("mode")
    object_type = match.group("object_type")
    object_id = match.group("object_id")
    expected_type = b"commit" if mode == b"160000" else b"blob"
    if mode not in INDEX_LEAF_MODES or object_type != expected_type:
        raise snapshot_error(
            code,
            (
                "completion commit tree contains an unsupported entry"
                if code == "review_target_mismatch"
                else message
            ),
            field,
        )
    return GitSnapshotEntry(
        mode=mode,
        object_id=validate_object_id(
            object_id,
            code=code,
            field=field,
            message=(
                "completion commit tree contains an unsupported object"
                if code == "review_target_mismatch"
                else message
            ),
        ),
        path=path,
    )


def parse_tree_entries(payload: bytes) -> list[GitSnapshotEntry]:
    entries = [
        _parse_tree_record(
            record,
            code="review_target_mismatch",
            field="completion_revision",
            message="completion commit tree output is malformed",
        )
        for record in split_nul_records(
            payload,
            code="review_target_mismatch",
            field="completion_revision",
            message="completion commit tree output is malformed",
        )
    ]
    return validate_entries(
        entries,
        code="review_target_mismatch",
        field="completion_revision",
        message="completion commit tree cannot match the reviewed snapshot",
    )


def manifest_fingerprint(
    base_revision: str,
    entries: list[GitSnapshotEntry],
) -> str:
    if (
        not FULL_GIT_OBJECT_ID.fullmatch(base_revision)
        or set(base_revision) == {"0"}
    ):
        raise snapshot_error(
            "invalid_review_evidence",
            "Git snapshot base revision is not a canonical commit ID",
            "review_target_base_revision",
        )
    manifest = bytearray(MANIFEST_PREFIX)
    manifest.extend(base_revision.encode("ascii"))
    manifest.append(0)
    for entry in validate_entries(
        entries,
        object_id_length=len(base_revision),
    ):
        manifest.extend(entry.mode)
        manifest.append(0)
        manifest.extend(entry.object_id)
        manifest.append(0)
        manifest.extend(entry.path)
        manifest.append(0)
    return "sha256:" + hashlib.sha256(manifest).hexdigest()


class _NulRecordStream:
    def __init__(
        self,
        *,
        record_byte_limit: int,
        overflow_error: Callable[[], Exception] | None,
        validate_header: Callable[[bytes], object],
        consume_record: Callable[[bytes], None],
        incomplete_error: Callable[[], Exception],
    ) -> None:
        self._record_byte_limit = record_byte_limit
        self._overflow_error = overflow_error
        self._validate_header = validate_header
        self._consume_record = consume_record
        self._incomplete_error = incomplete_error
        self._pending = bytearray()

    def consume(self, chunk: bytes) -> None:
        start = 0
        while True:
            end = chunk.find(b"\0", start)
            segment = chunk[start:] if end < 0 else chunk[start:end]
            remaining = self._record_byte_limit - len(self._pending)
            if len(segment) > remaining:
                if self._overflow_error is None:
                    raise self._incomplete_error()
                # Only a valid header justifies attributing excess bytes to the path.
                # Never publish a truncated entry or inspect its path suffix.
                self._pending.extend(segment[:remaining])
                self._validate_header(bytes(self._pending))
                raise self._overflow_error()
            self._pending.extend(segment)
            if end < 0:
                return
            record = bytes(self._pending)
            self._pending.clear()
            self._consume_record(record)
            start = end + 1

    def finish(self) -> None:
        if self._pending:
            raise self._incomplete_error()


def _stream_parse_error(code: str, field: str, message: str) -> GitSnapshotError:
    return snapshot_error(code, message, field)


def stream_index_fingerprint(
    repo: Path,
    base_revision: str,
    *,
    code: str = "invalid_review_evidence",
    field: str = "review_target_value",
    message: str = "Git index snapshot output is malformed",
    record_byte_limit: int = GIT_RECORD_BYTE_LIMIT,
    record_overflow_error: Callable[[], Exception] | None = None,
    consume_entry: Callable[[GitSnapshotEntry], None] | None = None,
) -> GitIndexObservation:
    """Hash the governed project's stage-0 index in project-relative coordinates."""

    if (
        not FULL_GIT_OBJECT_ID.fullmatch(base_revision)
        or set(base_revision) == {"0"}
    ):
        raise snapshot_error(code, message, field)
    if (
        isinstance(record_byte_limit, bool)
        or not isinstance(record_byte_limit, int)
        or record_byte_limit <= 0
    ):
        raise ValueError("record_byte_limit must be a positive integer")

    fingerprint = hashlib.sha256()
    fingerprint.update(MANIFEST_PREFIX)
    fingerprint.update(base_revision.encode("ascii"))
    fingerprint.update(b"\0")
    entry_count = 0
    previous_path: bytes | None = None

    def on_record(record: bytes) -> None:
        nonlocal entry_count, previous_path
        entry = _parse_index_record(
            record,
            object_id_length=len(base_revision),
            code=code,
            field=field,
            message=message,
        )
        if previous_path is not None and previous_path >= entry.path:
            raise snapshot_error(code, message, field)
        previous_path = entry.path
        if consume_entry is not None:
            consume_entry(entry)
        fingerprint.update(entry.mode)
        fingerprint.update(b"\0")
        fingerprint.update(entry.object_id)
        fingerprint.update(b"\0")
        fingerprint.update(entry.path)
        fingerprint.update(b"\0")
        entry_count += 1

    parser = _NulRecordStream(
        record_byte_limit=record_byte_limit,
        overflow_error=record_overflow_error,
        validate_header=lambda prefix: _parse_index_header(
            prefix, object_id_length=len(base_revision), code=code, field=field, message=message,
        ),
        consume_record=on_record,
        incomplete_error=lambda: _stream_parse_error(code, field, message),
    )
    identity = run_git_stream(
        repo,
        [
            *_FS_MONITOR_DISABLED,
            "ls-files",
            "--cached",
            "--stage",
            "--sparse",
            "-z",
            "--",
        ],
        parser.consume,
        code=code,
        field=field,
        message=message,
    )
    parser.finish()
    return GitIndexObservation(
        identity=identity,
        fingerprint="sha256:" + fingerprint.hexdigest(),
        entry_count=entry_count,
    )


def staged_material_matches_earlier(
    repo: Path, *, base_revision: str, fingerprint: str,
    earlier: list[tuple[str, str]],
) -> bool:
    """Compare one current stage-0 stream with earlier snapshots across bases."""
    hashers = {}
    for base, _value in earlier:
        manifest_fingerprint(base, [])  # Retain the canonical base validation.
        if len(base) != len(base_revision):
            raise snapshot_error("invalid_review_evidence", "Git object formats differ", "review_target_value")
        if base not in hashers:
            hashers[base] = hashlib.sha256(MANIFEST_PREFIX + base.encode("ascii") + b"\0")

    def consume(entry):
        record = b"\0".join((entry.mode, entry.object_id, entry.path)) + b"\0"
        for hasher in hashers.values():
            hasher.update(record)

    observed = stream_index_fingerprint(repo, base_revision, consume_entry=consume)
    if observed.fingerprint != fingerprint:
        raise GitSnapshotMismatch("review_target_mismatch", "Git index changed during material comparison",
                                  "review_target_value")
    return any("sha256:" + hashers[base].hexdigest() == value for base, value in earlier)


def stream_tree_entries(
    repo: Path,
    tree_id: str,
    *,
    object_id_length: int,
    code: str = "review_target_mismatch",
    field: str = "completion_revision",
    message: str = "completion commit tree output is malformed",
    record_byte_limit: int = GIT_RECORD_BYTE_LIMIT,
    record_overflow_error: Callable[[], Exception] | None = None,
    consume_entry: Callable[[GitSnapshotEntry], None] | None = None,
) -> GitTreeObservation:
    """Validate a Git-root tree's governed subtree, using project-relative paths."""

    if object_id_length not in {40, 64}:
        raise snapshot_error(code, message, field)
    if (
        isinstance(record_byte_limit, bool)
        or not isinstance(record_byte_limit, int)
        or record_byte_limit <= 0
    ):
        raise ValueError("record_byte_limit must be a positive integer")
    entry_count = 0
    previous_path: bytes | None = None

    def parse_entry(record: bytes) -> GitSnapshotEntry:
        entry = _parse_tree_record(
            record,
            code=code,
            field=field,
            message=message,
        )
        if len(entry.object_id) != object_id_length:
            raise snapshot_error(code, message, field)
        return entry

    def on_record(record: bytes) -> None:
        nonlocal entry_count, previous_path
        entry = parse_entry(record)
        if previous_path is not None and previous_path >= entry.path:
            raise snapshot_error(code, message, field)
        previous_path = entry.path
        if consume_entry is not None:
            consume_entry(entry)
        entry_count += 1

    parser = _NulRecordStream(
        record_byte_limit=record_byte_limit,
        overflow_error=record_overflow_error,
        validate_header=parse_entry,
        consume_record=on_record,
        incomplete_error=lambda: _stream_parse_error(code, field, message),
    )
    identity = run_git_stream(
        repo,
        [
            *_FS_MONITOR_DISABLED,
            "ls-tree",
            "-r",
            "-z",
            "--no-abbrev",
            tree_id,
            "--",
        ],
        parser.consume,
        code=code,
        field=field,
        message=message,
    )
    parser.finish()
    return GitTreeObservation(identity=identity, entry_count=entry_count)


def read_intent_to_add_views(repo: Path, base_revision: str) -> tuple[bytes, bytes]:
    common = [
        *_FS_MONITOR_DISABLED,
        "diff-index",
        "--relative",
        "--cached",
        "--raw",
        "-z",
        "--no-abbrev",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
    ]
    visible = run_git_bytes(
        repo,
        [*common, "--ita-visible-in-index", base_revision, "--"],
    )
    invisible = run_git_bytes(
        repo,
        [*common, "--ita-invisible-in-index", base_revision, "--"],
    )
    return visible, invisible


def require_matching_intent_views(visible: bytes, invisible: bytes) -> None:
    if visible != invisible:
        # Only two complete, well-formed Git observations establish a mismatch.
        parse_raw_diff_paths(visible)
        parse_raw_diff_paths(invisible)
        raise GitSnapshotMismatch(
            "invalid_review_evidence",
            "Git snapshot does not support intent-to-add index entries",
            "review_target_value",
        )


def capture_git_snapshot(repo: Path) -> GitSnapshot:
    try:
        base_before = resolve_git_commit(repo, "HEAD")
    except CompletionEvidenceError as exc:
        raise snapshot_error(exc.code, exc.message, "review_target_base_revision") from exc
    visible_before, invisible_before = read_intent_to_add_views(repo, base_before)
    index_before = stream_index_fingerprint(repo, base_before)
    try:
        base_after = resolve_git_commit(repo, "HEAD")
    except CompletionEvidenceError as exc:
        raise snapshot_error(exc.code, exc.message, "review_target_base_revision") from exc
    visible_after, invisible_after = read_intent_to_add_views(repo, base_after)
    index_after = stream_index_fingerprint(repo, base_after)
    if (
        base_before != base_after
        or visible_before != visible_after
        or invisible_before != invisible_after
        or index_before != index_after
    ):
        for view in (visible_before, invisible_before, visible_after, invisible_after):
            parse_raw_diff_paths(view)
        raise GitSnapshotMismatch(
            "invalid_review_evidence",
            "Git HEAD or index changed while the review snapshot was being captured",
            "review_target_value",
        )
    require_matching_intent_views(visible_before, invisible_before)
    return GitSnapshot(
        base_revision=base_before,
        fingerprint=index_before.fingerprint,
        entry_count=index_before.entry_count,
        changed_paths=parse_raw_diff_paths(visible_before),
    )


def parse_commit_tree_and_parents(
    payload: bytes,
    *,
    object_id_length: int,
    code: str = "review_target_mismatch",
    field: str = "completion_revision",
    message: str = "completion commit topology is unsupported",
) -> tuple[str, list[str]]:
    header = payload.split(b"\n\n", 1)[0]
    tree_ids: list[str] = []
    parent_ids: list[str] = []
    for line in header.split(b"\n"):
        key, _, value = line.partition(b" ")
        if key not in (b"tree", b"parent"):
            if line.startswith((b"tree\t", b"parent\t")):
                raise snapshot_error(code, message, field)
            continue
        if len(value) != object_id_length:
            raise snapshot_error(code, message, field)
        validate_object_id(value, code=code, message=message, field=field)
        ids = tree_ids if key == b"tree" else parent_ids
        ids.append(value.decode("ascii"))
    if len(tree_ids) != 1:
        raise snapshot_error(code, message, field)
    return tree_ids[0], parent_ids


def verify_git_snapshot_commit(
    repo: Path,
    revision: str,
    *,
    expected_base_revision: str,
    expected_fingerprint: str,
    git_validation: _SnapshotCommitValidation | None = None,
) -> GitSnapshot:
    try:
        return _verify_git_snapshot_commit(repo, revision,
            expected_base_revision=expected_base_revision,
            expected_fingerprint=expected_fingerprint, git_validation=git_validation)
    except BaseException:
        if type(git_validation) is _SnapshotCommitValidation:
            git_validation.clear()
        raise


def _verify_git_snapshot_commit(
    repo: Path, revision: str, *, expected_base_revision: str,
    expected_fingerprint: str, git_validation: _SnapshotCommitValidation | None,
) -> GitSnapshot:
    if git_validation is not None and (type(git_validation) is not _SnapshotCommitValidation
            or git_validation.thread != threading.get_ident()):
        raise snapshot_error("review_target_mismatch", "Git validation scope is invalid", "completion_revision")
    reusable = git_validation is not None and git_validation.active
    if (
        not FULL_GIT_OBJECT_ID.fullmatch(expected_base_revision)
        or set(expected_base_revision) == {"0"}
        or not SNAPSHOT_FINGERPRINT.fullmatch(expected_fingerprint)
    ):
        raise snapshot_error(
            "review_target_mismatch",
            "stored Git snapshot target is invalid",
            "review_target_value",
        )
    try:
        canonical_commit = resolve_git_commit(repo, revision)
    except CompletionEvidenceError as exc:
        raise snapshot_error(exc.code, exc.message, "completion_revision") from exc
    if len(canonical_commit) != len(expected_base_revision):
        raise snapshot_error("review_target_mismatch", "completion commit ID has the wrong width", "completion_revision")
    if (len(revision) == len(canonical_commit) and FULL_GIT_OBJECT_ID.fullmatch(revision)
            and revision != canonical_commit):
        raise GitSnapshotMismatch("review_target_mismatch", "completion commit identity changed", "completion_revision")
    commit_payload = run_git_bytes(
        repo,
        ["cat-file", "commit", canonical_commit],
        code="review_target_mismatch",
        field="completion_revision",
        message="completion commit could not be inspected",
    )
    tree_id, parent_ids = parse_commit_tree_and_parents(
        commit_payload, object_id_length=len(canonical_commit),
    )
    if len(parent_ids) != 1 or parent_ids[0] != expected_base_revision:
        raise GitSnapshotMismatch(
            "review_target_mismatch",
            "completion commit must have exactly the reviewed base as its parent",
            "completion_revision",
        )
    # Keep the independent validator's input/commit/topology error precedence.
    # Source proof is needed only before inspecting or sharing tree contents.
    source = _snapshot_source_identity(repo) if reusable else None
    # Full object IDs, actual source/scope, exact expectations and decoder rules
    # bind the value. Commit resolution/header reads remain fresh on every hit.
    key = (source, canonical_commit, tree_id, expected_base_revision,
           expected_fingerprint, MANIFEST_PREFIX, GIT_RECORD_BYTE_LIMIT,
           frozenset(INDEX_LEAF_MODES), frozenset(SPARSE_DIRECTORY_MODES))
    if reusable:
        if git_validation.key == key and git_validation.snapshot is not None:
            if run_git_bytes(repo, ["cat-file", "-t", tree_id],
                             code="review_target_mismatch", field="completion_revision",
                             message="completion commit tree output is malformed").strip() != b"tree":
                raise snapshot_error("review_target_mismatch", "completion tree is unavailable", "completion_revision")
            if source != _snapshot_source_identity(repo):
                raise snapshot_error("review_target_mismatch", "Git source identity changed", "completion_revision")
            return git_validation.snapshot
        git_validation.clear()
    # Hash every validated leaf without buffering the whole listing/manifest.
    # stream_tree_entries preserves the governed subtree, strict raw ordering,
    # object format, record bound and subprocess timeout/cleanup contract.
    digest = hashlib.sha256(MANIFEST_PREFIX + parent_ids[0].encode("ascii") + b"\0")

    def consume_entry(entry: GitSnapshotEntry) -> None:
        digest.update(entry.mode + b"\0" + entry.object_id + b"\0" + entry.path + b"\0")

    observation = stream_tree_entries(
        repo, tree_id, object_id_length=len(parent_ids[0]), consume_entry=consume_entry,
    )
    fingerprint = "sha256:" + digest.hexdigest()
    if fingerprint != expected_fingerprint:
        raise GitSnapshotMismatch(
            "review_target_mismatch",
            "completion commit tree does not match the reviewed Git snapshot",
            "completion_revision",
        )
    snapshot = GitSnapshot(
        base_revision=parent_ids[0],
        fingerprint=fingerprint,
        entry_count=observation.entry_count,
    )
    if reusable:
        if source != _snapshot_source_identity(repo):
            raise snapshot_error("review_target_mismatch", "Git source identity changed", "completion_revision")
        git_validation.key, git_validation.snapshot = key, snapshot
    return snapshot
