"""Shared bounded handoff transport and pure Packet/result validation.

Callers own admission, live-state checks and effects. These operations never
repair input, register evidence, infer permission or retry an uncertain write.
"""

import json
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .completion import safe_git_command, safe_git_environment
from .review_handoff_git_inputs import GitCheckoutStorageChanged, GitInputsUnavailable, observe_git_ignore_inputs
from .review_handoff_scope import observe_report_file_read, record_ignore_failure
from .review_results import decode_review_results, normalize_review_results, review_result_template
from .reviews import REVIEW_TARGET_KINDS, validate_stored_review_target
from .state_paths import path_lexically_exists
from .strict_path import resolve_strict_path
from .task_values import (SQLITE_INT64_MAX, reject_private_or_raw_content,
                          validate_legacy_m19_7_stored_text, validate_text)
from .verification_declaration import verification_requirement
from . import review_session_transport as session_transport


PACKET_LIMIT = 32768
_admitted_ignore = ContextVar("admitted_handoff_ignore", default=None)
_observed_handoff_read = ContextVar("observed_handoff_read", default=None)


_PACKET_KEYS = {
    "task", "contract", "review_target", "changed_paths_available", "changed_paths",
    "changed_paths_total", "changed_paths_truncated", "review_focus", "required_output",
    "result_template", "result_instructions", "receipt_command",
}


RESERVED_DIRECTORY = "handoff_directory_reserved"
RESERVED_DIRECTORY_ACTION = (
    "以前の検証試行がこのレビュー保存先名を予約しています。受付済みの元試行を復旧する場合は元の受付を再提示してください。"
    "新しい試行には許可済みで未使用の別の保存先名を選んでください。"
)


class HandoffError(Exception):
    def __init__(self, code="handoff_invalid_input"):
        self.code = code


class HandoffIgnoreUnavailable(HandoffError):
    """Git could not determine whether the handoff path is ignored."""


class HandoffCheckoutStorageChanged(HandoffIgnoreUnavailable):
    """A checkout-based permission must be observed again before writing."""


def fail(code="handoff_invalid_input"):
    raise HandoffError(code)


def file_identity(details, *, change_time=False):
    # Windows Python exposes different ctime meanings through lstat/fstat.
    # Compare ctime only between observations using the same API; cross-API
    # checks retain object identity, mode, links, size and nanosecond mtime.
    return (details.st_dev, details.st_ino, details.st_mode, details.st_nlink,
            details.st_size, details.st_mtime_ns) + ((details.st_ctime_ns,) if change_time else ())


