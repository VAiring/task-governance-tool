"""Physical continuity for a native Git ignore and index observation."""

from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
import errno
from functools import partial
from hashlib import sha256
import os
from pathlib import Path
import stat
import subprocess
from time import monotonic, sleep

from .completion import safe_git_command, safe_git_environment
from .physical_read_guards import (PhysicalReadChanged, observe_path_identity, windows_file_change_time,
                                   windows_read_input)


class GitInputsUnavailable(Exception):
    pass


class GitInputsChanged(GitInputsUnavailable):
    pass


class GitCheckoutStorageChanged(GitInputsChanged):
    """The store for an applicable checkout-name condition changed."""


def _read_rule_digest(descriptor, size):
    digest = sha256()
    remaining = size
    while remaining:
        block = os.read(descriptor, min(remaining, 64 * 1024))
        if not block:
            raise PhysicalReadChanged()
        digest.update(block)
        remaining -= len(block)
    if os.read(descriptor, 1):
        raise PhysicalReadChanged()
    return digest.digest()


def _rule_digest(path, size):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_size != size:
            raise PhysicalReadChanged()
        digest = _read_rule_digest(descriptor, size)
        if not os.path.samestat(path.stat(), opened):
            raise PhysicalReadChanged()
        return digest
    finally:
        os.close(descriptor)


def observe_rule_contents(inputs):
    """Capture the governing Git files using bounded memory, regardless of file size."""
    return tuple((path, identity[1][3], _rule_digest(path, identity[1][3]))
                 for path, identity in inputs if identity is not None and identity[1] is not None
                 and stat.S_ISREG(identity[1][2]))


def rule_contents_unchanged(bodies):
    return all(_rule_digest(path, size) == expected for path, size, expected in bodies)


def _git(repo, *arguments, absent=False, payload=None, optional_config_var=False):
    try:
        read = {"stdin": subprocess.DEVNULL} if payload is None else {"input": payload}
        result = subprocess.run([*safe_git_command(repo), *arguments], **read,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2, shell=False,
            env=safe_git_environment(), check=False)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise GitInputsUnavailable() from exc
    if optional_config_var and result.returncode == 129 and not result.stdout:
        return None  # Older Git uses its usage exit for unknown logical variables.
    if absent and result.returncode == 1 and not result.stdout:
        return b""
    if result.returncode or len(result.stdout) > (262144 if payload is None else len(payload)):
        raise GitInputsUnavailable()
    return result.stdout


def _git_path_config_value(repo, value):
    raw = _git(repo, "-c", f"taskgov.observedpath={value}", "config", "--null", "--type=path",
               "--get", "taskgov.observedpath")
    if not raw.endswith(b"\0") or raw.count(b"\0") != 1 or len(raw) == 1:
        raise GitInputsUnavailable()
    return os.fsdecode(raw[:-1])


def _legacy_global_config_paths(repo, worktree):
    # Windows Git can supply HOME during startup even without an environment
    # value. Its own path expansion also handles platform encoding and slashes.
    home_config = None
    environment = safe_git_environment()
    if os.name == "nt" or "HOME" in environment:
        home_config = worktree / _git_path_config_value(repo, "~/.gitconfig")
    xdg_home = environment.get("XDG_CONFIG_HOME")
    xdg_config = worktree / xdg_home / "git/config" if xdg_home else (
        home_config.with_name(".config") / "git/config" if home_config is not None else None)
    return tuple(path for path in (xdg_config, home_config) if path is not None)


def _stream_git_output(repo, arguments, consume, *, legacy_diagnostic=False):
    """Drain a read-only Git process while retaining only its caller's observations."""
    environment = safe_git_environment()
    if legacy_diagnostic:
        environment["LC_ALL"] = "C"
    command = [*safe_git_command(repo), *arguments]
    try:
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT if legacy_diagnostic else subprocess.DEVNULL,
                              env=environment, shell=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                os.set_blocking(process.stdout.fileno(), False)
                deadline = monotonic() + 2
                while monotonic() < deadline:
                    try:
                        block = os.read(process.stdout.fileno(), 65536)
                    except BlockingIOError:
                        sleep(0.005)
                        continue
                    if not block:
                        return process.wait(timeout=max(0, deadline - monotonic()))
                    consume(block)
                raise GitInputsUnavailable()
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise GitInputsUnavailable() from exc


