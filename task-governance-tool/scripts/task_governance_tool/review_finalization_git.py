"""Fixed-tree local commit adapter; never stages or writes working-tree content.

Object creation and ref publication are separate effects. The orchestrator must
persist the candidate ID before publication and reconcile an uncertain publish
by observing that exact ref/commit, never by creating another candidate.
"""

from contextlib import ExitStack, contextmanager
from hashlib import file_digest
import os
from pathlib import Path
import subprocess
import time

from .completion import (FULL_GIT_OBJECT_ID, GitCommitReadUnavailable, require_observed_git_reads,
                         resolve_git_commit, safe_git_command, safe_git_environment)
from .git_snapshot import (
    GitSnapshotError, GitSnapshotMismatch, GitSnapshotUnavailable,
    capture_git_snapshot, stream_index_fingerprint, run_git_bytes,
    verify_git_snapshot_commit,
)
from .review_wait_runtime.review_wait_repository import RepositoryError, _path, _physical, _identity
from .review_finalization_basis import valid_commit_message
from .physical_read_guards import PhysicalReadChanged, shared_read_protection, windows_shared_read


class FinalizationGitError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _fail(code="finalization_git_failed"):
    raise FinalizationGitError(code)


def _symbolic_head(repo):
    raw = run_git_bytes(repo, ["symbolic-ref", "--quiet", "HEAD"], output_limit=4096)
    ref = raw.removesuffix(b"\n")
    if not raw.endswith(b"\n") or not ref.startswith(b"refs/") or any(c < 32 or c == 127 for c in ref):
        _fail("finalization_git_unsupported")
    return ref


def branch(repo):
    ref = _symbolic_head(repo)
    if not ref.startswith(b"refs/heads/"):
        _fail("finalization_git_unsupported")
    return ref.decode("utf-8")


def branch_matches(repo, expected_branch):
    try:
        return _symbolic_head(repo) == expected_branch.encode("utf-8")
    except GitSnapshotError as error:
        # symbolic-ref --quiet exits with 1 when HEAD is not symbolic.
        if error.exit_status == 1:
            return False
        raise


def _require_merge_absent(marker, *, present_code="finalization_git_unsupported"):
    try:
        marker.lstat()
    except FileNotFoundError:
        return
    except OSError:
        _fail("finalization_git_unsupported")
    _fail(present_code)


def _git_control_path(repo, name):
    raw = run_git_bytes(repo, ["rev-parse", "--path-format=absolute", "--git-path", name], output_limit=16384)
    path = Path(os.fsdecode(raw.removesuffix(b"\n")))
    if not raw.endswith(b"\n") or b"\0" in raw or path.name != name:
        _fail("finalization_git_unsupported")
    return _path(path)


def require_no_pending_merge(repo, *, present_code="finalization_git_unsupported"):
    _require_merge_absent(_git_control_path(repo, "MERGE_HEAD"), present_code=present_code)


def require_git_root(repo):
    if run_git_bytes(repo, ["rev-parse", "--show-prefix"], output_limit=4096).strip():
        _fail("finalization_git_unsupported")


def matching_snapshot(repo, *, base, fingerprint, expected_branch, classify_incomplete=True):
    if not branch_matches(repo, expected_branch):
        _fail("review_target_mismatch")
    try:
        snapshot = capture_git_snapshot(repo)
    except GitSnapshotMismatch:
        _fail("review_target_mismatch")
    except GitSnapshotError as error:
        if not classify_incomplete:
            # Inside the finalizer only proven transport failures authorize
            # another observation. Intake also handles incomplete snapshots.
            raise
        raise GitSnapshotUnavailable(error.code, error.message, error.field, error.exit_status) from error
    if (not branch_matches(repo, expected_branch)
            or snapshot.base_revision != base or snapshot.fingerprint != fingerprint):
        _fail("review_target_mismatch")
    return snapshot