def require_physical(details, *, directory=False):
    if (stat.S_ISLNK(details.st_mode)
            or getattr(details, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            or not (stat.S_ISDIR if directory else stat.S_ISREG)(details.st_mode)
            or (not directory and details.st_nlink != 1)):
        fail("handoff_path_unsafe")


@observe_report_file_read()
def observe_parents(path):
    """Observe the whole existing physical ancestor chain, including repo ancestors."""
    observed = []
    for parent in reversed(path.parents):
        details = parent.lstat()
        require_physical(details, directory=True)
        observed.append((parent, details.st_dev, details.st_ino))
    return observed


def check_parents(observed):
    for parent, device, inode in observed:
        details = parent.lstat()
        require_physical(details, directory=True)
        if (details.st_dev, details.st_ino) != (device, inode):
            fail("handoff_file_changed")


def original_absent(path):
    """Establish absence only under unchanged, readable physical parents."""
    parents = observe_parents(path)
    absent = not path_lexically_exists(path)
    check_parents(parents)
    return absent


def relative_path(repo, supplied):
    # Portable project-relative names only: no ADS, device names, traversal,
    # reserved state/package areas or invisible path spellings.
    reject_private_or_raw_content("review_result_path", supplied)
    if (not supplied or len(supplied.encode("utf-8")) > 4096
            or "\\" in supplied or any(ord(c) < 32 for c in supplied)):
        fail("handoff_path_unsafe")
    parts = supplied.split("/")
    reserved = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
    if any(not p or p in {".", ".."} or p.endswith((".", " "))
           or any(c in p for c in ':*?"<>|') or p.split(".")[0].lower() in reserved for p in parts):
        fail("handoff_path_unsafe")
    if parts[0].lower() in {".git", ".agents", ".codex", ".taskgov", "task-governance-tool"}:
        fail("handoff_path_unsafe")
    return repo.joinpath(*parts)


def same_handoff_directory(repo, left, right):
    """Compare destinations without creating a directory or changing saved spelling."""
    if left == right or os.name != "nt":
        return left == right
    left_parts = relative_path(repo, left).relative_to(repo).parts
    right_parts = relative_path(repo, right).relative_to(repo).parts
    if len(left_parts) != len(right_parts):
        return False

    parent = repo
    for index, (left_name, right_name) in enumerate(zip(left_parts, right_parts, strict=True)):
        left_path = parent / left_name
        left_details = _directory_entry(left_path)
        right_details = left_details if left_name == right_name else _directory_entry(parent / right_name)
        if left_details is None and right_details is None:
            left_suffix, right_suffix = left_parts[index:], right_parts[index:]
            return left_suffix == right_suffix or _same_missing_windows_directory(parent, left_suffix, right_suffix)
        if left_details is None or right_details is None or not os.path.samestat(left_details, right_details):
            return False
        require_physical(left_details, directory=True)
        require_physical(right_details, directory=True)
        parent = left_path
    return True


def _directory_entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def destination_key(repo: Path, supplied: str) -> tuple[str, str]:
    """Return an indexed name group and its case distinctions in one observation.

    Keep the original spelling for replay. The key must survive creation of
    any missing directories, so physical IDs guard this read only.
    """
    if type(supplied) is not str:
        fail("handoff_path_unsafe")
    relative_path(repo, supplied + "/packet.json")
    names = supplied.split("/")
    observed = observe_parents(repo / "packet.json")
    parent = repo
    missing = None
    for name in names:
        entry = parent / name
        details = _directory_entry(entry)
        if details is None:
            missing = entry
            break
        require_physical(details, directory=True)
        observed.append((entry, details.st_dev, details.st_ino))
        parent = entry

    case_path = ""
    if os.name == "nt":
        if any(not inode for _, _, inode in observed):
            fail("handoff_path_unsafe")
        names, case_path = _windows_destination_names(repo, parent, names)
    check_parents(observed)
    if missing is not None and _directory_entry(missing) is not None:
        fail("handoff_file_changed")
    return "sha256:" + sha256("/".join(names).encode("utf-8")).hexdigest(), case_path


def distinct_case_paths(left: str, right: str) -> bool:
    """Within a group only a difference under two sensitive observations proves separation."""
    for a, b in zip(left.split("/"), right.split("/"), strict=True):
        if a != b:
            return bool(a and b)
    return False


def _windows_destination_names(repo, parent, names):
    # A reservation outlives any current assignment of a Windows short name.
    root = resolve_strict_path(repo)
    existing = resolve_strict_path(parent)
    depth = len(parent.parts) - len(repo.parts)
    if (existing.parts[:len(root.parts)] != root.parts or len(existing.parts) != len(root.parts) + depth
            or not os.path.samestat(existing.lstat(), parent.lstat())):
        fail("handoff_path_unsafe")
    folded = [_windows_ordinal_upper(name) for name in names]
    canonical = existing.parts[len(root.parts):]
    if folded[:depth] != [_windows_ordinal_upper(name) for name in canonical]:
        fail("handoff_path_unsafe")
    relative_path(repo, "/".join((*canonical, *names[depth:])) + "/packet.json")
    # Even a literal short-looking name can become an alias after recreation.
    for name in names:
        stem, _, extension = name.partition(".")
        if (len(stem) <= 8 and len(extension) <= 3 and "." not in extension
                and re.search(r"~[0-9]+$", stem)):
            fail("handoff_path_unsafe")

    directory = root
    # The group must survive a change to any parent's case rule. Within
    # the group an empty component means this parent ignored case.
    case_names = []
    for index, name in enumerate(names):
        if index <= depth:  # Missing directories inherit the last existing parent's setting.
            sensitive = _windows_case_sensitive(directory)
        if sensitive and index < depth and name != canonical[index]:
            fail("handoff_path_unsafe")
        case_names.append(name if sensitive else "")
        directory /= name
    return folded, "/".join(case_names)


def _windows_ordinal_upper(name):
    """Match ordinal ignore-case without expanding characters or folding surrogate pairs."""
    if name.isascii():
        return name.upper()
    import ctypes
    from ctypes import wintypes

    convert = ctypes.WinDLL("kernel32", use_last_error=True).LCMapStringEx
    convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_int,
                        wintypes.LPWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM)
    convert.restype = ctypes.c_int
    unit = ctypes.create_unicode_buffer(1)
    result = []
    for char in name:
        if ord(char) > 0xffff:
            result.append(char)
            continue
        # LOCALE_NAME_INVARIANT, LCMAP_UPPERCASE, exactly one UTF-16 unit.
        if convert("", 0x200, char, 1, unit, 1, None, None, 0) != 1:
            raise ctypes.WinError(ctypes.get_last_error())
        result.append(unit[0])
    return "".join(result)