def _legacy_system_origin(repo):
    """Read only the first origin from the older system-only config listing."""
    first = bytearray()
    terminated = False

    def consume(block):
        nonlocal terminated
        if not terminated:
            origin, delimiter, _ = block.partition(b"\0")
            first.extend(origin)
            if len(first) > 262144:
                raise GitInputsUnavailable()
            terminated = bool(delimiter)

    code = _stream_git_output(repo, ("config", "--system", "--no-includes",
        "--null", "--name-only", "--show-origin", "--list"), consume, legacy_diagnostic=True)
    if code == 0:
        if terminated and first.startswith(b"file:") and len(first) > 5:
            return os.fsdecode(bytes(first[5:]))
        if not first and not terminated:
            return None  # An empty or comments-only scope has no origin record.
    if code == 128 and not terminated:
        prefix = b"fatal: unable to read config file '"
        suffix = b"': No such file or directory"
        diagnostic = bytes(first).removesuffix(b"\n").removesuffix(b"\r")
        if diagnostic.startswith(prefix) and diagnostic.endswith(suffix):
            return os.fsdecode(diagnostic[len(prefix):-len(suffix)])
    raise GitInputsUnavailable()


def _legacy_standard_system_config(repo):
    """Resolve the standard system path when the empty scope has no origin."""
    location = "%(prefix)/etc/gitconfig"
    expanded = Path(_git_path_config_value(repo, location))
    if expanded == Path(location):
        # Git before 2.34 returns the expression literally.
        lines = _git(repo, "--exec-path").splitlines()
        if len(lines) != 1 or b"\0" in lines[0]:
            raise GitInputsUnavailable()
        helpers = Path(os.fsdecode(lines[0]))
        if (not helpers.is_absolute() or ".." in helpers.parts or helpers.name != "git-core"
                or helpers.parent.name not in ("libexec", "lib", "lib64")):
            raise GitInputsUnavailable()
        prefix = helpers.parent.parent
    elif expanded.is_absolute() and ".." not in expanded.parts:
        prefix = expanded.parent.parent
    else:
        raise GitInputsUnavailable()
    if os.name == "nt" and b".windows." in _git(repo, "--version"):
        # Git for Windows moved the system file above the architecture
        # prefix in 2.24, before the rev-parse options used here.
        prefix = prefix.parent
    elif prefix == Path("/usr"):
        prefix = Path("/")
    return prefix / "etc/gitconfig"


def _config_locations(repo, worktree):
    global_config = _git(repo, "var", "GIT_CONFIG_GLOBAL", absent=True, optional_config_var=True)
    system_config = _git(repo, "var", "GIT_CONFIG_SYSTEM", absent=True, optional_config_var=True)
    global_paths = (_legacy_global_config_paths(repo, worktree) if global_config is None
                    else tuple(worktree / os.fsdecode(line) for line in global_config.splitlines()))
    if system_config is None:
        origin = _legacy_system_origin(repo)
        system_paths = (worktree / origin if origin is not None else _legacy_standard_system_config(repo),)
    else:
        system_paths = tuple(worktree / os.fsdecode(line) for line in system_config.splitlines())
    default_excludes = global_paths[0].with_name("ignore") if global_paths else None
    return tuple(dict.fromkeys((*global_paths, *system_paths))), default_excludes


def snapshot_head_references(repo, *, start="HEAD"):
    """Identify the symbolic references Git resolves from the named starting ref."""
    refs = []
    name = start
    while True:
        raw = _git(repo, "symbolic-ref", "--quiet", "--no-recurse", name, absent=True)
        if not raw:
            return tuple(refs)
        name = os.fsdecode(raw.removesuffix(b"\n"))
        if (not raw.endswith(b"\n") or not name.startswith("refs/") or any(c in name for c in "\\:\r\n\0")
                or any(part in ("", ".", "..") for part in name.split("/")) or name in refs):
            raise GitInputsUnavailable()
        refs.append(name)


def _worktree_config_enabled(repo):
    # Repository setup reads the common config without includes and ignores
    # the repository format extensions when there is no format version.
    version = _git(repo, "config", "--local", "--no-includes", "--type=int", "--get",
                   "core.repositoryformatversion", absent=True)
    if not version or version == b"-1\n":
        return False
    selected = _git(repo, "config", "--local", "--no-includes", "--type=bool", "--get",
                    "extensions.worktreeconfig", absent=True)
    return selected == b"true\n"


