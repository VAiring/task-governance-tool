"""Bounded package-core publication for an existing physical installation."""

from __future__ import annotations

import json
import os
import py_compile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from hashlib import sha256
from importlib.util import MAGIC_NUMBER, cache_from_source, source_from_cache
from itertools import islice
from os.path import samestat
from pathlib import Path, PurePosixPath
from shutil import rmtree
from tempfile import mkdtemp

from task_governance_tool import __version__
from task_governance_tool.no_replace import rename_no_replace
from task_governance_tool.project_scope import inspect_project_scope
from task_governance_tool.self_status import (
    MANIFEST_FILENAME,
    MAX_CORE_FILE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_PACKAGE_ENTRIES,
    MAX_TOTAL_CORE_BYTES,
    ReleaseManifest,
    ReleaseManifestVerificationError,
    _load_manifest,
    _scan_core_entries,
    _verify_core_contents,
    verify_release_manifest_core,
)
from task_governance_tool.state_paths import (
    StatePathError,
    _is_reparse,
    copy_physical_file_exclusive,
    create_exclusive_durable_file,
    create_physical_directory_exclusive,
    hash_physical_file,
    inspect_physical_directory,
    inspect_physical_file,
    path_lexically_exists,
    read_physical_file_bounded,
)
from task_governance_tool.state_resolver import canonical_state_paths, resolve_project_state
from task_governance_tool.state_transition import state_transition_lock
from task_governance_tool.storage import StorageError

_PRESERVED_ROOTS = frozenset({"config", "state", "adapters"})


class PublicationError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@contextmanager
def _publication_workspace(root: Path) -> Iterator[Path]:
    if not path_lexically_exists(root):
        try:
            create_physical_directory_exclusive(root, root=root.parent)
        except StatePathError as exc:
            if not isinstance(exc.__cause__, FileExistsError):
                raise
    inspect_physical_directory(root, root=root.parent)
    scratch = Path(mkdtemp(prefix="stage-", dir=root))
    owned = inspect_physical_directory(scratch, root=root)
    try:
        yield scratch
    finally:
        with suppress(StatePathError):
            if inspect_physical_directory(scratch, root=root) == owned:
                # Plain removal leaves file attributes shared by hard links intact.
                rmtree(scratch, ignore_errors=True)


def _verified_current(root: Path) -> ReleaseManifest:
    observed = _load_manifest(root)
    return verify_release_manifest_core(root, expected_package_version=observed.package_version)


def _package_roots(manifest: ReleaseManifest) -> tuple[str, ...]:
    roots = {path.split("/", 1)[0] for path in manifest.core_files}
    if any(root.casefold() in _PRESERVED_ROOTS for root in roots):
        raise PublicationError("deployment_core_invalid")
    return tuple(sorted(roots))


def _paths_with_parents(names: Iterable[str]) -> set[str]:
    supplied = set(names)
    paths = set(supplied)
    for name in supplied:
        paths.update(parent.as_posix() for parent in PurePosixPath(name).parents if parent.parts)
    return paths


def _bounded_entries(directory: Path) -> tuple[os.DirEntry[str], ...]:
    with os.scandir(directory) as iterator:
        entries = tuple(islice(iterator, MAX_PACKAGE_ENTRIES + 1))
    if len(entries) > MAX_PACKAGE_ENTRIES:
        raise PublicationError("deployment_unavailable")
    return entries


def _require_pending_layout(pending: Path) -> None:
    required = {"release", "previous-release", "incoming", "previous"}
    names = {entry.name for entry in _bounded_entries(pending)}
    if not required <= names <= required | {"retired-bytecode"}:
        raise PublicationError("deployment_unavailable")
    for name in names - {"release", "previous-release"}:
        inspect_physical_directory(pending / name, root=pending)


def _manifest_seal(manifest: ReleaseManifest) -> bytes:
    value = {**manifest.canonical_value(), "release_origin": manifest.release_origin}
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest().encode("ascii")


