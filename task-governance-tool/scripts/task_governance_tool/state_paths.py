"""Bounded physical-filesystem primitives for canonical taskgov state.

These helpers deliberately expose no recursive deletion and no replacing
rename.  Callers must first reduce an operation to an explicit, validated set
of files and directories.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


STATE_PATH_FAILURE_MESSAGE = "project state could not be changed safely"
PACKAGE_DEPLOYMENT_DIRECTORY_NAME = "package-deployment"
_COPY_CHUNK_BYTES = 1024 * 1024

EVIDENCE_DIRECTORY_NAME = "evidence"
EVIDENCE_INDEX_FILENAME = "index.json"
EVIDENCE_BASELINE_FILENAME = "publication-baseline.json"
EVIDENCE_BASELINE_MAX_BYTES = 67_108_864 + 4096
EVIDENCE_BASELINE_TEMP_PREFIX = ".taskgov-evidence-baseline-"
EVIDENCE_BUNDLES_DIRECTORY_NAME = "bundles"
EVIDENCE_LOCK_FILENAME = "taskgov-evidence.lock"
EVIDENCE_INDEX_MAX_BYTES = 67_108_864
EVIDENCE_BUNDLE_MAX_BYTES = 16_777_216
EVIDENCE_MAX_BUNDLE_FILES = 100_000
_EVIDENCE_BUNDLE_FILENAME_PATTERN = re.compile(
    r"^tg_completion_evidence_bundle_[0-9a-f]{16}\.json$"
)
_EVIDENCE_INDEX_TEMP_FILENAME_PATTERN = re.compile(
    r"^\.taskgov-evidence-index-[a-z0-9_]{8}\.tmp$"
)


@dataclass
class _PathReadObservation:
    unavailable: bool = False


_path_read_observation = ContextVar("path_read_observation", default=None)


@contextmanager
def observe_path_read_availability(*, enabled):
    """Keep read failures visible to an opted-in caller across sanitized errors."""
    parent = _path_read_observation.get()
    observation = _PathReadObservation() if parent is not None or enabled else None
    token = _path_read_observation.set(observation)
    try:
        yield observation
    finally:
        _path_read_observation.reset(token)
        if parent is not None:
            parent.unavailable |= observation.unavailable


def unavailable_file_read(error):
    return (isinstance(error, OSError)
            and not isinstance(error, (FileNotFoundError, NotADirectoryError, IsADirectoryError))
            and error.errno != errno.ELOOP
            and (error.errno is not None or isinstance(error, (PermissionError, BlockingIOError, TimeoutError))))


def record_unavailable_path_read():
    observation = _path_read_observation.get()
    if observation is not None:
        observation.unavailable = True


def record_path_read_error(error):
    if unavailable_file_read(error):
        record_unavailable_path_read()


def observed_path_exists(path, *, follow_symlinks=True):
    """Retain probe uncertainty in opted-in reads without changing normal probes."""
    if _path_read_observation.get() is None:
        return path.exists() if follow_symlinks else os.path.lexists(path)
    inspect = path.stat if follow_symlinks else path.lstat
    try:
        inspect()
    except OSError as error:
        if unavailable_file_read(error):
            record_unavailable_path_read()
            raise
        return False
    return True
_EVIDENCE_BUNDLE_TEMP_FILENAME_PATTERN = re.compile(
    r"^\.taskgov-evidence-bundle-[a-z0-9_]{8}\.tmp$"
)


def evidence_relative_file_kind(relative_name: str) -> str | None:
    """Classify one exact POSIX name in the resolver-owned Evidence tree."""

    if relative_name == EVIDENCE_INDEX_FILENAME:
        return "index"
    if relative_name == EVIDENCE_BASELINE_FILENAME:
        return "baseline"
    if re.fullmatch(r"\.taskgov-evidence-baseline-[a-z0-9_]{8}\.tmp", relative_name):
        return "baseline_temporary"
    if relative_name == EVIDENCE_LOCK_FILENAME:
        return "lock"
    if _EVIDENCE_INDEX_TEMP_FILENAME_PATTERN.fullmatch(relative_name):
        return "index_temporary"
    bundle_prefix = f"{EVIDENCE_BUNDLES_DIRECTORY_NAME}/"
    if relative_name.startswith(bundle_prefix):
        basename = relative_name.removeprefix(bundle_prefix)
        if _EVIDENCE_BUNDLE_FILENAME_PATTERN.fullmatch(basename):
            return "bundle"
        if _EVIDENCE_BUNDLE_TEMP_FILENAME_PATTERN.fullmatch(basename):
            return "bundle_temporary"
    return None


@dataclass
class StatePathError(Exception):
    """One sanitized failure at the generated-state filesystem boundary."""

    code: str = "state_path_invalid"
    message: str = STATE_PATH_FAILURE_MESSAGE

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int
    size: int
    modified_ns: int


@dataclass(frozen=True)
class DirectoryIdentity:
    device: int
    inode: int


@dataclass(frozen=True)
class ValidatedFile:
    path: Path = field(repr=False)
    identity: FileIdentity
    sha256: str


@dataclass(frozen=True)
class ValidatedDirectory:
    path: Path = field(repr=False)
    identity: DirectoryIdentity


def _failure() -> StatePathError:
    return StatePathError()


def _is_reparse(details: os.stat_result) -> bool:
    attributes = getattr(details, "st_file_attributes", 0)
    return stat.S_ISLNK(details.st_mode) or bool(
        attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _file_identity(details: os.stat_result) -> FileIdentity:
    return FileIdentity(
        device=int(details.st_dev),
        inode=int(details.st_ino),
        size=int(details.st_size),
        modified_ns=int(details.st_mtime_ns),
    )


def _directory_identity(details: os.stat_result) -> DirectoryIdentity:
    return DirectoryIdentity(
        device=int(details.st_dev),
        inode=int(details.st_ino),
    )


def _lexical_key(path: Path) -> Path:
    if not path.is_absolute():
        raise _failure()
    return Path(os.path.normcase(os.path.normpath(str(path))))


def require_contained(
    path: Path,
    root: Path,
    *,
    allow_root: bool = False,
) -> Path:
    """Return an absolute lexical path only when it is under ``root``."""

    candidate = _lexical_key(Path(path))
    boundary = _lexical_key(Path(root))
    try:
        relative = candidate.relative_to(boundary)
    except ValueError as exc:
        raise _failure() from exc
    if not allow_root and not relative.parts:
        raise _failure()
    return Path(path)


def _lstat(path: Path) -> os.stat_result:
    try:
        return path.lstat()
    except OSError as exc:
        record_path_read_error(exc)
        raise _failure() from exc


def _assert_parent_chain(path: Path, root: Path) -> None:
    """Reject a link/reparse or non-directory in the existing parent chain."""

    require_contained(path, root, allow_root=True)
    boundary = Path(root)
    relative = _lexical_key(path).relative_to(_lexical_key(boundary))
    current = boundary
    candidates = [current]
    for component in relative.parts[:-1]:
        current /= component
        candidates.append(current)
    for candidate in candidates:
        details = _lstat(candidate)
        if _is_reparse(details) or not stat.S_ISDIR(details.st_mode):
            raise _failure()


def path_lexically_exists(path: Path) -> bool:
    """Observe the directory entry itself without following a link."""

    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        record_path_read_error(exc)
        raise _failure() from exc
    return True


def inspect_physical_directory(
    path: Path,
    *,
    root: Path | None = None,
) -> ValidatedDirectory:
    if root is not None:
        require_contained(path, root, allow_root=True)
        if path != root:
            _assert_parent_chain(path, root)
    details = _lstat(path)
    if _is_reparse(details) or not stat.S_ISDIR(details.st_mode):
        raise _failure()
    return ValidatedDirectory(Path(path), _directory_identity(details))


def inspect_physical_file(
    path: Path,
    *,
    root: Path,
    max_bytes: int | None = None,
) -> tuple[Path, FileIdentity]:
    require_contained(path, root)
    _assert_parent_chain(path, root)
    details = _lstat(path)
    identity = _file_identity(details)
    if (
        _is_reparse(details)
        or not stat.S_ISREG(details.st_mode)
        or identity.size < 0
        or (
            max_bytes is not None
            and (
                isinstance(max_bytes, bool)
                or not isinstance(max_bytes, int)
                or max_bytes < 0
                or identity.size > max_bytes
            )
        )
    ):
        raise _failure()
    return Path(path), identity


def create_physical_directory_exclusive(
    path: Path,
    *,
    root: Path,
) -> ValidatedDirectory:
    require_contained(path, root)
    _assert_parent_chain(path, root)
    try:
        path.mkdir()
    except OSError as exc:
        raise _failure() from exc
    try:
        return inspect_physical_directory(path, root=root)
    except Exception:
        with suppress(OSError):
            path.rmdir()
        raise


def _open_no_follow(path: Path, flags: int, mode: int | None = None) -> int:
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        if mode is None:
            return os.open(path, flags)
        return os.open(path, flags, mode)
    except OSError as exc:
        if not flags & (os.O_WRONLY | os.O_RDWR):
            record_path_read_error(exc)
        raise _failure() from exc


def _write_all(descriptor: int, data: bytes) -> None:
    from task_governance_tool.debug_log import aggregate
    with aggregate(_write_all, unit='bytes') as measurement:
        measurement.count(0)
        offset = 0
        while offset < len(data):
            try:
                written = os.write(descriptor, data[offset:])
            except OSError as exc:
                raise _failure() from exc
            if written <= 0:
                raise _failure()
            offset += written
            measurement.count(written)


def _same_file_identity(path: Path, identity: FileIdentity) -> bool:
    try:
        details = path.lstat()
    except OSError as exc:
        record_path_read_error(exc)
        return False
    return (
        not _is_reparse(details)
        and stat.S_ISREG(details.st_mode)
        and _file_identity(details) == identity
    )


def _same_file_object(path: Path, identity: FileIdentity) -> bool:
    """Compare only the stable object identity for failed-create cleanup."""

    try:
        details = path.lstat()
    except OSError:
        return False
    observed = _file_identity(details)
    return (
        not _is_reparse(details)
        and stat.S_ISREG(details.st_mode)
        and (observed.device, observed.inode) == (identity.device, identity.inode)
    )


def _same_directory_identity(path: Path, identity: DirectoryIdentity) -> bool:
    try:
        details = path.lstat()
    except OSError:
        return False
    return (
        not _is_reparse(details)
        and stat.S_ISDIR(details.st_mode)
        and _directory_identity(details) == identity
    )


def _closed_created_file(path: Path, identity: FileIdentity, digest: str,
                         *, root: Path, max_bytes: int) -> ValidatedFile:
    """Share final adoption between direct creation and opaque file copying."""
    # Some filesystems finalize last-write time on handle close. Retain the
    # created object and every byte. Equal metadata is not proof that nobody
    # rewrote the bytes and restored the timestamp after the writer closed.
    if not _same_file_object(path, identity):
        raise _failure()
    published = hash_physical_file(path, root=root, expected_size=identity.size, max_bytes=max_bytes)
    if ((published.identity.device, published.identity.inode) != (identity.device, identity.inode)
            or published.sha256 != digest):
        raise _failure()
    return published


def create_exclusive_durable_file(
    path: Path,
    data: bytes,
    *,
    root: Path,
    max_bytes: int,
) -> ValidatedFile:
    """Create, fsync, and revalidate one absent physical regular file."""

    if (
        not isinstance(data, bytes)
        or not data
        or isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or max_bytes < 1
        or len(data) > max_bytes
    ):
        raise _failure()
    require_contained(path, root)
    _assert_parent_chain(path, root)
    if path_lexically_exists(path):
        raise _failure()

    descriptor: int | None = None
    created_identity: FileIdentity | None = None
    try:
        descriptor = _open_no_follow(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        details = os.fstat(descriptor)
        if _is_reparse(details) or not stat.S_ISREG(details.st_mode):
            raise _failure()
        created_identity = _file_identity(details)
        _write_all(descriptor, data)
        try:
            os.fsync(descriptor)
        except OSError as exc:
            raise _failure() from exc
        final_details = os.fstat(descriptor)
        final_identity = _file_identity(final_details)
        if (
            _is_reparse(final_details)
            or not stat.S_ISREG(final_details.st_mode)
            or final_identity.size != len(data)
        ):
            raise _failure()
        os.close(descriptor)
        descriptor = None
        return _closed_created_file(path, final_identity, hashlib.sha256(data).hexdigest(),
                                    root=root, max_bytes=max_bytes)
    except Exception:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)
        if created_identity is not None and _same_file_object(path, created_identity):
            with suppress(OSError):
                path.unlink()
        raise


def hash_physical_file(
    path: Path,
    *,
    root: Path,
    expected_size: int | None = None,
    max_bytes: int | None = None,
    descriptor_scope: ExitStack | None = None,
) -> ValidatedFile:
    """Hash and revalidate; an explicit scope may defer close past a SQLite lock.

    The caller must close its SQLite reader before closing descriptor_scope,
    including on failure. Shared file ownership additionally protects other
    product connections to that inode in this process.
    """
    from task_governance_tool.debug_log import aggregate
    from task_governance_tool.sqlite_file_access import file_reader
    with aggregate(hash_physical_file, unit='bytes') as measurement:
        measurement.count(0)

        _, before = inspect_physical_file(path, root=root, max_bytes=max_bytes)
        if expected_size is not None and (
            isinstance(expected_size, bool)
            or not isinstance(expected_size, int)
            or expected_size < 0
            or before.size != expected_size
        ):
            raise _failure()
        reader_scope = None
        digest = hashlib.sha256()
        observed = 0
        try:
            reader_scope = file_reader(path)
            try:
                reader = reader_scope.__enter__()
            except OSError as exc:
                record_path_read_error(exc)
                raise _failure() from exc
            descriptor = reader.descriptor
            opened = os.fstat(descriptor)
            if _file_identity(opened) != before:
                raise _failure()
            while True:
                try:
                    chunk = reader.read(_COPY_CHUNK_BYTES)
                except OSError as exc:
                    record_path_read_error(exc)
                    raise _failure() from exc
                if not chunk:
                    break
                observed += len(chunk)
                measurement.count(len(chunk))
                if observed > before.size:
                    raise _failure()
                digest.update(chunk)
            after_open = _file_identity(os.fstat(descriptor))
            if observed != before.size or after_open != before:
                raise _failure()
        finally:
            if reader_scope is not None and descriptor_scope is not None:
                descriptor_scope.callback(reader_scope.__exit__, None, None, None)
            elif reader_scope is not None:
                with suppress(OSError):
                    reader_scope.__exit__(None, None, None)
        if not _same_file_identity(path, before):
            raise _failure()
        return ValidatedFile(
            path=Path(path),
            identity=before,
            sha256=digest.hexdigest(),
        )


def read_physical_file_bounded(
    path: Path,
    *,
    root: Path,
    max_bytes: int,
) -> tuple[bytes, ValidatedFile]:
    """Read one small physical file exactly and revalidate its directory entry."""
    from task_governance_tool.debug_log import aggregate
    with aggregate(read_physical_file_bounded, unit='bytes') as measurement:
        measurement.count(0)

        _, before = inspect_physical_file(path, root=root, max_bytes=max_bytes)
        descriptor: int | None = None
        chunks: list[bytes] = []
        observed = 0
        try:
            descriptor = _open_no_follow(path, os.O_RDONLY)
            if _file_identity(os.fstat(descriptor)) != before:
                raise _failure()
            while True:
                try:
                    chunk = os.read(
                        descriptor,
                        min(_COPY_CHUNK_BYTES, max_bytes + 1 - observed),
                    )
                except OSError as exc:
                    record_path_read_error(exc)
                    raise _failure() from exc
                if not chunk:
                    break
                observed += len(chunk)
                measurement.count(len(chunk))
                if observed > max_bytes or observed > before.size:
                    measurement.mark('limit')
                    raise _failure()
                chunks.append(chunk)
            if observed != before.size or _file_identity(os.fstat(descriptor)) != before:
                raise _failure()
        finally:
            if descriptor is not None:
                with suppress(OSError):
                    os.close(descriptor)
        if not _same_file_identity(path, before):
            raise _failure()
        data = b"".join(chunks)
        return (
            data,
            ValidatedFile(
                path=Path(path),
                identity=before,
                sha256=hashlib.sha256(data).hexdigest(),
            ),
        )


def copy_physical_file_exclusive(
    source: ValidatedFile,
    destination: Path,
    *,
    source_root: Path,
    destination_root: Path,
    max_bytes: int,
) -> ValidatedFile:
    """Copy validated bytes to an absent file without preserving path metadata."""

    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or max_bytes < 0
        or source.identity.size > max_bytes
    ):
        raise _failure()
    require_contained(source.path, source_root)
    require_contained(destination, destination_root)
    _assert_parent_chain(source.path, source_root)
    _assert_parent_chain(destination, destination_root)
    if not _same_file_identity(source.path, source.identity):
        raise _failure()
    if path_lexically_exists(destination):
        raise _failure()

    source_descriptor: int | None = None
    destination_descriptor: int | None = None
    destination_identity: FileIdentity | None = None
    digest = hashlib.sha256()
    observed = 0
    try:
        source_descriptor = _open_no_follow(source.path, os.O_RDONLY)
        if _file_identity(os.fstat(source_descriptor)) != source.identity:
            raise _failure()
        destination_descriptor = _open_no_follow(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        created = os.fstat(destination_descriptor)
        if _is_reparse(created) or not stat.S_ISREG(created.st_mode):
            raise _failure()
        destination_identity = _file_identity(created)
        while True:
            try:
                chunk = os.read(source_descriptor, _COPY_CHUNK_BYTES)
            except OSError as exc:
                raise _failure() from exc
            if not chunk:
                break
            observed += len(chunk)
            if observed > max_bytes or observed > source.identity.size:
                raise _failure()
            digest.update(chunk)
            _write_all(destination_descriptor, chunk)
        if (
            observed != source.identity.size
            or digest.hexdigest() != source.sha256
            or _file_identity(os.fstat(source_descriptor)) != source.identity
        ):
            raise _failure()
        try:
            os.fsync(destination_descriptor)
        except OSError as exc:
            raise _failure() from exc
        destination_identity = _file_identity(os.fstat(destination_descriptor))
        if destination_identity.size != observed:
            raise _failure()
        os.close(source_descriptor)
        source_descriptor = None
        os.close(destination_descriptor)
        destination_descriptor = None
        published = _closed_created_file(destination, destination_identity, source.sha256,
                                         root=destination_root, max_bytes=max_bytes)
        if not _same_file_identity(source.path, source.identity):
            raise _failure()
        return published
    except Exception:
        for descriptor in (source_descriptor, destination_descriptor):
            if descriptor is not None:
                with suppress(OSError):
                    os.close(descriptor)
        if (
            destination_identity is not None
            and _same_file_object(destination, destination_identity)
        ):
            with suppress(OSError):
                destination.unlink()
        raise


def unlink_validated_file(file: ValidatedFile, *, root: Path) -> None:
    require_contained(file.path, root)
    _assert_parent_chain(file.path, root)
    if not _same_file_identity(file.path, file.identity):
        raise _failure()
    try:
        file.path.unlink()
    except OSError as exc:
        raise _failure() from exc


def rmdir_validated_directory(
    directory: ValidatedDirectory,
    *,
    root: Path,
) -> None:
    require_contained(directory.path, root)
    _assert_parent_chain(directory.path, root)
    if not _same_directory_identity(directory.path, directory.identity):
        raise _failure()
    try:
        directory.path.rmdir()
    except OSError as exc:
        raise _failure() from exc


def rmdir_if_empty(path: Path, *, root: Path) -> bool:
    """Remove one physical directory when empty; preserve a non-empty one."""

    if not path_lexically_exists(path):
        return True
    directory = inspect_physical_directory(path, root=root)
    try:
        path.rmdir()
    except OSError as exc:
        if exc.errno in {errno.ENOTEMPTY, errno.EEXIST}:
            return False
        raise _failure() from exc
    return True


def remove_explicit_files_and_directories(
    *,
    root: Path,
    files: Iterable[ValidatedFile],
    directories_deepest_first: Iterable[ValidatedDirectory],
    max_files: int = 32,
    max_directories: int = 3,
) -> None:
    """Delete exactly the caller-validated entries, never a recursive tree."""

    selected_files = tuple(files)
    selected_directories = tuple(directories_deepest_first)
    if (
        isinstance(max_files, bool)
        or isinstance(max_directories, bool)
        or not isinstance(max_files, int)
        or not isinstance(max_directories, int)
        or max_files < 0
        or max_directories < 0
        or len(selected_files) > max_files
        or len(selected_directories) > max_directories
        or len({str(_lexical_key(item.path)) for item in selected_files})
        != len(selected_files)
        or len({str(_lexical_key(item.path)) for item in selected_directories})
        != len(selected_directories)
    ):
        raise _failure()
    for file in selected_files:
        unlink_validated_file(file, root=root)
    for directory in selected_directories:
        rmdir_validated_directory(directory, root=root)