def _config_includes(repo, worktree):
    paths, conditional = set(), set()
    destinations = set()
    uses_branch = False
    origin = None
    pending = bytearray()
    received = False
    # The standard config locations are observed separately. Every additional
    # file is named by an include directive, even if it has no applicable
    # setting itself. Listing all key origins only repeats those path names.

    def accept(field):
        nonlocal origin, uses_branch
        if origin is None:
            if not field:
                raise GitInputsUnavailable()
            origin = field
            return
        key, delimiter, location = field.partition(b"\n")
        subsection = key.removeprefix(b"includeif.")
        is_conditional = subsection != key and subsection.endswith(b".path")
        # Git emits a key-only record for a valueless, inactive conditional.
        # It still supplies an origin and can depend on the checkout name.
        if not (is_conditional or (key == b"include.path" and delimiter)):
            raise GitInputsUnavailable()
        uses_branch |= key.startswith(b"includeif.onbranch:")
        source = worktree / os.fsdecode(origin[5:]) if origin.startswith(b"file:") else None
        origin = None
        if source is not None:
            paths.add(source)
        if location:
            parent = worktree if source is None else source.parent
            destinations.add((parent, os.fsdecode(location), is_conditional))

    def consume(block):
        nonlocal received
        received = True
        fields = block.split(b"\0")
        pending.extend(fields[0])
        if len(fields) > 1:
            accept(bytes(pending))
            for field in fields[1:-1]:
                accept(field)
            pending[:] = fields[-1]

    code = _stream_git_output(repo, ("config", "--null", "--includes", "--show-origin", "--get-regexp",
        r"^(include\.path|includeif\..*\.path)$"), consume)
    if not (code == 0 and not pending and origin is None or code == 1 and not received):
        raise GitInputsUnavailable()

    expanded = {}
    for parent, name, is_conditional in destinations:
        if name.startswith(("~", "%(prefix)/")):
            if name not in expanded:
                try:
                    # Expand after the inventory exits. An inactive ~user
                    # include can be unusable without denying native ignore.
                    expanded[name] = _git_path_config_value(repo, name)
                except GitInputsUnavailable:
                    if not is_conditional or not name.startswith("~"):
                        raise
                    expanded[name] = None
            name = expanded[name]
            if name is None:
                if is_conditional:
                    continue
                raise GitInputsUnavailable()
        (conditional if is_conditional else paths).add(parent / name)
    return paths, conditional, uses_branch


def _config_paths(repo, worktree, default_excludes):
    paths, conditional, uses_branch = _config_includes(repo, worktree)

    # Git chooses one value, which may be empty. Observe its origin and file
    # without putting any overwritten values in the configuration inventory.
    selected = _git(repo, "config", "--null", "--includes", "--show-origin", "--type=path", "--get",
                    "core.excludesfile", absent=True)
    exclude = default_excludes
    if selected:
        fields = selected.split(b"\0")
        if len(fields) != 3 or fields[-1]:
            raise GitInputsUnavailable()
        origin, location, _end = fields
        if origin.startswith(b"file:"):
            paths.add(worktree / os.fsdecode(origin[5:]))
        exclude = worktree / os.fsdecode(location) if location else None
    return paths, conditional - paths, exclude, uses_branch


def _symbolic_ref_file(path):
    """Read the branch meaning of a loose ref without retaining its object ID."""
    before = observe_path_identity(path)
    if before is None:
        return None
    if before[1] is None or not stat.S_ISREG(before[1][2]):
        raise PhysicalReadChanged()
    if path.is_symlink():
        target = os.fsencode(os.readlink(path))
        if target.startswith(b"refs/"):
            if observe_path_identity(path) != before:
                raise PhysicalReadChanged()
            return target
    with path.open("rb") as stream:
        raw = stream.read(4097)
        if len(raw) > 4096 or not os.path.samestat(path.stat(), os.fstat(stream.fileno())):
            raise PhysicalReadChanged()
    if observe_path_identity(path) != before:
        raise PhysicalReadChanged()
    value = raw.strip()
    if value.startswith(b"ref:"):
        target = value[4:].lstrip()
        if not target.startswith(b"refs/"):
            raise PhysicalReadChanged()
        return target
    if len(value) in (40, 64) and all(part in b"0123456789abcdefABCDEF" for part in value):
        return b""
    raise PhysicalReadChanged()