def _require_previous_layout(previous: Path, current: ReleaseManifest | None) -> None:
    allowed = set() if current is None else {MANIFEST_FILENAME, *_package_roots(current)}
    if any(entry.name not in allowed for entry in _bounded_entries(previous)):
        raise PublicationError("deployment_unavailable")


def _require_incoming_layout(incoming: Path, manifest: ReleaseManifest, staged: set[str]) -> None:
    expected = _paths_with_parents(name for name in manifest.core_files if name.split("/", 1)[0] in staged)
    if path_lexically_exists(incoming / MANIFEST_FILENAME):
        expected.add(MANIFEST_FILENAME)
    namespace: list[str] = []
    _scan_core_entries(incoming, namespace=namespace)
    if set(namespace) != expected:
        raise PublicationError("deployment_unavailable")


def _generated_bytecode(
    root: Path, installed: Path, path: Path, entry: os.DirEntry[str], core_files: dict[str, str],
    proof: Path, *, stored: Path | None = None,
) -> bool:
    if path.suffix != ".pyc" or not entry.is_file(follow_symlinks=False):
        return False
    if _is_reparse(entry.stat(follow_symlinks=False)):
        return False
    try:
        if path.parent.name == "__pycache__":
            source = Path(source_from_cache(path))
            if Path(cache_from_source(source, optimization="")) != path:
                return False
        else:
            source = path.with_suffix(".py")
        digest = core_files.get(source.as_posix())
        if digest is None:
            return False
        cache = root / path if stored is None else stored
        data, _ = read_physical_file_bounded(cache, root=cache.parent, max_bytes=MAX_CORE_FILE_BYTES)
        if not data.startswith(MAGIC_NUMBER + bytes(4)):
            return False
        body, observed = read_physical_file_bounded(root / source, root=root, max_bytes=MAX_CORE_FILE_BYTES)
        if "sha256:" + observed.sha256 != digest:
            return False
        # Compile verified old bytes in this publisher's own private workspace
        # with the old logical path and timestamp. Only compare complete bytes.
        # The standard writer owns timestamp rounding and marshal encoding.
        probe = proof / "source.py"
        expected = proof / "expected.pyc"
        probe.write_bytes(body)
        modified = observed.identity.modified_ns
        os.utime(probe, ns=(modified, modified))
        py_compile.compile(
            str(probe), cfile=str(expected), dfile=str(installed / source),
            doraise=True, optimize=0, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
        )
        reproduced, _ = read_physical_file_bounded(expected, root=proof, max_bytes=MAX_CORE_FILE_BYTES)
        return data == reproduced
    except (OSError, StatePathError, ValueError, py_compile.PyCompileError):
        return False