def _observe_publication_target(repo, expected_branch, snapshot):
    marker = _git_control_path(repo, "MERGE_HEAD")
    _require_merge_absent(marker, present_code="review_target_mismatch")
    if snapshot is not None:
        base, fingerprint = snapshot
        matching_snapshot(repo, base=base, fingerprint=fingerprint, expected_branch=expected_branch)
    elif not branch_matches(repo, expected_branch):
        _fail("review_target_mismatch")
    return marker


def _control_file_identity(path):
    try:
        details = path.lstat()
    except FileNotFoundError:
        return None
    if not _physical(details):
        _fail("finalization_git_unsupported")
    return (*_identity(details), details.st_size, details.st_mtime_ns, details.st_ctime_ns)


def _git_worktree_anchor(repo):
    path = repo / ".git"
    details = path.lstat()
    if _physical(details, directory=True):
        return _identity(details)
    return _control_file_identity(path)


def _git_common_directory(repo):
    raw = run_git_bytes(repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"], output_limit=16384)
    if not raw.endswith(b"\n") or b"\0" in raw:
        _fail("target_unavailable")
    return _path(Path(os.fsdecode(raw[:-1])))


def _reference_identity(path):
    # Git can use an externally located config file. Only observe the identity
    # of the path and its target here; native Git interprets the repository.
    def identity(details):
        return (*_identity(details), details.st_mode, details.st_size, details.st_mtime_ns, details.st_ctime_ns)

    try:
        details = path.lstat()
    except FileNotFoundError:
        return None
    entry = identity(details)
    if _physical(details):
        return entry, entry
    try:
        return entry, identity(path.stat())
    except FileNotFoundError:
        return entry, None


def _checked_out_ref_tip(repo, expected_branch):
    # One native query observes both checkout identity and the selected ref's
    # commit. A separate symbolic-ref and HEAD lookup could join different refs.
    result = run_git_bytes(repo, ["for-each-ref", "--count=1",
        "--format=%(HEAD)%00%(refname)%00%(objectname)%00%(objecttype)%00%(symref)", "--", expected_branch],
        code="target_unavailable", message="Git branch and base could not be observed", output_limit=8192)
    if not result:
        _fail("review_target_mismatch")
    fields = result.removesuffix(b"\n").split(b"\0")
    if len(fields) != 5 or not result.endswith(b"\n") or fields[0] not in (b"*", b" "):
        _fail("target_unavailable")
    checked_out, ref, object_id, object_type, symbolic_target = fields
    revision = object_id.decode("ascii", errors="replace")
    if not FULL_GIT_OBJECT_ID.fullmatch(revision):
        _fail("target_unavailable")
    if checked_out != b"*" or symbolic_target or ref != expected_branch.encode("utf-8"):
        _fail("review_target_mismatch")
    if object_type != b"commit":
        _fail("target_unavailable")
    return revision


def _require_recovery_branch(repo, expected_branch, expected_base):
    if _checked_out_ref_tip(repo, expected_branch) != expected_base:
        _fail("review_target_mismatch")


class RecoveryTargetRecheck(FinalizationGitError):
    """A changed local observation requires revalidation outside a writer."""

    def __init__(self):
        super().__init__("target_unavailable")


def _shared_index_path(repo):
    raw = run_git_bytes(repo, ["rev-parse", "--path-format=absolute", "--shared-index-path"],
                        code="target_unavailable", message="Git shared index could not be observed", output_limit=16384)
    if not raw:
        return None
    path = Path(os.fsdecode(raw.removesuffix(b"\n")))
    prefix = "sharedindex."
    if (not raw.endswith(b"\n") or b"\0" in raw or not path.name.startswith(prefix)
            or not FULL_GIT_OBJECT_ID.fullmatch(path.name.removeprefix(prefix))):
        _fail("target_unavailable")
    return _path(path)


def _shared_index_digest(path):
    if path is None:
        return None
    # Native index reads can refresh a shared index's mtime. Read its physical
    # content to distinguish that from a removed or rewritten backing file.
    try:
        before = _control_file_identity(path)
        if before is None:
            raise RecoveryTargetRecheck()
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not _physical(opened) or _identity(opened) != before[:2]:
                raise RecoveryTargetRecheck()
            digest = file_digest(stream, "sha256").digest()
        if _control_file_identity(path) != before:
            raise RecoveryTargetRecheck()
        return digest
    except FileNotFoundError:
        raise RecoveryTargetRecheck() from None


@contextmanager
def _shared_index_fence(path):
    if path is None:
        yield
        return

    @contextmanager
    def protected_read():
        if os.name == "nt":
            with windows_shared_read(path) as descriptor:
                yield descriptor
        else:
            with path.open("rb") as stream, shared_read_protection(stream.fileno()):
                yield stream.fileno()

    try:
        before = _control_file_identity(path)
        with protected_read() as descriptor:
            details = os.fstat(descriptor)
            if before is None or not _physical(details) or (*_identity(details), details.st_size) != before[:3]:
                raise RecoveryTargetRecheck()
            yield
            after = _control_file_identity(path)
            if after is None or after[:3] != before[:3]:
                raise RecoveryTargetRecheck()
    except (AttributeError, OSError, PhysicalReadChanged) as error:
        raise RecoveryTargetRecheck() from error


def retry_recovery_observation(check):
    """Repeat once after an observation or a proven precommit rollback."""
    try:
        return check()
    except RecoveryTargetRecheck:
        return check()


class RecoveryTargetObservation:
    """Keep one invocation's verified staged snapshot across local admissions."""

    def __init__(self, repo, expected_branch, *, base, fingerprint):
        self.repo = Path(repo)
        self.branch = expected_branch
        self.snapshot = (base, fingerprint)
        self.anchor = None
        self.paths = ()
        self.reference_paths = ()
        self.identities = None
        self.shared_path = None
        self.shared_digest = None
        self.marker = None

    def _identities(self):
        common_pointer = self.paths[1].with_name("commondir")
        return (_git_worktree_anchor(self.repo), *(_control_file_identity(path) for path in self.paths),
                _control_file_identity(common_pointer))

    def _reference_identities(self):
        common, *files = self.reference_paths
        # Other ref writes can change the directory mtime. The identity of the
        # common directory and the files for the bound ref are the relevant facts.
        try:
            details = common.lstat()
        except FileNotFoundError:
            raise RecoveryTargetRecheck() from None
        if not _physical(details, directory=True):
            raise RecoveryTargetRecheck()
        return (_identity(details), *(_reference_identity(path) for path in files))

    def prepare(self):
        anchor = _git_worktree_anchor(self.repo)
        if anchor != self.anchor:
            self.paths = tuple(_git_control_path(self.repo, name) for name in ("index", "HEAD"))
            self.anchor = anchor
        observed = self._identities()
        if observed[0] != anchor:
            raise RecoveryTargetRecheck()
        if observed != self.identities:
            if self.identities is None or (observed[0], observed[-1]) != (self.identities[0], self.identities[-1]):
                common = _git_common_directory(self.repo)
                # Files-backed refs use loose or packed storage. Reftable uses
                # separate manifests for shared and worktree-local refs such as HEAD.
                self.reference_paths = tuple(dict.fromkeys((common, common / self.branch, common / "packed-refs",
                    common / "config", common / "reftable" / "tables.list",
                    self.paths[1].parent / "reftable" / "tables.list")))
            shared_path = _shared_index_path(self.repo)
            shared_digest = _shared_index_digest(shared_path)
            marker = _observe_publication_target(self.repo, self.branch, self.snapshot)
            _require_merge_absent(marker, present_code="review_target_mismatch")
            if _shared_index_digest(shared_path) != shared_digest or self._identities() != observed:
                raise RecoveryTargetRecheck()
            self.shared_path, self.shared_digest = shared_path, shared_digest
            self.identities, self.marker = observed, marker
        return self.confirm

    def confirm(self, check_material, *, confirm_ignored=None, confirm_material=None, publish=None):
        _require_merge_absent(self.marker, present_code="review_target_mismatch")
        if self._identities() != self.identities:
            raise RecoveryTargetRecheck()
        if self.shared_path is not None and _control_file_identity(self.shared_path) is None:
            self.identities = None
            raise RecoveryTargetRecheck()
        # A ref update can leave HEAD and the index unchanged. Keep the same
        # native branch and base on both sides of the mutable material read.
        _require_recovery_branch(self.repo, self.branch, self.snapshot[0])
        result = check_material()
        if self._identities() != self.identities:
            raise RecoveryTargetRecheck()
        try:
            with ExitStack() as protection:
                protection.enter_context(_shared_index_fence(self.shared_path))
                if _shared_index_digest(self.shared_path) != self.shared_digest:
                    raise RecoveryTargetRecheck()
                index = self.paths[0]
                shared = self.shared_path
                shared_identity = _control_file_identity(shared) if shared is not None else None
                if shared is not None and shared_identity is None:
                    raise RecoveryTargetRecheck()
                active = True

                @protection.callback
                def close_index_observation():
                    nonlocal active
                    active = False

                def require_protected_index(repo, current_index):
                    if not active or repo != self.repo or current_index != index or self._identities() != self.identities:
                        raise RecoveryTargetRecheck()
                    if shared is not None:
                        identity = _control_file_identity(shared)
                        if identity is None or identity[:3] != shared_identity[:3]:
                            raise RecoveryTargetRecheck()

                references = self._reference_identities() if confirm_ignored is not None else None
                _require_recovery_branch(self.repo, self.branch, self.snapshot[0])
                if confirm_ignored is not None:
                    confirm_ignored(require_protected_index)
                def check_local():
                    if references is not None and self._reference_identities() != references:
                        raise RecoveryTargetRecheck()
                    if self._identities() != self.identities:
                        raise RecoveryTargetRecheck()
                    _require_merge_absent(self.marker, present_code="review_target_mismatch")
                    return confirm_material(result) if confirm_material is not None else result

                if publish is None:
                    return check_local()

                def before_commit():
                    checked = check_local()
                    # Confirm and release shared-index protection while the
                    # caller can still roll back its first publication.
                    protection.close()
                    return checked

                return publish(check_local(), before_commit)
        except RecoveryTargetRecheck:
            self.identities = None
            raise


def publication_target_matches(repo, expected_branch, *, snapshot=None):
    """Reconcile an admitted offer's branch and merge, optionally capturing its index."""
    try:
        marker = _observe_publication_target(repo, expected_branch, snapshot)
        _require_merge_absent(marker, present_code="review_target_mismatch")
        return True
    except FinalizationGitError as error:
        if error.code == "review_target_mismatch":
            return False
        raise GitSnapshotUnavailable(error.code, "Git target could not be read safely", "review_target_value") from error
    except GitSnapshotUnavailable:
        raise
    except GitSnapshotError as error:
        raise GitSnapshotUnavailable(error.code, error.message, error.field, error.exit_status) from error
    except (RepositoryError, OSError) as error:
        raise GitSnapshotUnavailable("invalid_review_evidence", "Git target could not be read safely",
                                     "review_target_value") from error


def _write(repo, arguments, raw=None):
    """Only this module's fixed plumbing operations reach this private adapter."""
    try:
        result = subprocess.run(
            [*safe_git_command(repo), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *arguments],
            input=raw, stdin=subprocess.DEVNULL if raw is None else None,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
            timeout=15, env=safe_git_environment(), check=False,
        )
    except (OSError, subprocess.SubprocessError):
        _fail("finalization_git_outcome_unknown")
    if result.returncode != 0:
        _fail()
    return result.stdout


def _object_id(raw):
    value = raw.decode("ascii").strip()
    if not FULL_GIT_OBJECT_ID.fullmatch(value):
        _fail("finalization_git_outcome_unknown")
    return value


@contextmanager
def _confirm_git_effect():
    """An unanswered check after a Git write cannot authorize repeating the write."""
    try:
        with require_observed_git_reads():
            yield
    except (GitCommitReadUnavailable, GitSnapshotUnavailable):
        _fail("finalization_git_outcome_unknown")


def _candidate_entries(repo, base, fingerprint, expected_branch):
    """Read and validate the complete index before the first immutable object write."""
    require_git_root(repo)
    require_no_pending_merge(repo)
    matching_snapshot(repo, base=base, fingerprint=fingerprint, expected_branch=expected_branch,
                      classify_incomplete=False)
    directories = {(): {}}

    def consume_entry(entry):
        parts = tuple(entry.path.split(b"/"))
        if any(part in (b"", b".", b"..") for part in parts):
            _fail("finalization_git_unsupported")
        for size in range(1, len(parts)):
            directories.setdefault(parts[:size], {})
        kind = b"commit" if entry.mode == b"160000" else b"blob"
        directories[parts[:-1]][parts[-1]] = (entry.mode, kind, entry.object_id)

    observation = stream_index_fingerprint(repo, base, consume_entry=consume_entry)
    if observation.fingerprint != fingerprint:
        _fail("review_target_mismatch")
    return directories


def _candidate_message(task_id, commit_message):
    if commit_message is None:
        return ("Complete reviewed Task " + task_id + "\n").encode("ascii")
    if not valid_commit_message(commit_message):
        _fail("handoff_invalid_input")
    return f"{commit_message}\n\nTask: {task_id}\n".encode("utf-8")


def require_candidate_message(repo, candidate, task_id, commit_message):
    """An already saved object must carry the subject bound to its original preparation."""
    commit = resolve_git_commit(repo, candidate)
    payload = run_git_bytes(repo, ["cat-file", "commit", commit], code="review_target_mismatch",
                            field="completion_revision", message="completion commit could not be inspected")
    if payload.partition(b"\n\n")[2] != _candidate_message(task_id, commit_message):
        _fail("review_target_mismatch")


def create_candidate(repo, *, base, fingerprint, expected_branch, task_id, commit_message=None, git_validation=None,
                     read_inputs=lambda read, *args: read(*args)):
    """Create immutable objects from the reviewed entries, leaving refs untouched."""
    options = ["-c", "commit.gpgSign=false"]
    message = _candidate_message(task_id, commit_message)
    if commit_message is not None:
        options += ["-c", "i18n.commitEncoding=UTF-8"]
    directories = read_inputs(_candidate_entries, repo, base, fingerprint, expected_branch)
    for parts in sorted(directories, key=len, reverse=True):
        raw = b"".join(mode + b" " + kind + b" " + oid + b"\t" + name + b"\0"
                       for name, (mode, kind, oid) in sorted(directories[parts].items()))
        tree = _object_id(_write(repo, ["mktree", "-z"], raw))
        if parts:
            directories[parts[:-1]][parts[-1]] = (b"040000", b"tree", tree.encode("ascii"))
    # Only stdin carries the retained text; Git never evaluates it as an option or command.
    candidate = _object_id(_write(repo, [*options, "commit-tree", tree, "-p", base], message))
    with _confirm_git_effect():
        verify_git_snapshot_commit(repo, candidate, expected_base_revision=base, expected_fingerprint=fingerprint,
                                   git_validation=git_validation)
        matching_snapshot(repo, base=base, fingerprint=fingerprint, expected_branch=expected_branch,
                          classify_incomplete=False)
    return candidate


@contextmanager
def _git_locks(repo):
    """Exclude index writers; Git's ref transaction owns HEAD and branch locks."""
    owned = []
    try:
        for name in ("index",):
            raw = run_git_bytes(repo, ["rev-parse", "--path-format=absolute", "--git-path", name], output_limit=16384)
            path = _path(Path(os.fsdecode(raw.rstrip(b"\n")) + ".lock"))
            try:
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except FileExistsError:
                _fail("finalization_git_busy")
            try:
                identity = _identity(os.fstat(descriptor))
                owned.append((path, identity))
            finally:
                os.close(descriptor)
        head = run_git_bytes(repo, ["rev-parse", "--path-format=absolute", "--git-path", "HEAD"], output_limit=16384)
        if os.path.lexists(os.fsdecode(head.rstrip(b"\n")) + ".lock"):
            _fail("finalization_git_busy")
        yield
    finally:
        for path, identity in reversed(owned):
            details = path.lstat()
            if not _physical(details) or _identity(details) != identity:
                _fail("finalization_git_outcome_unknown")
            path.unlink()


def published(repo, *, candidate, base, fingerprint, expected_branch, git_validation=None):
    """Observe publication; a different ref or HEAD never authorizes replay."""
    if _checked_out_ref_tip(repo, expected_branch) != candidate:
        return False
    verify_git_snapshot_commit(repo, candidate, expected_base_revision=base, expected_fingerprint=fingerprint,
                               git_validation=git_validation)
    return _checked_out_ref_tip(repo, expected_branch) == candidate


def observe_publication(repo, *, base, fingerprint, expected_branch, candidate=None,
                        phase="not_started", manual_commit=None, git_validation=None):
    """Observe the exact publication on its original branch, independently of the index.

    The ref outcome is independent of the staged index and of review verdicts.
    A base observation cannot disprove an earlier commit dispatch.
    Confirmed publication can precede the tip; confirmed absence returns None.
    """
    expected = manual_commit or candidate
    if phase == "succeeded":
        if expected is None:
            _fail("review_target_mismatch")
        verify_git_snapshot_commit(repo, expected, expected_base_revision=base, expected_fingerprint=fingerprint,
                                   git_validation=git_validation)
        tip = _checked_out_ref_tip(repo, expected_branch)
        contained = tip == expected
        if not contained:
            try:
                run_git_bytes(repo, ["merge-base", "--is-ancestor", expected, tip],
                              code="target_unavailable", field="completion_revision",
                              message="The original branch history could not be observed")
                contained = True
            except GitSnapshotError as error:
                if error.exit_status != 1:
                    raise
        if _checked_out_ref_tip(repo, expected_branch) != tip:
            _fail("review_target_mismatch")
        return expected if contained else None
    if expected is not None and published(repo, candidate=expected, base=base, fingerprint=fingerprint,
                                         expected_branch=expected_branch, git_validation=git_validation):
        return expected
    if phase == "dispatching":
        _fail("finalization_git_outcome_unknown")
    tip = _checked_out_ref_tip(repo, expected_branch)
    if tip == base:
        return None
    verify_git_snapshot_commit(repo, tip, expected_base_revision=base, expected_fingerprint=fingerprint,
                               git_validation=git_validation)
    if _checked_out_ref_tip(repo, expected_branch) != tip:
        _fail("review_target_mismatch")
    return tip


def require_published_revision(repo, *, expected_branch, revision):
    """Recheck the ref after its immutable revision has been validated."""
    if _checked_out_ref_tip(repo, expected_branch) != revision:
        _fail("review_target_mismatch")


def require_recorded_publication(repo, *, revision, base, fingerprint, expected_branch, git_validation=None):
    """Freshly qualify only an already confirmed publication for completion."""
    if revision is None or observe_publication(repo, candidate=revision, phase="succeeded", base=base,
            fingerprint=fingerprint, expected_branch=expected_branch, git_validation=git_validation) != revision:
        _fail("review_target_mismatch")


def require_historical_publication(repo, *, revision, base, fingerprint, expected_branch):
    """Confirm that a completed snapshot remains in its original branch history."""
    verify_git_snapshot_commit(repo, revision, expected_base_revision=base, expected_fingerprint=fingerprint)
    tip = resolve_git_commit(repo, expected_branch)
    if tip != revision:
        run_git_bytes(repo, ["merge-base", "--is-ancestor", revision, tip],
                      code="review_target_mismatch", field="completion_revision",
                      message="The original branch history does not establish the published revision")
    if resolve_git_commit(repo, expected_branch) != tip:
        _fail("review_target_mismatch")


def _publish_transaction(repo, *, candidate, base, expected_branch, revalidate, before_commit):
    """Prepare Git's own locks, inspect HEAD while held, then commit once.

    Git implicitly locks/logs HEAD when updating its current referent; an
    additional symref-verify on HEAD would be a duplicate update. Ref backends
    without the observable physical HEAD lock retain the manual route.
    """
    process = None
    try:
        process = subprocess.Popen([*safe_git_command(repo), "-c", "core.hooksPath=" + os.devnull,
            "update-ref", "--stdin", "--no-deref", "-m", "taskgov reviewed completion"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, env=safe_git_environment(), shell=False)
        os.set_blocking(process.stdout.fileno(), False)
        def exchange(raw, expected):
            process.stdin.write(raw)
            process.stdin.flush()
            output = bytearray()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    chunk = os.read(process.stdout.fileno(), 1024)
                except BlockingIOError:
                    chunk = None
                if chunk:
                    output.extend(chunk)
                    if bytes(output) == expected:
                        return
                    if not expected.startswith(output):
                        _fail("finalization_git_outcome_unknown")
                elif chunk == b"" or process.poll() is not None:
                    _fail()
                time.sleep(0.005)
            _fail("finalization_git_outcome_unknown")
        exchange(("start\nupdate " + expected_branch + " " + candidate + " " + base
                  + "\nprepare\n").encode("utf-8"), b"start: ok\nprepare: ok\n")
        head = run_git_bytes(repo, ["rev-parse", "--path-format=absolute", "--git-path", "HEAD"], output_limit=16384)
        lock = _path(Path(os.fsdecode(head.rstrip(b"\n")) + ".lock"))
        if not _physical(lock.lstat()) or not branch_matches(repo, expected_branch):
            _fail("review_target_mismatch")
        revalidate()
        # HEAD.lock and MERGE_HEAD belong to this worktree, including linked worktrees.
        _require_merge_absent(lock.with_name("MERGE_HEAD"))
        before_commit()
        try:
            exchange(b"commit\n", b"commit: ok\n")
        except FinalizationGitError:
            _fail("finalization_git_outcome_unknown")
        process.stdin.close()
        if process.wait(timeout=15) != 0:
            _fail("finalization_git_outcome_unknown")
    except (OSError, subprocess.SubprocessError):
        _fail("finalization_git_outcome_unknown")
    finally:
        if process is not None:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()  # EOF aborts an uncommitted transaction.
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            process.stdout.close()


def publish_candidate(repo, *, candidate, base, fingerprint, expected_branch, revalidate=lambda: None,
                      before_commit=lambda: None, git_validation=None):
    """CAS the existing branch after exact checks, then verify the actual result.

    The caller persists publishing intent via before_commit under the prepared
    ref locks. Failure after that boundary requires observation of the ref.
    """
    verify_git_snapshot_commit(repo, candidate, expected_base_revision=base, expected_fingerprint=fingerprint,
                               git_validation=git_validation)
    with _git_locks(repo):
        matching_snapshot(repo, base=base, fingerprint=fingerprint, expected_branch=expected_branch)
        revalidate()
        matching_snapshot(repo, base=base, fingerprint=fingerprint, expected_branch=expected_branch)
        _publish_transaction(repo, candidate=candidate, base=base, expected_branch=expected_branch,
                             revalidate=revalidate, before_commit=before_commit)
        with _confirm_git_effect():
            if not published(repo, candidate=candidate, base=base, fingerprint=fingerprint,
                             expected_branch=expected_branch, git_validation=git_validation):
                _fail("finalization_git_outcome_unknown")
    return candidate