def _checkout_name_observation(repo, common, head, *, uses_branch):
    def name_at(path):
        # Missing loose terminal refs and stored OIDs are equivalent for the
        # branch condition. HEAD itself must remain a valid named input.
        value = _symbolic_ref_file(path)
        if value is None and path == head:
            raise PhysicalReadChanged()
        return value or b""

    head_name = name_at(head)
    if not uses_branch:
        return lambda: _symbolic_ref_file(head) is not None
    names = snapshot_head_references(repo)
    if head_name != (os.fsencode(names[0]) if names else b""):
        # Some ref backends keep a placeholder HEAD. An active onbranch
        # condition in those repositories still needs the actual ref store.
        paths = tuple(parent / "reftable/tables.list" for parent in dict.fromkeys((common, head.parent)))
        captured = tuple((path, observe_path_identity(path)) for path in paths)
        if not any(identity is not None for _, identity in captured) or snapshot_head_references(repo) != names:
            raise PhysicalReadChanged()
        def require_current_storage():
            if (name_at(head) != head_name or
                    any(observe_path_identity(path) != identity for path, identity in captured)):
                raise GitCheckoutStorageChanged()
            return True

        return require_current_storage
    paths = dict.fromkeys((head, *(parent / name
        for name in names for parent in dict.fromkeys((common, head.parent)))))
    captured = tuple((path, name_at(path)) for path in paths)
    if captured[0][1] != head_name or snapshot_head_references(repo) != names:
        raise PhysicalReadChanged()
    return lambda: all(name_at(path) == name for path, name in captured)


def _conditional_config_input(path):
    """A conditional destination can be irrelevant even if its name is unusable."""
    try:
        identity = observe_path_identity(path)
        return identity, observe_rule_contents(((path, identity),))
    except (OSError, ValueError, PhysicalReadChanged):
        # Git decides whether it uses this destination. Compare later appearance
        # or material changes, while the actual config origins remain mandatory.
        return None


@dataclass(frozen=True)
class _UnreadableStandardExclude:
    identity: tuple | None
    access_error: tuple[int, int | None] | None = None


def _standard_exclude_identity(path):
    # Git checks read access before loading the global and repository-wide
    # exclude files. The native ignore result remains the permission decision.
    # A stable negative access probe for one of those optional names can be
    # compared without treating a missing digest as an approved rule body.
    readable = os.access(path, os.R_OK)
    try:
        identity = observe_path_identity(path)
    except OSError as exc:
        if (readable or exc.errno not in (errno.EACCES, errno.EINVAL, errno.ELOOP, errno.ENAMETOOLONG,
                                         errno.ENOTDIR, errno.EPERM) or os.access(path, os.R_OK)):
            raise
        return _UnreadableStandardExclude(None, (exc.errno, getattr(exc, "winerror", None)))
    if readable != os.access(path, os.R_OK) or (readable and identity is None):
        raise PhysicalReadChanged()
    return identity if readable else _UnreadableStandardExclude(identity)


def _rule_entry_identity(entry):
    return entry.st_dev, entry.st_ino, entry.st_mode, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


@contextmanager
def _open_worktree_rule(path):
    if os.name == "nt":
        with windows_read_input(path) as descriptor:
            yield descriptor
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _observe_worktree_rule(path):
    try:
        entry = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    named = _rule_entry_identity(entry)
    if not stat.S_ISREG(entry.st_mode):
        # Git does not follow a per-directory ignore symlink. A non-file
        # cannot supply worktree rule bytes.
        return named, None
    with ExitStack() as scope:
        try:
            descriptor = scope.enter_context(_open_worktree_rule(path))
        except (PermissionError, PhysicalReadChanged):
            # This catches only lack of permission/sharing at open, before
            # any bytes can have been consumed. Git may use its index fallback.
            if _rule_entry_identity(path.lstat()) != named:
                raise PhysicalReadChanged()
            return named, None
        opened = os.fstat(descriptor)
        # Name and handle stat calls on Windows report different ctime
        # meanings. Bind their file identity, and compare each clock with
        # another observation of the same kind.
        if (not os.path.samestat(entry, opened) or not stat.S_ISREG(opened.st_mode)
                or opened.st_size != entry.st_size):
            raise PhysicalReadChanged()
        change_time = windows_file_change_time(descriptor) if os.name == "nt" else None
        digest = _read_rule_digest(descriptor, entry.st_size)
        if (_rule_entry_identity(path.lstat()) != named
                or (change_time is not None and windows_file_change_time(descriptor) != change_time)):
            raise PhysicalReadChanged()
        return named, (change_time, digest)