def _local_entries(
    root: Path, installed: Path, current: ReleaseManifest, proof: Path, *,
    old_locations: dict[str, Path] | None = None,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Observe unowned children of managed directories by physical type."""
    owned = _paths_with_parents(current.core_files)
    local: list[Path] = []
    stale_cache: list[Path] = []
    for name in sorted(owned.difference(current.core_files)):
        location = root if old_locations is None else old_locations[name.split("/", 1)[0]]
        directory = location / name
        inspect_physical_directory(directory, root=location)
        for child in _bounded_entries(directory):
            relative = Path(name) / child.name
            if relative.as_posix() in owned:
                continue
            if _generated_bytecode(location, installed, relative, child, current.core_files, proof):
                stale_cache.append(relative)
                continue
            path = location / relative
            if child.is_dir(follow_symlinks=False):
                inspect_physical_directory(path, root=location)
                if child.name == "__pycache__":
                    for cached in _bounded_entries(path):
                        cache = relative / cached.name
                        if _generated_bytecode(location, installed, cache, cached, current.core_files, proof):
                            inspect_physical_file(location / cache, root=location, max_bytes=MAX_CORE_FILE_BYTES)
                            stale_cache.append(cache)
            else:
                inspect_physical_file(path, root=location, max_bytes=MAX_CORE_FILE_BYTES)
            local.append(relative)
    return tuple(sorted(local)), tuple(stale_cache)


def _require_projected_inventory(
    installed: Path, current: ReleaseManifest, incoming_paths: set[str], local: tuple[Path, ...],
    replaced_spellings: set[str],
) -> None:
    old_roots = set(_package_roots(current))
    local_names = {path.as_posix() for path in local}
    namespace: list[str] = []
    _scan_core_entries(installed, namespace=namespace)
    retained = set(local_names)
    for name in namespace:
        path = PurePosixPath(name)
        if path.parts[0] not in old_roots or any(parent.as_posix() in local_names for parent in path.parents):
            retained.add(name)
    # Count the union after keeping local entries and rebuilding any parents
    # removed from the new manifest. The core scanner counts skipped entries
    # themselves, while contents beneath an excluded entry remain opaque.
    retained_paths = _paths_with_parents(retained) - replaced_spellings
    projected = incoming_paths | retained_paths | {MANIFEST_FILENAME}
    if len(projected) > MAX_PACKAGE_ENTRIES:
        raise PublicationError("deployment_unavailable")


def _require_free_new_paths(
    installed: Path, current: ReleaseManifest, incoming: ReleaseManifest, *, proof: Path,
) -> None:
    old_paths = _paths_with_parents(current.core_files)
    incoming_paths = _paths_with_parents(incoming.core_files)
    by_casefold = {name.casefold(): name for name in sorted(old_paths)}
    local, _ = _local_entries(installed, installed, current, proof)
    parent_paths = {parent for branch in local for parent in branch.parents if parent.parts}
    parent_observations = ((installed / parent).lstat() for parent in parent_paths)
    retained_parents = {(observed.st_dev, observed.st_ino) for observed in parent_observations}
    destinations = incoming_paths - old_paths
    replaced_spellings: set[str] = set()
    if retained_parents:
        destinations.update(incoming.core_files)
    for name in sorted(destinations):
        destination = installed / name
        try:
            occupied = destination.lstat()
        except (FileNotFoundError, NotADirectoryError):
            # An admitted old file can become an incoming directory. It
            # occupies the parent itself, with no entries beneath it.
            continue
        if name in incoming.core_files and (occupied.st_dev, occupied.st_ino) in retained_parents:
            raise PublicationError("deployment_destination_occupied")
        if name in old_paths:
            continue
        # A case-only rename on a case-insensitive volume can identify the
        # same physical entry owned by the old manifest.
        alias = by_casefold.get(name.casefold())
        if alias is None or not samestat(occupied, (installed / alias).lstat()):
            raise PublicationError("deployment_destination_occupied")
        replaced_spellings.add(alias)
    _require_projected_inventory(installed, current, incoming_paths, local, replaced_spellings)


def _stage(source: Path, incoming: Path, manifest: ReleaseManifest) -> None:
    for name in (*manifest.core_files, MANIFEST_FILENAME):
        original = source / name
        destination = incoming / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        limit = MAX_MANIFEST_BYTES if name == MANIFEST_FILENAME else MAX_CORE_FILE_BYTES
        validated = hash_physical_file(original, root=source, max_bytes=limit)
        copy_physical_file_exclusive(
            validated, destination, source_root=source, destination_root=incoming, max_bytes=limit,
        )
    if _verified_current(incoming) != manifest:
        raise PublicationError("deployment_core_invalid")


def _move_entry(source: Path, destination: Path, *, repo: Path) -> None:
    if source.is_dir():
        entry = inspect_physical_directory(source, root=repo)
    else:
        entry = hash_physical_file(source, root=repo, max_bytes=MAX_CORE_FILE_BYTES)
    rename_no_replace(entry, destination, root=repo)


def _restore_local_entries(
    previous: Path, installed: Path, current: ReleaseManifest, *, repo: Path, proof: Path,
) -> None:
    local, stale_cache = _local_entries(previous, installed, current, proof)
    if stale_cache:
        retired = previous.parent / "retired-bytecode"
        if not path_lexically_exists(retired):
            create_physical_directory_exclusive(retired, root=previous.parent)
        inspect_physical_directory(retired, root=previous.parent)
        for relative in stale_cache:
            name = sha256(relative.as_posix().encode("utf-8")).hexdigest()
            _move_entry(previous / relative, retired / name, repo=repo)
    for relative in local:
        for ancestor in reversed(relative.parents):
            if not ancestor.parts:
                continue
            parent = installed / ancestor
            if path_lexically_exists(parent):
                inspect_physical_directory(parent, root=installed)
            else:
                create_physical_directory_exclusive(parent, root=installed)
        _move_entry(previous / relative, installed / relative, repo=repo)


def _verify_retired_bytecode(previous: Path, installed: Path, current: ReleaseManifest, proof: Path) -> None:
    retired = previous.parent / "retired-bytecode"
    if not path_lexically_exists(retired):
        return
    inspect_physical_directory(retired, root=previous.parent)
    known = {}
    for name in current.core_files:
        source = Path(name)
        if source.suffix == ".py":
            for cache in (source.with_suffix(".pyc"), Path(cache_from_source(source, optimization=""))):
                known[sha256(cache.as_posix().encode("utf-8")).hexdigest()] = cache
    for entry in _bounded_entries(retired):
        cache = known.get(entry.name)
        if cache is None or not _generated_bytecode(
            previous, installed, cache, entry, current.core_files, proof, stored=retired / entry.name,
        ):
            raise PublicationError("deployment_unavailable")


def _verify_core_partition(manifest: ReleaseManifest, locations: dict[str, Path], *roots: Path) -> None:
    remaining = MAX_TOTAL_CORE_BYTES
    for root in roots:
        expected = {name: digest for name, digest in manifest.core_files.items()
                    if locations[name.split("/", 1)[0]] == root}
        remaining -= _verify_core_contents(root, expected, remaining_total_bytes=remaining)


def _require_resume_capacity(
    installed: Path, previous: Path, manifest: ReleaseManifest, local: tuple[Path, ...],
    old_locations: dict[str, Path], new_locations: dict[str, Path],
) -> None:
    local_names = {item.as_posix() for item in local}
    retained = set(local_names)
    for root in (installed, previous):
        namespace: list[str] = []
        _scan_core_entries(root, namespace=namespace)
        for name in namespace:
            path = PurePosixPath(name)
            if ((root == installed and old_locations.get(path.parts[0]) != installed)
                    or any(parent.as_posix() in local_names for parent in path.parents)):
                retained.add(name)

    incoming_paths = _paths_with_parents(manifest.core_files)
    incoming_spellings = {name.casefold(): name for name in incoming_paths}
    retained_paths = _paths_with_parents(retained)
    for name in sorted(retained_paths):
        same_casefold = incoming_spellings.get(name.casefold())
        if same_casefold is None or name == same_casefold:
            continue
        physical = new_locations[same_casefold.split("/", 1)[0]]
        alternative = physical / name
        # Count an alternate spelling once only when the staged or already
        # placed path on this filesystem proves that it refers to the same entry.
        if path_lexically_exists(alternative) and samestat(
            alternative.lstat(), (physical / same_casefold).lstat(),
        ):
            retained_paths.remove(name)
    if len(incoming_paths | retained_paths | {MANIFEST_FILENAME}) > MAX_PACKAGE_ENTRIES:
        raise PublicationError("deployment_unavailable")


def _check_interrupted_switch(
    installed: Path, incoming: Path, previous: Path, current: ReleaseManifest, manifest: ReleaseManifest,
    *, proof: Path,
) -> None:
    old_locations = {name: previous if path_lexically_exists(previous / name) else installed
                     for name in _package_roots(current)}
    unretired = {name.casefold(): name for name, root in old_locations.items() if root == installed}
    staged = {name for name in _package_roots(manifest) if path_lexically_exists(incoming / name)}
    placements = {name: incoming if name in staged else installed for name in _package_roots(manifest)}
    _require_incoming_layout(incoming, manifest, staged)
    if unretired:
        if (path_lexically_exists(installed / MANIFEST_FILENAME)
                or path_lexically_exists(previous.parent / "retired-bytecode")
                or _verified_current(incoming) != manifest):
            raise PublicationError("deployment_core_invalid")
        _verify_core_partition(current, old_locations, installed, previous)
    else:
        waiting_manifest = path_lexically_exists(incoming / MANIFEST_FILENAME)
        installed_manifest = path_lexically_exists(installed / MANIFEST_FILENAME)
        if waiting_manifest == installed_manifest or (installed_manifest and staged):
            raise PublicationError("deployment_core_invalid")
        if _load_manifest(incoming if waiting_manifest else installed) != manifest:
            raise PublicationError("deployment_core_invalid")
        _verify_core_partition(manifest, placements, incoming, installed)
        if _verified_current(previous) != current:
            raise PublicationError("deployment_core_invalid")
        _verify_retired_bytecode(previous, installed, current, proof)

    for name in sorted(staged):
        target = installed / name
        if path_lexically_exists(target):
            old_name = unretired.get(name.casefold())
            if old_name is None or not samestat(target.lstat(), (installed / old_name).lstat()):
                raise PublicationError("deployment_destination_occupied")
    local, _ = _local_entries(previous, installed, current, proof, old_locations=old_locations)
    for relative in local:
        for location in (incoming, installed):
            if location == installed and relative.parts[0].casefold() in unretired:
                continue  # This physical old root still has to be removed.
            if path_lexically_exists(location / relative):
                raise PublicationError("deployment_destination_occupied")
            for parent in relative.parents:
                if parent.parts and path_lexically_exists(location / parent):
                    inspect_physical_directory(location / parent, root=location)
    _require_resume_capacity(installed, previous, manifest, local, old_locations, placements)


def _publish_core(
    installed: Path, pending: Path, manifest: ReleaseManifest, *, repo: Path,
    preflighted_current: ReleaseManifest | None, proof: Path,
) -> None:
    incoming = pending / "incoming"
    previous = pending / "previous"
    for directory in (incoming, previous):
        inspect_physical_directory(directory, root=pending)

    # Remove the old identity first and expose the new identity last. The
    # retained old manifest describes exactly which entries may be moved.
    old_manifest = previous / MANIFEST_FILENAME
    current = preflighted_current
    if current is None:
        expected, _ = read_physical_file_bounded(pending / "previous-release", root=pending, max_bytes=128)
        current = _load_manifest(previous if path_lexically_exists(old_manifest) else installed)
        if _manifest_seal(current) != expected:
            raise PublicationError("deployment_core_invalid")
        if path_lexically_exists(old_manifest):
            _require_previous_layout(previous, current)
            if any(path_lexically_exists(previous / name) for name in _package_roots(current)):
                _check_interrupted_switch(installed, incoming, previous, current, manifest, proof=proof)
            else:
                # Only the manifest moved. Restore it so the original
                # installation can be checked again before this retry.
                _move_entry(old_manifest, installed / MANIFEST_FILENAME, repo=repo)
        if not path_lexically_exists(old_manifest):
            _require_previous_layout(previous, None)
            _require_incoming_layout(incoming, manifest, set(_package_roots(manifest)))
            if _verified_current(incoming) != manifest:
                raise PublicationError("deployment_core_invalid")
            current = _verified_current(installed)
            _require_free_new_paths(installed, current, manifest, proof=proof)
    if not path_lexically_exists(old_manifest):
        _move_entry(installed / MANIFEST_FILENAME, old_manifest, repo=repo)
    for name in _package_roots(current):
        if not path_lexically_exists(previous / name):
            _move_entry(installed / name, previous / name, repo=repo)
    previous_manifest = _verified_current(previous)

    for name in _package_roots(manifest):
        staged = incoming / name
        if path_lexically_exists(staged):
            _move_entry(staged, installed / name, repo=repo)
    _restore_local_entries(previous, installed, previous_manifest, repo=repo, proof=proof)
    _verify_retired_bytecode(previous, installed, previous_manifest, proof)
    _require_previous_layout(previous, previous_manifest)
    if any(_local_entries(previous, installed, previous_manifest, proof)):
        raise PublicationError("deployment_unavailable")
    staged_manifest = incoming / MANIFEST_FILENAME
    if path_lexically_exists(staged_manifest):
        _move_entry(staged_manifest, installed / MANIFEST_FILENAME, repo=repo)
    if _verified_current(installed) != manifest:
        raise PublicationError("deployment_core_invalid")


def _require_matching_state(installed: Path, repo: Path) -> None:
    state = resolve_project_state(skill_root=installed, repo=repo, operation_local=True)
    if state.error_code is not None or state.binding != "matching" or state.target is None:
        raise PublicationError("deployment_state_unavailable")


def publish(source: Path, *, repo: Path) -> str:
    """Resume the same accepted release or publish one new verified release."""
    try:
        install = repo / ".agents" / "skills" / "task-governance-tool"
        inspection = inspect_project_scope(
            repo=repo, repo_explicit=True, script_path=install / "scripts" / "taskgov.py",
            include_package=False,
        )
        scope = inspection.scope
        if scope is None or scope.layout != "ordinary" or inspection.first_issue() is not None:
            raise PublicationError("deployment_scope_invalid")
        installed, repo = scope.skill_root, scope.canonical_repo
        paths = canonical_state_paths(installed, repo=repo)
        source = inspect_physical_directory(source, root=Path(source.anchor)).path
        inspect_physical_directory(installed, root=repo)
        if (source.is_relative_to(installed) or installed.is_relative_to(source)
                or source.is_relative_to(paths.state_root)):
            raise PublicationError("deployment_source_invalid")
        manifest = verify_release_manifest_core(source, expected_package_version=__version__)
        _package_roots(manifest)
        release = hash_physical_file(source / MANIFEST_FILENAME, root=source, max_bytes=MAX_MANIFEST_BYTES)
        stamp = release.sha256.encode("ascii")

        _require_matching_state(installed, repo)
        with _publication_workspace(paths.package_deployment_root) as scratch:
            staging = scratch / "stage"
            incoming = staging / "incoming"
            proof = scratch / "cache-proof"
            proof.mkdir()
            incoming.mkdir(parents=True)
            (staging / "previous").mkdir()
            _stage(source, incoming, manifest)
            staged_manifest = hash_physical_file(
                incoming / MANIFEST_FILENAME, root=incoming, max_bytes=MAX_MANIFEST_BYTES,
            )
            if staged_manifest.sha256 != release.sha256:
                raise PublicationError("deployment_source_invalid")
            create_exclusive_durable_file(staging / "release", stamp, root=staging, max_bytes=128)

            with state_transition_lock(paths.state_root):
                # Verify the binding and ignore condition again before
                # changing the installed package or its pending marker.
                inspection = inspect_project_scope(
                    repo=repo, repo_explicit=True, script_path=installed / "scripts" / "taskgov.py",
                    include_package=False,
                )
                if inspection.scope != scope or inspection.first_issue() is not None:
                    raise PublicationError("deployment_scope_invalid")
                _require_matching_state(installed, repo)

                pending = paths.package_deployment
                current = None
                if not path_lexically_exists(pending):
                    current = _verified_current(installed)
                    if current == manifest:
                        return "already_current"
                    _require_free_new_paths(installed, current, manifest, proof=proof)
                    create_exclusive_durable_file(
                        staging / "previous-release", _manifest_seal(current), root=staging, max_bytes=128,
                    )
                    rename_no_replace(inspect_physical_directory(staging, root=repo), pending, root=repo)

                active = inspect_physical_directory(pending, root=repo)
                _require_pending_layout(pending)
                bound, _ = read_physical_file_bounded(pending / "release", root=pending, max_bytes=128)
                if bound != stamp:
                    raise PublicationError("deployment_release_mismatch")
                _publish_core(installed, pending, manifest, repo=repo, preflighted_current=current, proof=proof)
                _require_pending_layout(pending)
                rename_no_replace(active, scratch / "published", root=repo)
            return "published"
    except (OSError, StatePathError, StorageError, ReleaseManifestVerificationError, ValueError):
        raise PublicationError("deployment_unavailable") from None