def _windows_case_sensitive(parent):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    read_info = kernel.GetFileInformationByHandleEx
    read_info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    read_info.restype = wintypes.BOOL

    path = str(parent)
    if not path.startswith("\\\\?\\"):
        path = "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path
    # FILE_READ_ATTRIBUTES, share all, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT.
    handle = create(path, 0x80, 7, None, 3, 0x02000000 | 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        flags = wintypes.DWORD()
        if not read_info(handle, 23, ctypes.byref(flags), ctypes.sizeof(flags)):  # FileCaseSensitiveInfo
            error = ctypes.get_last_error()
            if error not in (1, 50, 87):  # Filesystem or OS without per-directory case settings.
                raise ctypes.WinError(error)
        return bool(flags.value & 1)
    finally:
        close(handle)


def _same_missing_windows_directory(parent, left, right):
    import ctypes
    from ctypes import wintypes

    if _windows_case_sensitive(parent):
        return False
    compare = ctypes.WinDLL("kernel32", use_last_error=True).CompareStringOrdinal
    compare.argtypes = (wintypes.LPCWSTR, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int, wintypes.BOOL)
    compare.restype = ctypes.c_int
    equivalent = compare("/".join(left), -1, "/".join(right), -1, True)
    if not equivalent:
        raise ctypes.WinError(ctypes.get_last_error())
    return equivalent == 2  # CSTR_EQUAL


def require_ignored(repo, supplied, *, require_observed_git=False):
    _observe_ignore_group(repo, (supplied,))
    admitted = _admitted_ignore.get()
    if admitted is not None:
        admitted.require(repo, (supplied,))
        return
    # --no-index is intentionally absent: tracked paths must not qualify.
    try:
        result = subprocess.run(
            [*safe_git_command(repo), "-c", "core.fsmonitor=false", "check-ignore", "--quiet", "--", supplied],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=2, shell=False, env=safe_git_environment(), check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        record_ignore_failure(observed=False)
        if require_observed_git:
            raise HandoffIgnoreUnavailable("handoff_ignore_required") from exc
        raise
    if result.returncode != 0:
        record_ignore_failure(observed=result.returncode == 1)
        if require_observed_git and result.returncode != 1:
            raise HandoffIgnoreUnavailable("handoff_ignore_required")
        fail("handoff_ignore_required")


def ignore_inputs(repo, names, *, branch=None, references=(), protected_index=None, revision_bound=False,
                  include_merge=False):
    """Keep permission discovery outside a short handoff writer."""
    try:
        return observe_git_ignore_inputs(repo, tuple(relative_path(repo, name.removesuffix("/")) for name in names),
                                         branch=branch, references=references, protected_index=protected_index,
                                         revision_bound=revision_bound, include_merge=include_merge)
    except GitInputsUnavailable as exc:
        _ignore_observation_unavailable(exc)


def confirm_ignore_observation(observation):
    try:
        return observation.after_git()
    except GitInputsUnavailable as exc:
        _ignore_observation_unavailable(exc)


def require_current_ignore(observation):
    try:
        if observation.unchanged():
            return
    except GitInputsUnavailable as exc:
        _ignore_observation_unavailable(exc)
    _ignore_observation_unavailable()


def _ignore_observation_unavailable(error=None):
    record_ignore_failure(observed=False)
    kind = HandoffCheckoutStorageChanged if isinstance(error, GitCheckoutStorageChanged) else HandoffIgnoreUnavailable
    raise kind("handoff_ignore_required") from error


def _json_path(repo, supplied):
    path = relative_path(repo, supplied)
    if path.suffix.lower() != ".json":
        fail("handoff_path_unsafe")
    return path


def checked_path(repo, supplied, *, require_observed_git=False):
    path = _json_path(repo, supplied)
    parents = observe_parents(path)
    _observe_handoff_path(path, parents)
    require_ignored(repo, supplied, require_observed_git=require_observed_git)
    return path


def _checked_recovery_paths(repo, supplied, packet_parents):
    paths = tuple(_json_path(repo, name) for name in supplied)
    parents = {path: (device, inode) for path, device, inode in packet_parents}
    for path in paths:
        if path.parent in parents:
            continue
        for ancestor, device, inode in observe_parents(path):
            if parents.setdefault(ancestor, (device, inode)) != (device, inode):
                fail("handoff_file_changed")
    _require_recovery_ignored(repo, supplied)
    return paths, tuple((parent, *identity) for parent, identity in parents.items())


def _read_ignored_names(repo, supplied):
    names = tuple(name.encode("utf-8") for name in supplied)
    request = b"\0".join(names) + b"\0"
    try:
        result = subprocess.run(
            [*safe_git_command(repo), "-c", "core.fsmonitor=false", "check-ignore", "--stdin", "-z"],
            input=request, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2,
            shell=False, env=safe_git_environment(), check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        record_ignore_failure(observed=False)
        raise HandoffIgnoreUnavailable("handoff_ignore_required") from error
    if result.returncode == 0 and result.stdout == request:
        return frozenset(supplied)
    reported = result.stdout.removesuffix(b"\0").split(b"\0") if result.stdout else []
    if ((result.returncode == 1 and not reported)
            or (result.returncode == 0 and result.stdout.endswith(b"\0")
                and len(reported) < len(names) and set(reported) <= set(names))):
        return frozenset(name for name in supplied if name.encode("utf-8") in reported)
    record_ignore_failure(observed=False)
    raise HandoffIgnoreUnavailable("handoff_ignore_required")


def _require_recovery_ignored(repo, supplied):
    _observe_ignore_group(repo, supplied)
    admitted = _admitted_ignore.get()
    if admitted is not None:
        admitted.require(repo, supplied)
    elif _read_ignored_names(repo, supplied) != frozenset(supplied):
        record_ignore_failure(observed=True)
        fail("handoff_ignore_required")


@dataclass(frozen=True)
class AdmittedIgnore:
    repo: object
    inputs: object
    names: frozenset[str]
    ignored: frozenset[str]

    def require(self, repo, names):
        if repo != self.repo or not self.names.issuperset(names):
            record_ignore_failure(observed=False)
            raise HandoffIgnoreUnavailable("handoff_ignore_required")
        require_current_ignore(self.inputs)
        if not self.ignored.issuperset(names):
            record_ignore_failure(observed=True)
            fail("handoff_ignore_required")


def observe_ignored_paths(repo, names, *, branch=None, references=(), observe=None, revision_bound=False):
    """Record exact native outcomes, including any confirmed non-ignored paths."""
    from .review_handoff_git_inputs import snapshot_head_references

    def checkout_chain():
        try:
            return snapshot_head_references(repo)
        except GitInputsUnavailable as exc:
            _ignore_observation_unavailable(exc)

    if branch is not None:
        chain = checkout_chain()
        references = (*references, *chain)
    supplied = tuple(dict.fromkeys(names))
    inputs = ignore_inputs(repo, supplied, branch=branch, references=references, revision_bound=revision_bound,
                           include_merge=branch is not None)
    ignored = _read_ignored_names(repo, supplied)
    if observe is not None:
        observe()
    if branch is not None and checkout_chain() != chain:
        fail("review_target_mismatch")
    return AdmittedIgnore(repo, confirm_ignore_observation(inputs), frozenset(supplied), ignored)


@contextmanager
def use_ignored_observation(observed):
    token = _admitted_ignore.set(observed)
    try:
        yield
    finally:
        _admitted_ignore.reset(token)


def require_ignored_material(repo, paths):
    """Check the exact issued review paths even when an original is absent."""
    _require_recovery_ignored(repo, paths)


def check_recovery_material(repo, packet_path, result_paths, expected_bytes, confirm_git, *, changed_code,
                            require_policy=None, publish=None):
    """Bracket the mutable output and policy checks with native ignore observations."""
    supplied = (packet_path, *result_paths)

    def check_material():
        packet = _json_path(repo, packet_path)
        packet_parents = observe_parents(packet)
        before = file_identity(packet.lstat(), change_time=True)
        if read_bounded(packet, PACKET_LIMIT) != expected_bytes:
            fail(changed_code)
        paths, parents = _checked_recovery_paths(repo, supplied, packet_parents)
        outputs_exist = any(path_lexically_exists(path) for path in paths[1:])
        check_parents(parents)
        require_same_policy = require_policy(retain=True) if require_policy is not None else None
        return packet, before, parents, paths[1:], outputs_exist, require_same_policy

    ignore_observation = None

    def confirm_ignored(protected_index=None):
        nonlocal ignore_observation
        inputs = ignore_inputs(repo, supplied, protected_index=protected_index)
        _require_recovery_ignored(repo, supplied)
        ignore_observation = confirm_ignore_observation(inputs)

    def confirm_material(result):
        packet, before, parents, outputs, outputs_exist, require_same_policy = result
        if ignore_observation is not None:
            require_current_ignore(ignore_observation)
        if require_same_policy is not None:
            require_same_policy()
        check_parents(parents)
        details = packet.lstat()
        require_physical(details)
        if file_identity(details, change_time=True) != before or read_bounded(packet, PACKET_LIMIT) != expected_bytes:
            fail(changed_code)
        return outputs_exist or any(path_lexically_exists(path) for path in outputs)

    publication = {"publish": publish} if publish is not None else {}
    return confirm_git(check_material, confirm_ignored=confirm_ignored, confirm_material=confirm_material, **publication)


def read_bounded_descriptor(descriptor, before, limit):
    if before.st_size > limit:
        fail("handoff_input_too_large")
    opened = os.fstat(descriptor)
    require_physical(opened)
    if file_identity(opened) != file_identity(before):
        fail("handoff_file_changed")
    chunks = []
    size = 0
    while size <= limit:
        chunk = os.read(descriptor, min(65536, limit + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    after = os.fstat(descriptor)
    if size != before.st_size or file_identity(after, change_time=True) != file_identity(opened, change_time=True):
        fail("handoff_file_changed")
    return b"".join(chunks)


_observed_material = ContextVar("observed_handoff_material", default=None)
_framed_paths = ContextVar("framed_handoff_paths", default=None)


@contextmanager
def observe_submission():
    """Bind a single framing operation to its named files and exact bodies."""
    paths = {}
    token = _framed_paths.set(paths)
    try:
        with observe_bounded_material() as bodies:
            yield paths, bodies
    finally:
        _framed_paths.reset(token)


def registration_check(repo, names, framed, admitted, *, packet, packet_digest):
    """Only the supplied sources are required, including their issuing Packets."""
    paths, bodies = framed
    current = bodies.get((relative_path(repo, packet), PACKET_LIMIT))
    if current is None or current.hex() != packet_digest:
        fail("review_packet_stale")
    required = {relative_path(repo, name) for name in names}
    selected = tuple((key, digest) for key, digest in bodies.items() if key[0] in required)
    if not required or not required <= paths.keys() or required != {path for (path, _), _digest in selected}:
        fail("handoff_file_changed")

    def confirm():
        try:
            for path in required:
                parents, identity = paths[path]
                check_parents(parents)
                if _handoff_path_identity(path) != identity:
                    fail("handoff_file_changed")
            confirm_bounded_material(selected)
        except OSError as exc:
            raise HandoffError("handoff_file_changed") from exc
        admitted.require(repo, names)

    return confirm


@contextmanager
def observe_bounded_material():
    """Retain the exact bytes consumed by the ordinary material readers."""
    observed = {}
    token = _observed_material.set(observed)
    try:
        yield observed
    finally:
        _observed_material.reset(token)


def confirm_bounded_material(observations):
    """Compare previously consumed bytes with the current named material."""
    if not observations:
        fail("handoff_file_changed")
    for (path, limit), expected in observations:
        if sha256(read_bounded(path, limit)).digest() != expected:
            fail("handoff_file_changed")


def _observe_ignore_group(repo, names):
    observed = _observed_handoff_read.get()
    if observed is not None:
        groups, _paths = observed
        key = repo, tuple(dict.fromkeys(names))
        if key not in groups:
            groups[key] = ignore_inputs(*key)


def observe_historical_ref(repo, branch):
    observed = _observed_handoff_read.get()
    if observed is None:
        return branch
    from .review_handoff_git_inputs import snapshot_head_references

    groups, _paths = observed
    try:
        references = snapshot_head_references(repo, start=branch)
        key = repo, branch, references
        if key not in groups:
            groups[key] = observe_git_ignore_inputs(repo, (), branch=branch, references=references, no_index=True)
            if snapshot_head_references(repo, start=branch) != references:
                fail("handoff_file_changed")
    except GitInputsUnavailable as exc:
        raise HandoffIgnoreUnavailable("handoff_ignore_required") from exc
    # The ancestry check must use the terminal name whose inputs were observed.
    return references[-1] if references else branch


def _handoff_path_identity(path):
    try:
        return file_identity(path.lstat(), change_time=True)
    except FileNotFoundError:
        return None


def _retain_handoff_path(path, parents, identity):
    observed = _observed_handoff_read.get()
    if observed is not None:
        _groups, paths = observed
        state = tuple(parents), identity
        if paths.setdefault(path, state) != state:
            fail("handoff_file_changed")


def _observe_handoff_path(path, parents):
    if _observed_handoff_read.get() is not None:
        _retain_handoff_path(path, parents, _handoff_path_identity(path))


def handoff_directory_exists(directory):
    """Observe a physical directory or retain the first missing entry and its parents."""
    parents = []
    for path in (*reversed(directory.parents), directory):
        try:
            details = path.lstat()
        except FileNotFoundError:
            _retain_handoff_path(path, parents, None)
            return False
        require_physical(details, directory=True)
        parents.append((path, details.st_dev, details.st_ino))
    return True


def record_handoff_entry(path):
    """Carry a checked present or absent name into the enclosing local recheck."""
    if _observed_handoff_read.get() is not None:
        _observe_handoff_path(path, observe_parents(path))


def record_handoff_bytes(path, limit, raw):
    """Carry material read through an existing guarded descriptor into admission."""
    record_handoff_entry(path)
    observed = _observed_material.get()
    if observed is not None:
        digest = sha256(raw).digest()
        if observed.setdefault((path, limit), digest) != digest:
            fail("handoff_file_changed")


def observe_handoff_read(repo, read, *, branch=None):
    """Observe physical material and permission, with Git revision proof for a report."""
    from .review_handoff_git_inputs import snapshot_head_references

    revision = ()
    if branch is not None:
        try:
            references = snapshot_head_references(repo)
            revision = (observe_git_ignore_inputs(repo, (), branch=branch, references=references, include_merge=True),)
        except GitInputsUnavailable as exc:
            raise HandoffIgnoreUnavailable("handoff_ignore_required") from exc
    groups, paths = {}, {}
    token = _observed_handoff_read.set((groups, paths))
    try:
        with observe_bounded_material() as contents:
            result = read()
    finally:
        _observed_handoff_read.reset(token)

    # Seal after all external reads, including Git's normal shared-index
    # timestamp refresh. Earlier observations still require the same digest.
    proofs = tuple(confirm_ignore_observation(item) for item in (*revision, *groups.values()))
    if not proofs:
        fail("handoff_ignore_required")
    path_basis = tuple(paths.items())
    bodies = tuple(contents.items())

    def confirm():
        for proof in proofs:
            require_current_ignore(proof)
        for path, (parents, identity) in path_basis:
            check_parents(parents)
            if _handoff_path_identity(path) != identity:
                fail("handoff_file_changed")
        if bodies:
            confirm_bounded_material(bodies)

    return result, confirm


@observe_report_file_read()
def read_bounded(path, limit):
    parents = observe_parents(path)
    _observe_handoff_path(path, parents)
    before = path.lstat()
    require_physical(before)
    if before.st_size > limit:
        fail("handoff_input_too_large")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        raw = read_bounded_descriptor(descriptor, before, limit)
    finally:
        os.close(descriptor)
    check_parents(parents)
    final = path.lstat()
    require_physical(final)
    if file_identity(final, change_time=True) != file_identity(before, change_time=True):
        fail("handoff_file_changed")
    framed = _framed_paths.get()
    if framed is not None:
        state = tuple(parents), file_identity(final, change_time=True)
        if framed.setdefault(path, state) != state:
            fail("handoff_file_changed")
    observed = _observed_material.get()
    if observed is not None:
        digest = sha256(raw).digest()
        if observed.setdefault((path, limit), digest) != digest:
            fail("handoff_file_changed")
    return raw


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail()
        result[key] = value
    return result


def validate_packet_target(value):
    if (type(value) is not dict or set(value) != {"kind", "value", "base_revision", "generation"}
            or type(value["generation"]) is not int or not 1 <= value["generation"] <= SQLITE_INT64_MAX
            or any(type(value[name]) is not str for name in ("kind", "value", "base_revision"))
            or value["kind"] not in REVIEW_TARGET_KINDS):
        fail("handoff_response_invalid")
    for name in ("kind", "value", "base_revision"):
        validate_text("review_target_" + name, value[name], required=name != "base_revision", limit=500)
    validate_stored_review_target({"review_target_" + key: item for key, item in value.items()})


def decode_packet(raw, expected_task_id=None):
    """Pure complete-Packet validation shared by every handoff entry point.

    Stored compatibility is constraints-only. This neither repairs input nor
    checks live state; reviewer read and registration retain those boundaries.
    """
    if len(raw) > PACKET_LIMIT:
        fail("handoff_input_too_large")
    packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                        parse_constant=lambda value: fail())
    if (type(packet) is not dict or not _PACKET_KEYS <= set(packet)
            or set(packet) - _PACKET_KEYS - {"review_session_context", "verification_evidence"}):
        fail()
    if "verification_evidence" in packet:
        from task_governance_tool.review_verification import validate_review_verification
        try:
            validate_review_verification(packet["verification_evidence"])
        except (ValueError, TypeError, KeyError):
            fail("handoff_response_invalid")
    if "review_session_context" in packet:
        session_transport.validate_context(packet["review_session_context"], allow_unknown_execution=True)
    task, contract, target = packet["task"], packet["contract"], packet["review_target"]
    if (type(task) is not dict or type(contract) is not dict or type(target) is not dict
            or type(task.get("task_id")) is not str or type(task.get("review_tier")) is not int
            or task["review_tier"] not in (0, 1, 2) or type(contract.get("revision")) is not int
            or type(target.get("generation")) is not int):
        fail()
    expected = review_result_template(task["task_id"], contract["revision"], target)
    if json.dumps(packet["result_template"], sort_keys=True) != json.dumps(expected, sort_keys=True):
        fail()
    if (set(task) != {
            "task_id", "title", "status", "verification", "verification_not_required_reason", "review_tier"}
            or set(contract) not in ({"revision", "scope", "acceptance", "constraints"},
                                    {"revision", "scope", "acceptance", "constraints", "authority_ref"})
            or (expected_task_id is not None and task["task_id"] != expected_task_id)):
        fail("review_target_mismatch")
    validate_packet_target(target)
    reason = task["verification_not_required_reason"]
    if type(reason) is not str:
        fail("handoff_response_invalid")
    validate_text("verification_not_required_reason", reason, limit=1000)
    if not 0 <= contract["revision"] <= SQLITE_INT64_MAX:
        fail("handoff_response_invalid")
    # Older saved Packets omit this context field. Never fill it or resolve it
    # as a path; supplied references retain the ordinary privacy/size boundary.
    if "authority_ref" in contract:
        reference = contract["authority_ref"]
        if type(reference) is not str or "\n" in reference or "\r" in reference:
            fail("handoff_response_invalid")
        validate_text("contract_authority_ref", reference, limit=500)
    for owner, names in ((task, ("title", "status", "verification")),
                         (contract, ("scope", "acceptance", "constraints"))):
        for name in names:
            if type(owner[name]) is not str:
                fail("handoff_response_invalid")
            if owner is contract:
                validator = validate_legacy_m19_7_stored_text if name == "constraints" else validate_text
                validator("contract_" + name, owner[name])
            else:
                validate_text(name, owner[name])
    verification_requirement(task["verification"], reason)
    for name in ("review_focus", "required_output", "result_instructions"):
        if (type(packet[name]) is not list or not packet[name]
                or any(type(item) is not str or not item for item in packet[name])):
            fail("handoff_response_invalid")
    if type(packet["receipt_command"]) is not str or not packet["receipt_command"]:
        fail("handoff_response_invalid")
    if (type(packet["changed_paths"]) is not list
            or any(type(item) is not str for item in packet["changed_paths"])
            or type(packet["changed_paths_available"]) is not bool
            or type(packet["changed_paths_truncated"]) is not bool
            or type(packet["changed_paths_total"]) is not int
            or packet["changed_paths_total"] < len(packet["changed_paths"])
            or (not packet["changed_paths_truncated"] and packet["changed_paths_total"] != len(packet["changed_paths"]))):
        fail("handoff_response_invalid")
    return packet


def validate_results(raw, packet, approvals, *, original=False):
    payload = decode_review_results(raw)
    normalize_review_results(payload, review_tier=packet["task"]["review_tier"],
                             user_approved_reviewers=approvals)
    if original and (not raw.lstrip().startswith(b"{") or len(payload["receipts"]) != 1):
        fail()
    expected = packet["result_template"]
    if any(payload[key] != expected[key] for key in ("version", "task_id", "contract_revision", "review_target")):
        fail("review_target_mismatch")
    return payload


def write_exclusive(path, raw):
    parents = observe_parents(path)
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        require_physical(os.fstat(descriptor))
        check_parents(parents)
        offset = 0
        while offset < len(raw):
            written = os.write(descriptor, raw[offset:])
            if written <= 0:
                fail("handoff_io_failed")
            offset += written
        os.fsync(descriptor)
        created = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    check_parents(parents)
    if file_identity(path.lstat()) != file_identity(created):
        fail("handoff_file_changed")


def emit_json(value, *, utf8=False):
    try:
        if utf8:
            # The reviewer display replaces a UTF-8 file read. Avoid expanding
            # non-ASCII Contract prose or depending on the shell code page.
            sys.stdout.buffer.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
        else:
            print(json.dumps(value, ensure_ascii=True, separators=(",", ":")), flush=True)
        return True
    except OSError:
        # A lost acknowledgement cannot undo the file write. Do not retry it
        # or raise another traceback while trying to print the error response.
        try:
            sys.stdout.close()
        except OSError:
            pass
        return False