def _pruned_directories(repo, directories, *, no_index):
    if not directories:
        return frozenset()
    names = {os.fsencode(path.as_posix() + "/"): path for path in directories}
    options = ("--no-index",) if no_index else ()
    result = _git(repo, "-c", "core.fsmonitor=false", "check-ignore", *options, "--stdin", "-z",
                  absent=True, payload=b"\0".join(names) + b"\0")
    hits = result.removesuffix(b"\0").split(b"\0") if result else ()
    if (result and not result.endswith(b"\0")) or len(set(hits)) != len(hits) or not set(hits) <= names.keys():
        raise GitInputsUnavailable()
    return frozenset(names[name] for name in hits)


@dataclass(frozen=True)
class WorktreeIgnoreRules:
    inputs: tuple

    def unchanged(self):
        return all(_observe_worktree_rule(path) == expected for path, expected in self.inputs)


def observe_worktree_ignore_rules(repo, paths, *, worktree=None, no_index=False):
    """Bind the per-directory rule files Git may reach for these operands."""
    if worktree is None:
        worktree = Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").removesuffix(b"\n")))
    parents = {parent for path in paths for parent in path.parents if parent == worktree or worktree in parent.parents}
    directories = tuple(sorted(parents - {worktree}))
    pruned = _pruned_directories(repo, directories, no_index=no_index)
    inputs = tuple((parent / ".gitignore", _observe_worktree_rule(parent / ".gitignore"))
                   for parent in sorted(parents)
                   if parent not in pruned and not any(ancestor in pruned for ancestor in parent.parents))
    if _pruned_directories(repo, directories, no_index=no_index) != pruned:
        raise GitInputsChanged()
    return WorktreeIgnoreRules(inputs)


@dataclass(frozen=True)
class GitIgnoreInputs:
    layout: tuple
    inputs: tuple
    rule_contents: tuple
    shared_path: Path | None
    shared_digest: bytes | None
    worktree_rules: WorktreeIgnoreRules
    protected_index: Callable[[], None] | None = None
    conditional_inputs: tuple = ()
    standard_excludes: frozenset[Path] = frozenset()
    checkout_name: Callable[[], bool] | None = None

    def unchanged(self):
        try:
            if self.protected_index is not None:
                self.protected_index()
            return ((self.checkout_name is None or self.checkout_name())
                    and all(observe_path_identity(path) == expected for path, expected in self.layout)
                    and all((_standard_exclude_identity(path) if path in self.standard_excludes
                             else observe_path_identity(path)) == expected for path, expected in self.inputs)
                    and rule_contents_unchanged(self.rule_contents)
                    and self.worktree_rules.unchanged()
                    and all(_conditional_config_input(path) == expected for path, expected in self.conditional_inputs))
        except (OSError, PhysicalReadChanged) as exc:
            raise GitInputsUnavailable() from exc

    def after_dispatch_reads(self, latest):
        """Accept only a timestamp refresh between two sealed native observations."""
        path = self.shared_path
        if path != latest.shared_path or self.shared_digest != latest.shared_digest:
            raise GitInputsChanged()
        if path is None:
            return self

        def backing(inputs):
            # after_git appends the physical backing file last. Keep every
            # other input, including the index and refs, at its original seal.
            if not inputs or inputs[-1][0] != path or inputs[-1][1] is None:
                raise GitInputsChanged()
            entry, opened = inputs[-1][1][:2]
            if opened is None or not stat.S_ISREG(entry[2]) or entry[:4] != opened[:4]:
                raise GitInputsChanged()
            return opened[:4]  # device, file ID, mode and size

        if self.shared_digest is None or backing(self.inputs) != backing(latest.inputs):
            raise GitInputsChanged()
        return replace(self, inputs=(*self.inputs[:-1], latest.inputs[-1]))

    def after_git(self):
        """Native index reads may update the shared backing file's timestamp."""
        from .review_finalization_git import FinalizationGitError, RecoveryTargetRecheck, _shared_index_digest

        try:
            if (not self.unchanged() or
                    (self.shared_path is not None and _shared_index_digest(self.shared_path) != self.shared_digest)):
                raise GitInputsChanged()
            inputs = self.inputs
            if self.shared_path is not None:
                inputs += ((self.shared_path, observe_path_identity(self.shared_path)),)
            return replace(self, inputs=inputs)
        except RecoveryTargetRecheck:
            raise
        except (OSError, PhysicalReadChanged, FinalizationGitError) as exc:
            raise GitInputsUnavailable() from exc


def observe_git_ignore_inputs(repo, paths, *, branch=None, references=(), protected_index=None,
                              include_merge=False, no_index=False, revision_bound=False):
    """Discover the effective Git inputs before running check-ignore itself."""
    from .git_snapshot import GitSnapshotError
    from .review_finalization_git import FinalizationGitError, RecoveryTargetRecheck, _shared_index_digest, _shared_index_path

    repo = Path(repo)
    revision_bound = revision_bound or branch is not None or bool(references) or include_merge
    names = ("HEAD", "commondir", "config.worktree", "info/exclude")
    if not no_index:
        names += ("index",)
    if include_merge:
        names += ("MERGE_HEAD",)
    try:
        git_paths = tuple(repo / os.fsdecode(line) for line in _git(repo, "rev-parse", "--path-format=absolute",
            "--show-toplevel", "--git-common-dir", *(item for name in names for item in ("--git-path", name))).splitlines())
        if len(git_paths) != len(names) + 2:
            raise GitInputsUnavailable()
        worktree, common, head, common_marker, worktree_config, info_exclude, *controls = git_paths
        anchor = worktree / ".git"
        git_layout = (anchor, common, common_marker, head.with_name("commondir"), *controls)
        if revision_bound:
            git_layout += (head, *(parent / "reftable/tables.list" for parent in dict.fromkeys((common, head.parent))))
        if branch is not None or references:
            refs = (*references, *((branch,) if branch is not None else ()))
            git_layout += (*(parent / ref for ref in refs for parent in dict.fromkeys((common, head.parent))), common / "packed-refs")
        layout = tuple((path, observe_path_identity(path)) for path in git_layout)
        locations, default_excludes = _config_locations(repo, worktree)
        defaults = (*locations, common / "config")
        before_config = [(path, observe_path_identity(path)) for path in defaults]
        worktree_config_enabled = _worktree_config_enabled(repo)
        if worktree_config_enabled:
            before_config.append((worktree_config, observe_path_identity(worktree_config)))
        inputs = {path for path, _ in before_config}
        config_basis = _config_paths(repo, worktree, default_excludes)
        config_paths, conditional_paths, exclude, uses_branch = config_basis
        inputs.update(config_paths)
        # Configuration and other inputs retain their own physical checks even
        # if Git also names them as standard exclude sources.
        standard_excludes = frozenset(path for path in (info_exclude, exclude) if path is not None) - inputs
        inputs.update(standard_excludes)
        checkout_name = None if revision_bound else _checkout_name_observation(repo, common, head, uses_branch=uses_branch)
        # A state-directory check uses Git's --no-index mode. Reading an
        # unrelated index could fail or refresh a shared file already observed
        # by another consumer of this decision.
        require_protected_index = split_index = None
        if not no_index:
            if protected_index is None:
                split_index = _shared_index_path(repo)
            else:
                require_protected_index = partial(protected_index, repo, controls[0])
        named_inputs = tuple((path, _standard_exclude_identity(path) if path in standard_excludes
                              else observe_path_identity(path)) for path in sorted(inputs))
        conditional_inputs = tuple((path, _conditional_config_input(path)) for path in sorted(conditional_paths - inputs))
        worktree_rules = observe_worktree_ignore_rules(repo, paths, worktree=worktree, no_index=no_index)
        # HEAD names the active onbranch condition. The pointers also bind the
        # actual repository used for gitdir and worktree configuration.
        rule_inputs = {path: value for path, value in named_inputs if not isinstance(value, _UnreadableStandardExclude)}
        rule_inputs.update((path, value) for path, value in layout
                           if path in (anchor, head, common_marker, head.with_name("commondir")))
        shared_digest = _shared_index_digest(split_index) if split_index is not None else None
        observation = GitIgnoreInputs(layout, named_inputs, observe_rule_contents(rule_inputs.items()),
                                     split_index, shared_digest, worktree_rules, require_protected_index,
                                     conditional_inputs, standard_excludes, checkout_name)
        if (_worktree_config_enabled(repo) != worktree_config_enabled
                or _config_paths(repo, worktree, default_excludes) != config_basis or not observation.unchanged()
                or any(observe_path_identity(path) != identity for path, identity in before_config)):
            raise GitInputsChanged()
        return observation
    except RecoveryTargetRecheck:
        raise
    except (OSError, PhysicalReadChanged, ValueError, GitSnapshotError, FinalizationGitError) as exc:
        raise GitInputsUnavailable() from exc
