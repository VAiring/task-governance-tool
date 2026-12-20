"""Real isolated Git checks for the sole integrated local-commit exception."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
import tempfile
import shutil
import stat
import subprocess
import unittest
from unittest.mock import patch
from pathlib import Path

from tests.test_git_snapshot import git, init_git_repo, capture_git_snapshot, commit_tree, repository_file_state
from tests.git_project_fixture_support import GitProjectImage
from task_governance_tool.git_snapshot import (
    GIT_CAPTURE_BYTE_LIMIT, GitSnapshotError, stream_index_fingerprint,
    stream_tree_entries, verify_git_snapshot_commit,
)
from task_governance_tool.artifact_manifest import observe_staged_git_manifest, build_artifact_entries
from task_governance_tool import review_finalization_git as adapter
from task_governance_tool import git_snapshot as snapshots


class FinalizationGitTests(unittest.TestCase):
    def test_confirmed_publication_uses_original_history_and_rechecks_before_completion(self):
        with self.project() as (repo, binding):
            candidate = adapter.create_candidate(repo, **binding, task_id="tg_task_0123456789abcdef")
            adapter.publish_candidate(repo, candidate=candidate, **binding)
            for descendant in (False, True):
                if descendant:
                    git(repo, "commit", "--allow-empty", "-m", "Later history")
                self.assertEqual(adapter.observe_publication(repo, candidate=candidate, phase="succeeded", **binding), candidate)
                adapter.require_recorded_publication(repo, revision=candidate, **binding)
            git(repo, "branch", "only-copy", candidate)
            git(repo, "update-ref", binding["expected_branch"], binding["base"])
            self.assertIsNone(adapter.observe_publication(repo, candidate=candidate, phase="succeeded", **binding))
            with self.assertRaisesRegex(adapter.FinalizationGitError, "review_target_mismatch"):
                adapter.require_recorded_publication(repo, revision=candidate, **binding)
            with self.assertRaisesRegex(adapter.FinalizationGitError, "finalization_git_outcome_unknown"):
                adapter.observe_publication(repo, candidate=candidate, phase="dispatching", **binding)

    def test_confirmed_publication_distinguishes_ancestry_read_failure_and_ref_drift(self):
        with self.project() as (repo, binding):
            candidate = adapter.create_candidate(repo, **binding, task_id="tg_task_0123456789abcdef")
            adapter.publish_candidate(repo, candidate=candidate, **binding)
            git(repo, "commit", "--allow-empty", "-m", "Later history")
            original = adapter.run_git_bytes
            def unavailable(path, args, **options):
                if args[:2] == ["merge-base", "--is-ancestor"]:
                    raise GitSnapshotError("target_unavailable", "Fixture Git failure", "completion_revision", exit_status=128)
                return original(path, args, **options)
            with patch.object(adapter, "run_git_bytes", side_effect=unavailable), self.assertRaises(GitSnapshotError):
                adapter.observe_publication(repo, candidate=candidate, phase="succeeded", **binding)
            tip = git(repo, "rev-parse", "HEAD").stdout.strip()
            with patch.object(adapter, "_checked_out_ref_tip", side_effect=[tip, binding["base"]]), \
                    self.assertRaisesRegex(adapter.FinalizationGitError, "review_target_mismatch"):
                adapter.observe_publication(repo, candidate=candidate, phase="succeeded", **binding)

    def test_retained_subject_and_bound_trailer_are_exact_utf8_commit_bytes(self):
        subject = "  " + "正しい件名" * 42 + " --amend \"quoted\"\t "
        task_id = "tg_task_0123456789abcdef"
        with self.project() as (repo, binding):
            git(repo, "config", "i18n.commitEncoding", "ISO-8859-1")
            candidate = adapter.create_candidate(repo, **binding, task_id=task_id, commit_message=subject)
            raw = subprocess.check_output(["git", "-C", str(repo), "cat-file", "commit", candidate])
            self.assertEqual(raw.split(b"\n\n", 1)[1], f"{subject}\n\nTask: {task_id}\n".encode("utf-8"))
            adapter.publish_candidate(repo, candidate=candidate, **binding)
            self.assertTrue(adapter.published(repo, candidate=candidate, **binding))
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), candidate)

    def test_legacy_candidate_has_original_message_and_invalid_subject_has_no_git_effect(self):
        task_id = "tg_task_0123456789abcdef"
        with self.project() as (repo, binding):
            candidate = adapter.create_candidate(repo, **binding, task_id=task_id)
            raw = subprocess.check_output(["git", "-C", str(repo), "cat-file", "commit", candidate])
            self.assertEqual(raw.split(b"\n\n", 1)[1], ("Complete reviewed Task " + task_id + "\n").encode())
            with patch.object(adapter, "_write") as write:
                for invalid in (" ", "two\nlines", "trailing\r", "bad\x00text", "\u2028", "\ud800",
                                "x" * 8192, "件" * 1400):
                    with self.subTest(invalid=repr(invalid)), self.assertRaises(adapter.FinalizationGitError):
                        adapter.create_candidate(repo, **binding, task_id=task_id, commit_message=invalid)
                write.assert_not_called()

    def test_branch_detached_during_snapshot_is_a_confirmed_mismatch(self):
        with self.project() as (repo, binding):
            def detach_after_snapshot(path):
                snapshot = capture_git_snapshot(path)
                git(path, "switch", "--detach", binding["base"])
                return snapshot

            with patch.object(adapter, "capture_git_snapshot", side_effect=detach_after_snapshot):
                with self.assertRaises(adapter.FinalizationGitError) as mismatch:
                    adapter.matching_snapshot(repo, **binding)
            self.assertEqual(mismatch.exception.code, "review_target_mismatch")
            # No bound branch exists when preparing a new offer from detached HEAD.
            with self.assertRaises(GitSnapshotError) as detached:
                adapter.branch(repo)
            self.assertEqual(detached.exception.exit_status, 1)

            git(repo, "tag", "same-commit", binding["base"])
            git(repo, "symbolic-ref", "HEAD", "refs/tags/same-commit")
            self.assertFalse(adapter.branch_matches(repo, binding["expected_branch"]))
            with self.assertRaises(adapter.FinalizationGitError):
                adapter.branch(repo)

    def test_publication_target_refuses_a_merge_started_during_snapshot(self):
        with self.project() as (repo, binding):
            marker = repo / ".git" / "MERGE_HEAD"
            compare = adapter.matching_snapshot

            def start_merge(*args, **kwargs):
                actual = compare(*args, **kwargs)
                marker.write_text(binding["base"] + "\n", encoding="ascii")
                return actual

            snapshot = (binding["base"], binding["fingerprint"])
            self.assertTrue(adapter.publication_target_matches(repo, binding["expected_branch"], snapshot=snapshot))
            with patch.object(adapter, "matching_snapshot", side_effect=start_merge) as observed:
                self.assertFalse(adapter.publication_target_matches(repo, binding["expected_branch"], snapshot=snapshot))
                observed.assert_called_once()
            self.assertTrue(marker.is_file())

    def test_recovery_observation_refuses_index_tip_or_effective_branch_drift(self):
        project = self.project_copies()
        for changed in ("index", "tip", "effective_branch", "merge", "checkout"):
            with self.subTest(changed=changed), project() as (repo, binding):
                def verify_no_git_lock():
                    self.assertFalse((repo / ".git" / "index.lock").exists())

                target = adapter.RecoveryTargetObservation(repo, **binding)
                with patch.object(adapter, "matching_snapshot", wraps=adapter.matching_snapshot) as observe:
                    target.prepare()(verify_no_git_lock)
                    target.prepare()(verify_no_git_lock)
                    observe.assert_called_once()
                with patch.object(adapter, "run_git_bytes", wraps=adapter.run_git_bytes) as git_reads:
                    target.confirm(verify_no_git_lock)
                    self.assertEqual([call.args[1][0] for call in git_reads.call_args_list],
                                     ["for-each-ref", "for-each-ref"])

                def change_during_paths():
                    if changed == "index":
                        (repo / "nested" / "reviewed.txt").write_text("different\n", encoding="utf-8")
                        git(repo, "add", "nested/reviewed.txt")
                    elif changed == "tip":
                        tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
                        tip = commit_tree(repo, tree, binding["base"], message="New base")
                        git(repo, "update-ref", binding["expected_branch"], tip, binding["base"])
                    elif changed == "effective_branch":
                        git(repo, "branch", "sibling")
                        git(repo, "symbolic-ref", binding["expected_branch"], "refs/heads/sibling")
                        self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), binding["base"])
                    elif changed == "merge":
                        (repo / ".git" / "MERGE_HEAD").write_bytes(binding["base"].encode("ascii") + b"\n")
                    else:
                        git(repo, "switch", "-c", "sibling")

                def confirm():
                    target.prepare()(change_during_paths)

                with self.assertRaises(adapter.FinalizationGitError) as mismatch:
                    adapter.retry_recovery_observation(confirm)
                self.assertEqual(mismatch.exception.code, "review_target_mismatch")
                if changed != "merge":
                    self.assertEqual(adapter.branch_matches(repo, binding["expected_branch"]),
                                     changed not in {"effective_branch", "checkout"})
                if changed == "effective_branch":
                    adapter._require_recovery_branch(repo, "refs/heads/sibling", binding["base"])

    def test_recovery_branch_rejects_alias_with_stale_checked_out_marker(self):
        with self.project() as (repo, binding):
            git(repo, "branch", "sibling")
            git(repo, "symbolic-ref", binding["expected_branch"], "refs/heads/sibling")
            read_git = adapter.run_git_bytes

            def stale_marker(*args, **kwargs):
                row = read_git(*args, **kwargs)
                self.assertTrue(row.startswith(b" \0"), row)
                return b"*" + row[1:]

            with patch.object(adapter, "run_git_bytes", side_effect=stale_marker):
                with self.assertRaises(adapter.FinalizationGitError) as mismatch:
                    adapter._require_recovery_branch(repo, binding["expected_branch"], binding["base"])
            self.assertEqual(mismatch.exception.code, "review_target_mismatch")

    def test_recovery_observation_accepts_an_index_rewrite_with_the_same_staged_target(self):
        with self.project() as (repo, binding):
            index = repo / ".git" / "index"
            before = index.read_bytes()
            target = adapter.RecoveryTargetObservation(repo, **binding)
            checked = []

            def confirm():
                def rewrite_once():
                    if not checked:
                        version = 2 if int.from_bytes(before[4:8], "big") == 4 else 4
                        git(repo, "update-index", f"--index-version={version}")
                        self.assertNotEqual(index.read_bytes(), before)
                    checked.append(True)

                target.prepare()(rewrite_once)

            with patch.object(adapter, "matching_snapshot", wraps=adapter.matching_snapshot) as observe:
                adapter.retry_recovery_observation(confirm)
            self.assertEqual(checked, [True, True])
            self.assertEqual(observe.call_count, 2)
            self.assertEqual(capture_git_snapshot(repo).fingerprint, binding["fingerprint"])

    def test_recovery_reobserves_split_index_content_and_refuses_a_missing_backing_file(self):
        with self.project() as (repo, binding):
            git(repo, "update-index", "--split-index")
            shared = Path(git(repo, "rev-parse", "--path-format=absolute", "--shared-index-path").stdout.strip())
            saved = shared.with_suffix(".held-by-fixture")
            index = repo / ".git" / "index"
            original_index = index.read_bytes()
            target = adapter.RecoveryTargetObservation(repo, **binding)
            with patch.object(adapter, "matching_snapshot", wraps=adapter.matching_snapshot) as compare:
                # Native reads refresh the shared file's timestamps, without changing staged content.
                target.prepare()(lambda: git(repo, "ls-files", "--stage"))
                target.prepare()(lambda: git(repo, "ls-files", "--stage"))
                compare.assert_called_once()

                def remove_backing_file():
                    shared.rename(saved)
                    self.assertEqual(index.read_bytes(), original_index)

                try:
                    with self.assertRaises(adapter.RecoveryTargetRecheck):
                        target.prepare()(remove_backing_file)
                finally:
                    saved.rename(shared)
                target.prepare()(lambda: None)
                self.assertEqual(compare.call_count, 2)

    def test_recovery_rechecks_atomic_plan_rewrite_before_retrying_preparation(self):
        from contextlib import nullcontext
        from tests.test_review_preparation_repository import record
        from task_governance_tool import review_handoff_transport as files, verification_runner_plan as plans
        from task_governance_tool.physical_read_guards import observe_path_identity
        from task_governance_tool.review_handoff_preparation import _observe_recovery_plan
        from task_governance_tool.review_preparation_repository import PreparationRepository

        project = self.project_copies()
        variations = [(False, False), (True, False)]
        if os.name == "nt":
            variations.append((True, True))
        for changed, mapped in variations:
            with self.subTest(changed=changed, mapped=mapped), project() as (repo, _):
                (repo / ".git/info/exclude").write_bytes(b"/recovery-skill/\n")
                root = repo / "recovery-skill"
                plan = root / plans.PLAN_RELATIVE_PATH
                plan.parent.mkdir(parents=True)
                plan.write_bytes(b'{"version":2,"plan_id":"fixture","trusted_local":true,"entries":[]}')
                raw = plan.read_bytes()
                digest = "sha256:" + sha256(raw).hexdigest()
                journal = PreparationRepository(root / "prepare.sqlite")
                saved = record()
                checks = []

                def issue():
                    if checks:
                        self.assertTrue(journal.is_unissued())
                        self.assertEqual(journal.path.read_bytes(), b"")
                    confirm = _observe_recovery_plan(repo, root, digest)

                    def validate_before_commit():
                        if not checks:
                            if mapped:
                                import mmap

                                before = observe_path_identity(plan)
                                replacement = raw.replace(b"fixture", b"fixturz")
                                with plan.open("r+b") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_WRITE) as view:
                                    view[:] = replacement
                                    view.flush()
                                self.assertEqual(plan.read_bytes(), replacement)
                                self.assertEqual(observe_path_identity(plan), before)
                            else:
                                replacement = plan.with_suffix(".next")
                                replacement.write_bytes(raw.replace(b"true", b"false") if changed else raw)
                                replacement.replace(plan)
                        checks.append(True)
                        confirm()

                    with journal.serial(initial=saved, admit=lambda: nullcontext(validate_before_commit),
                                        recover_unissued=True):
                        pass

                with patch.object(plans, "capture_verification_runner_plan",
                                  wraps=plans.capture_verification_runner_plan) as observe:
                    if changed:
                        with self.assertRaisesRegex(files.HandoffError, "review_packet_stale"):
                            adapter.retry_recovery_observation(issue)
                        self.assertTrue(journal.is_unissued())
                        self.assertEqual(checks, [True])
                    else:
                        adapter.retry_recovery_observation(issue)
                        self.assertEqual(journal.read_current(), saved)
                        self.assertEqual(checks, [True, True])
                    self.assertEqual(observe.call_count, 2)

    def test_recovery_checks_packet_and_each_output_at_both_ignore_barriers(self):
        from task_governance_tool import review_handoff_transport as files

        project = self.project_copies()
        for change in ("packet", "all_ignore", "one_ignore", "output_appears", "output_disappears"):
            with self.subTest(change=change), project() as (repo, binding):
                directory = repo / "recovery-output"
                directory.mkdir()
                ignore = directory / ".gitignore"
                ignore.write_bytes(b"*.json\n")
                packet = directory / "packet.json"
                outputs = (directory / "review-1.json", directory / "review-2.json")
                names = tuple(path.relative_to(repo).as_posix() for path in (packet, *outputs))
                packet.write_bytes(b"{}")
                if change == "output_disappears":
                    outputs[0].write_bytes(b"{}")
                check_ignored = files._require_recovery_ignored
                observed = []

                def change_between_observations(root, checked):
                    observed.append(checked)
                    if len(observed) == 2:
                        if change == "packet":
                            packet.write_bytes(b'{"changed":true}')
                        elif change == "all_ignore":
                            ignore.write_bytes(b"")
                        elif change == "one_ignore":
                            ignore.write_bytes(b"*.json\n!review-1.json\n")
                        elif change == "output_appears":
                            outputs[0].write_bytes(b"{}")
                        else:
                            outputs[0].unlink()
                    return check_ignored(root, checked)

                snapshot = adapter.RecoveryTargetObservation(repo, **binding)
                with patch.object(files, "_require_recovery_ignored", side_effect=change_between_observations):
                    def check():
                        return files.check_recovery_material(repo, names[0], names[1:], b"{}", snapshot.prepare(),
                                                             changed_code="review_continuation_basis_changed")

                    if change in {"all_ignore", "one_ignore", "packet"}:
                        with self.assertRaisesRegex(files.HandoffError, "handoff_ignore_required|review_continuation_basis_changed"):
                            check()
                    else:
                        self.assertTrue(check())
                self.assertEqual(observed, [names, names])

    def test_recovery_publication_rechecks_local_facts_before_commit_without_git(self):
        from contextlib import nullcontext
        from tests.test_review_preparation_repository import record
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.review_preparation_repository import PreparationRepository

        with self.project() as (repo, binding):
            (repo / ".git/info/exclude").write_bytes(b"/recovery-output/\n")
            directory = repo / "recovery-output"
            directory.mkdir()
            packet = directory / "packet.json"
            packet.write_bytes(b"{}")
            journal = PreparationRepository(directory / "preparation.sqlite")
            index = repo / ".git/index"
            saved = record()
            observation = adapter.RecoveryTargetObservation(repo, **binding)
            samples = []

            def issue():
                if samples:
                    self.assertTrue(journal.is_unissued())
                    self.assertEqual(journal.path.read_bytes(), b"")

                def publish(outputs, confirm_local):
                    self.assertFalse(outputs)

                    def before_commit():
                        calls = git_reads.call_count
                        if not samples:
                            replacement = index.with_suffix(".fixture")
                            replacement.write_bytes(index.read_bytes())
                            replacement.replace(index)
                        samples.append(calls)
                        try:
                            self.assertFalse(confirm_local())
                        finally:
                            self.assertEqual(git_reads.call_count, calls)

                    with journal.serial(initial=saved, admit=lambda: nullcontext(before_commit), recover_unissued=True):
                        pass

                files.check_recovery_material(repo, "recovery-output/packet.json", ("recovery-output/review-1.json",),
                    b"{}", observation.prepare(), changed_code="handoff_file_changed", publish=publish)

            with patch.object(adapter, "run_git_bytes", wraps=adapter.run_git_bytes) as git_reads:
                adapter.retry_recovery_observation(issue)
            first, second = samples
            self.assertLess(first, second)
            self.assertEqual(journal.read_current(), saved)

    @unittest.skipUnless(os.name == "nt", "requires Windows mapped-write observation")
    def test_recovery_publication_rolls_back_when_mapped_packet_bytes_change(self):
        from contextlib import nullcontext
        import mmap
        from tests.test_review_preparation_repository import record
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.physical_read_guards import observe_path_identity
        from task_governance_tool.review_preparation_repository import PreparationRepository

        with self.project() as (repo, binding):
            (repo / ".git/info/exclude").write_bytes(b"/recovery-output/\n")
            directory = repo / "recovery-output"
            directory.mkdir()
            packet = directory / "packet.json"
            packet.write_bytes(b"{}")
            journal = PreparationRepository(directory / "preparation.sqlite")
            saved = record()
            observation = adapter.RecoveryTargetObservation(repo, **binding)

            def attempt(*, change):
                def publish(outputs, confirm_local):
                    self.assertFalse(outputs)

                    def before_commit():
                        if change:
                            previous = observe_path_identity(packet)
                            with packet.open("r+b") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_WRITE) as view:
                                view[:] = b"[]"
                                view.flush()
                            self.assertEqual(packet.read_bytes(), b"[]")
                            self.assertEqual(observe_path_identity(packet), previous)
                        self.assertFalse(confirm_local())

                    with journal.serial(initial=saved, admit=lambda: nullcontext(before_commit), recover_unissued=True):
                        pass

                files.check_recovery_material(repo, "recovery-output/packet.json", ("recovery-output/review-1.json",),
                    b"{}", observation.prepare(), changed_code="handoff_file_changed", publish=publish)

            with self.assertRaises(files.HandoffError) as refused:
                attempt(change=True)
            self.assertEqual(refused.exception.code, "handoff_file_changed")
            self.assertTrue(journal.is_unissued())
            self.assertEqual(journal.path.read_bytes(), b"")
            packet.write_bytes(b"{}")
            attempt(change=False)
            self.assertEqual(journal.read_current(), saved)

    def test_recovery_rolls_back_when_final_native_ref_read_outlasts_local_material(self):
        from contextlib import nullcontext
        from tests.test_review_preparation_repository import record
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.review_preparation_repository import PreparationRepository

        project = self.project_copies()
        for change in ("packet", "output", "packet_ignore", "output_ignore", "repository_exclude"):
            with self.subTest(change=change), project() as (repo, binding):
                material = repo / "recovery-output"
                material.mkdir()
                ignore = (repo / ".git" / "info" / "exclude" if change == "repository_exclude"
                          else material / ".gitignore")
                ignore.write_bytes(b"*.json\n")
                packet, output = material / "packet.json", material / "review-1.json"
                packet.write_bytes(b"{}")
                journal = PreparationRepository(repo / "prepare.sqlite")
                confirm_git = adapter.RecoveryTargetObservation(repo, **binding).prepare()
                require_branch = adapter._require_recovery_branch
                reads = []

                def change_after_ref_read(*args):
                    require_branch(*args)
                    reads.append(True)
                    if len(reads) == 2:
                        if change in ("packet", "output"):
                            changed = packet if change == "packet" else output
                            changed.write_bytes(b'{"later":true}')
                        else:
                            name = packet.name if change == "packet_ignore" else output.name
                            ignore.write_bytes(f"*.json\n!{name}\n".encode("ascii"))

                def before_commit():
                    paths = tuple(path.relative_to(repo).as_posix() for path in (packet, output))
                    if files.check_recovery_material(repo, paths[0], paths[1:], b"{}", confirm_git,
                                                    changed_code="review_continuation_basis_changed"):
                        files.fail("handoff_destination_exists")

                reason = {"packet": "review_continuation_basis_changed", "output": "handoff_destination_exists"}.get(
                    change, "handoff_ignore_required")
                with patch.object(adapter, "_require_recovery_branch", side_effect=change_after_ref_read):
                    with self.assertRaisesRegex(files.HandoffError, reason), journal.serial(
                            initial=record(), admit=lambda: nullcontext(before_commit), recover_unissued=True):
                        self.fail("Changed material reached preparation publication")
                self.assertEqual(len(reads), 2)
                self.assertTrue(journal.is_unissued())
                self.assertEqual(journal.path.read_bytes(), b"")

    def test_recovery_reobserves_a_ref_update_during_the_terminal_ignore_check(self):
        from task_governance_tool import review_handoff_transport as files

        project = self.project_copies()
        for storage in ("loose", "packed", "reftable", "linked", "split"):
            with self.subTest(storage=storage), project() as (repo, binding):
                if storage == "packed":
                    git(repo, "pack-refs", "--all")
                elif storage == "reftable":
                    help_result = subprocess.run(["git", "refs", "migrate", "-h"], capture_output=True, check=False)
                    if b"--ref-format" not in help_result.stdout + help_result.stderr:
                        self.skipTest("Git does not support native ref migration")
                    git(repo, "refs", "migrate", "--ref-format=reftable")
                elif storage == "linked":
                    linked = repo.with_name(repo.name + "-linked")
                    git(repo, "worktree", "add", "-b", "linked-review", str(linked))
                    reviewed = Path("nested") / "reviewed.txt"
                    (linked / reviewed.parent).mkdir()
                    shutil.copyfile(repo / reviewed, linked / reviewed)
                    git(linked, "add", "nested/reviewed.txt")
                    repo = linked
                    binding = dict(binding, expected_branch=adapter.branch(repo))
                elif storage == "split":
                    git(repo, "update-index", "--split-index")
                tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
                other_tip = commit_tree(repo, tree, binding["base"], message="Changed branch tip")
                (repo / ".gitignore").write_bytes(b"packet.json\nreview-1.json\n")
                (repo / "packet.json").write_bytes(b"{}")
                target = adapter.RecoveryTargetObservation(repo, **binding)
                require_ignored = files._require_recovery_ignored
                checks = []

                def change_ref_after_ignore(root, names):
                    require_ignored(root, names)
                    checks.append(names)
                    if len(checks) == 2:
                        git(repo, "update-ref", binding["expected_branch"], other_tip, binding["base"])

                def observe():
                    return files.check_recovery_material(repo, "packet.json", ("review-1.json",), b"{}",
                        target.prepare(), changed_code="handoff_file_changed")

                self.assertFalse(observe())
                with patch.object(files, "_require_recovery_ignored", side_effect=change_ref_after_ignore):
                    with self.assertRaisesRegex(adapter.FinalizationGitError, "review_target_mismatch"):
                        adapter.retry_recovery_observation(observe)
                self.assertEqual(checks, [("packet.json", "review-1.json")] * 2)

    def test_recovery_rolls_back_ignore_withdrawal_during_shared_index_read(self):
        from contextlib import nullcontext
        from tests.test_review_preparation_repository import record
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.review_preparation_repository import PreparationRepository

        project = self.project_copies()
        for withdrawn in ("packet.json", "review-1.json"):
            with self.subTest(withdrawn=withdrawn), project() as (repo, binding):
                git(repo, "update-index", "--split-index")
                ignore = repo / ".gitignore"
                ignore.write_bytes(b"*.json\n")
                (repo / "packet.json").write_bytes(b"{}")
                journal = PreparationRepository(repo / "prepare.sqlite")
                confirm_git = adapter.RecoveryTargetObservation(repo, **binding).prepare()
                digest = adapter.file_digest

                def withdraw_during_read(stream, algorithm):
                    ignore.write_bytes(f"*.json\n!{withdrawn}\n".encode("ascii"))
                    return digest(stream, algorithm)

                def before_commit():
                    self.assertFalse(files.check_recovery_material(repo, "packet.json", ("review-1.json",), b"{}",
                        confirm_git, changed_code="handoff_file_changed"))

                with patch.object(adapter, "file_digest", side_effect=withdraw_during_read) as read:
                    with self.assertRaisesRegex(files.HandoffError, "handoff_ignore_required"), journal.serial(
                            initial=record(), admit=lambda: nullcontext(before_commit), recover_unissued=True):
                        self.fail("Withdrawn ignore reached preparation publication")
                    read.assert_called_once()
                self.assertTrue(journal.is_unissued())
                self.assertEqual(journal.path.read_bytes(), b"")

    def test_recovery_revalidates_shared_index_replacement_during_terminal_ignore(self):
        from task_governance_tool import review_handoff_transport as files

        with self.project() as (repo, binding):
            git(repo, "update-index", "--split-index")
            (repo / ".gitignore").write_bytes(b"*.json\n")
            (repo / "packet.json").write_bytes(b"{}")
            target = adapter.RecoveryTargetObservation(repo, **binding)
            target.prepare()
            shared = target.shared_path
            replacement = shared.with_suffix(".replacement")
            shutil.copyfile(shared, replacement)
            ignore = files._require_recovery_ignored
            checks = []

            def replace_after_ignore(root, paths):
                ignore(root, paths)
                checks.append(paths)
                if len(checks) == 2:
                    os.replace(replacement, shared)

            def observe():
                return files.check_recovery_material(repo, "packet.json", ("review-1.json",), b"{}",
                    target.prepare(), changed_code="handoff_file_changed")

            with patch.object(adapter, "matching_snapshot", wraps=adapter.matching_snapshot) as compare:
                with patch.object(files, "_require_recovery_ignored", side_effect=replace_after_ignore):
                    self.assertFalse(adapter.retry_recovery_observation(observe))
                compare.assert_called_once()
            self.assertEqual(checks, [("packet.json", "review-1.json")] * 4)

    @unittest.skipUnless(os.name == "nt", "NTFS preserves the moved Packet identity")
    def test_recovery_refuses_a_replaced_parent_after_native_ignore_observation(self):
        from task_governance_tool import review_handoff_transport as files

        with self.project() as (repo, binding):
            directory = repo / "recovery-output"
            directory.mkdir()
            (directory / ".gitignore").write_bytes(b"*.json\n")
            packet = directory / "packet.json"
            destination = directory / "review-1.json"
            raw = b"{}"
            packet.write_bytes(raw)
            original = files.file_identity(packet.lstat(), change_time=True)
            observe_paths = files._checked_recovery_paths

            def replace_after_ignore(*args):
                observed = observe_paths(*args)
                moved = directory.with_name("held-fixture-directory")
                directory.rename(moved)
                directory.mkdir()
                (moved / packet.name).rename(packet)
                self.assertEqual(files.file_identity(packet.lstat(), change_time=True), original)
                ignore = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", "--", str(destination)],
                                        capture_output=True, check=False)
                self.assertEqual(ignore.returncode, 1)
                return observed

            target = adapter.RecoveryTargetObservation(repo, **binding)
            with patch.object(files, "_checked_recovery_paths", side_effect=replace_after_ignore):
                with self.assertRaisesRegex(files.HandoffError, "handoff_file_changed"):
                    files.check_recovery_material(repo, packet.relative_to(repo).as_posix(),
                        (destination.relative_to(repo).as_posix(),), raw, target.prepare(),
                        changed_code="review_continuation_basis_changed")

    def test_candidate_content_walk_is_shared_but_manual_and_later_calls_are_fresh(self):
        with self.project() as (repo, binding), patch.object(snapshots, "stream_tree_entries",
                wraps=snapshots.stream_tree_entries) as walks:
            with snapshots.snapshot_commit_validation() as validation:
                candidate = adapter.create_candidate(repo, **binding, task_id="tg_task_0123456789abcdef",
                                                     git_validation=validation)
                self.assertFalse(adapter.published(repo, candidate=candidate, **binding, git_validation=validation))
                adapter.publish_candidate(repo, candidate=candidate, **binding, git_validation=validation)
                self.assertTrue(adapter.published(repo, candidate=candidate, **binding, git_validation=validation))
                self.assertEqual(walks.call_count, 1)
                # Explicit manual work nested inside the scope is independent.
                verify_git_snapshot_commit(repo, candidate, expected_base_revision=binding["base"],
                                           expected_fingerprint=binding["fingerprint"])
                self.assertEqual(walks.call_count, 2)
            adapter.published(repo, candidate=candidate, **binding, git_validation=validation)
            self.assertEqual(walks.call_count, 3)
            with snapshots.snapshot_commit_validation() as restarted:
                adapter.published(repo, candidate=candidate, **binding, git_validation=restarted)
                self.assertEqual(walks.call_count, 4)

    def test_content_reuse_never_skips_mutable_publication_checks(self):
        project = self.project_copies()
        for changed in ("index", "base", "branch", "lock", "gate"):
            with self.subTest(changed=changed), project() as (repo, binding), \
                    snapshots.snapshot_commit_validation() as validation:
                candidate = adapter.create_candidate(repo, **binding, task_id="tg_task_0123456789abcdef",
                                                     git_validation=validation)
                if changed == "index":
                    (repo / "tracked.txt").write_text("later")
                    git(repo, "add", "tracked.txt")
                elif changed == "base":
                    git(repo, "commit", "--quiet", "-m", "other")
                elif changed == "branch":
                    git(repo, "checkout", "-b", "other")
                elif changed == "lock":
                    (repo / ".git/index.lock").write_bytes(b"foreign")
                def revalidate():
                    if changed == "gate":
                        raise adapter.FinalizationGitError("completion_check_stale")
                before = git(repo, "rev-parse", "HEAD").stdout
                with self.assertRaises(adapter.FinalizationGitError) as rejected:
                    adapter.publish_candidate(repo, candidate=candidate, **binding,
                                              git_validation=validation, revalidate=revalidate)
                expected_code = {"lock": "finalization_git_busy", "gate": "completion_check_stale"}.get(
                    changed, "review_target_mismatch")
                self.assertEqual(rejected.exception.code, expected_code)
                self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, before)
                if changed == "lock":
                    self.assertEqual((repo / ".git/index.lock").read_bytes(), b"foreign")

    def test_exact_candidate_source_scope_and_failed_observation_bound_reuse(self):
        with self.project() as (repo, binding):
            candidate = self.candidate(repo, binding)
            other = repo.parent / "copy"
            tree = git(repo, "rev-parse", candidate + "^{tree}").stdout.strip()
            bad_parent = commit_tree(repo, tree, candidate, message="wrong parent")
            wrong_tree = commit_tree(repo, git(repo, "rev-parse", binding["base"] + "^{tree}").stdout.strip(),
                                     binding["base"], message="wrong tree")
            # The replacement must retain the malformed objects being tested.
            shutil.copytree(repo, other)
            options = dict(expected_base_revision=binding["base"], expected_fingerprint=binding["fingerprint"])
            with snapshots.snapshot_commit_validation() as validation, patch.object(snapshots, "stream_tree_entries",
                    wraps=snapshots.stream_tree_entries) as walks:
                def verify(path=repo, revision=candidate, **changes):
                    return verify_git_snapshot_commit(path, revision, **(options | changes), git_validation=validation)
                original = verify()
                self.assertEqual(verify(), original)
                self.assertEqual(walks.call_count, 1)
                self.assertEqual(verify(other), original)
                self.assertEqual(walks.call_count, 2)
                nested = capture_git_snapshot(repo / "nested")
                verify(repo / "nested", expected_fingerprint=nested.fingerprint)
                self.assertEqual(walks.call_count, 3)
                verify()
                before = walks.call_count
                repo.rename(repo.parent / "replaced")
                shutil.copytree(other, repo)
                self.assertEqual(verify(), original)
                self.assertEqual(walks.call_count, before + 1, "replaced physical repository is a new source")
                for revision, changes, expected_code in (
                        (candidate, {"expected_fingerprint": "sha256:" + "0" * 64}, "review_target_mismatch"),
                        (candidate, {"expected_base_revision": candidate}, "review_target_mismatch"),
                        (bad_parent, {}, "review_target_mismatch"),
                        (wrong_tree, {}, "review_target_mismatch"),
                        ("1" * 40, {}, "git_commit_not_found_or_ambiguous")):
                    with self.subTest(revision=revision, changes=changes):
                        verify()
                        with self.assertRaises(GitSnapshotError) as rejected:
                            verify(revision=revision, **changes)
                        self.assertEqual(rejected.exception.code, expected_code)
                        before = walks.call_count
                        self.assertEqual(verify(), original)
                        self.assertEqual(walks.call_count, before + 1)

    def test_missing_cached_tree_preserves_completion_error_and_invalidates_reuse(self):
        with self.project() as (repo, binding), snapshots.snapshot_commit_validation() as validation:
            candidate = self.candidate(repo, binding)
            tree = git(repo, "rev-parse", candidate + "^{tree}").stdout.strip()
            loose_tree = repo / ".git" / "objects" / tree[:2] / tree[2:]
            original_tree = loose_tree.read_bytes()
            original_mode = stat.S_IMODE(loose_tree.stat().st_mode)
            options = dict(expected_base_revision=binding["base"], expected_fingerprint=binding["fingerprint"])
            with patch.object(snapshots, "stream_tree_entries", wraps=snapshots.stream_tree_entries) as walks:
                expected = verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                loose_tree.chmod(original_mode | stat.S_IWRITE)
                loose_tree.unlink()
                try:
                    errors = []
                    for scope in (validation, None):
                        with self.assertRaises(GitSnapshotError) as rejected:
                            verify_git_snapshot_commit(repo, candidate, **options, git_validation=scope)
                        errors.append((rejected.exception.code, rejected.exception.field))
                    self.assertEqual(errors, [("review_target_mismatch", "completion_revision")] * 2)
                finally:
                    loose_tree.write_bytes(original_tree)
                    loose_tree.chmod(original_mode)
                before = walks.call_count
                self.assertEqual(verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation), expected)
                self.assertEqual(walks.call_count, before + 1)

    def test_source_observation_failures_use_completion_errors_and_invalidate_reuse(self):
        project = self.project_copies()
        for failed_arguments in (["rev-parse", "--path-format=absolute", "--git-dir"],
                                 ["rev-parse", "--path-format=absolute", "--git-common-dir"],
                                 ["rev-parse", "--show-prefix"]):
            with self.subTest(arguments=failed_arguments), project() as (repo, binding), \
                    snapshots.snapshot_commit_validation() as validation:
                candidate = self.candidate(repo, binding)
                options = dict(expected_base_revision=binding["base"], expected_fingerprint=binding["fingerprint"])
                read = snapshots.run_git_bytes
                def unavailable_source(project, arguments, **kwargs):
                    if arguments == failed_arguments:
                        arguments = ["rev-parse", "--verify", "refs/heads/missing-source-observation"]
                    return read(project, arguments, **kwargs)
                with patch.object(snapshots, "stream_tree_entries", wraps=snapshots.stream_tree_entries) as walks:
                    expected = verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                    with patch.object(snapshots, "run_git_bytes", side_effect=unavailable_source):
                        with self.assertRaises(GitSnapshotError) as rejected:
                            verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                    self.assertEqual((rejected.exception.code, rejected.exception.field),
                                     ("review_target_mismatch", "completion_revision"))
                    self.assertEqual(verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation), expected)
                    self.assertEqual(walks.call_count, 2)

    def test_missing_repository_preserves_fresh_error_precedence_and_invalidates_reuse(self):
        with self.project() as (repo, binding), snapshots.snapshot_commit_validation() as validation:
            candidate = self.candidate(repo, binding)
            options = dict(expected_base_revision=binding["base"], expected_fingerprint=binding["fingerprint"])
            moved = repo.parent / "moved"
            with patch.object(snapshots, "stream_tree_entries", wraps=snapshots.stream_tree_entries) as walks:
                expected = verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                for changes, code, field in (({}, "git_commit_not_found_or_ambiguous", "completion_revision"),
                        ({"expected_base_revision": "invalid"}, "review_target_mismatch", "review_target_value"),
                        ({"expected_fingerprint": "invalid"}, "review_target_mismatch", "review_target_value")):
                    with self.subTest(changes=changes):
                        verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                        repo.rename(moved)
                        try:
                            errors = []
                            for scope in (validation, None):
                                with self.assertRaises(GitSnapshotError) as rejected:
                                    verify_git_snapshot_commit(repo, candidate, **(options | changes),
                                                               git_validation=scope)
                                errors.append((rejected.exception.code, rejected.exception.field))
                            self.assertEqual(errors, [(code, field)] * 2)
                        finally:
                            moved.rename(repo)
                        before = walks.call_count
                        self.assertEqual(verify_git_snapshot_commit(repo, candidate, **options,
                                                                   git_validation=validation), expected)
                        self.assertEqual(walks.call_count, before + 1)

    def test_source_filesystem_and_encoding_failures_are_bounded_on_both_observations(self):
        project = self.project_copies()
        for failure in ("root_resolve", "git_resolve", "root_stat", "git_stat", "encoding", "nul_path"):
            for observation in (1, 2):
                with self.subTest(failure=failure, observation=observation), project() as (repo, binding), \
                        snapshots.snapshot_commit_validation() as validation:
                    candidate = self.candidate(repo, binding)
                    options = dict(expected_base_revision=binding["base"], expected_fingerprint=binding["fingerprint"])
                    expected = verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                    resolve, read_stat, read_git = Path.resolve, Path.stat, snapshots.run_git_bytes
                    identity = snapshots._read_snapshot_source_identity
                    # Git and pathlib can spell a Windows temp path differently
                    # (short names, resolved junctions, slash/case normalization).
                    # Inject faults into the actual observed physical paths.
                    root_path = repo.resolve(strict=True)
                    git_path = Path(os.fsdecode(read_git(root_path,
                        ["rev-parse", "--path-format=absolute", "--git-dir"])[:-1]))
                    resolved_git_path = git_path.resolve(strict=True)
                    seen = 0
                    def resolving(path, *args, **kwargs):
                        if kwargs.get("strict") and ((failure == "root_resolve" and path == repo)
                                or (failure == "git_resolve" and path == git_path)):
                            raise FileNotFoundError("isolated source unavailable")
                        return resolve(path, *args, **kwargs)
                    def stating(path, *args, **kwargs):
                        if ((failure == "root_stat" and path == root_path)
                                or (failure == "git_stat" and path == resolved_git_path)):
                            raise PermissionError("isolated source unavailable")
                        return read_stat(path, *args, **kwargs)
                    def reading(project, arguments, **kwargs):
                        if arguments == ["rev-parse", "--path-format=absolute", "--git-dir"]:
                            if failure == "encoding":
                                return b"\xff\n"
                            if failure == "nul_path":
                                return b"bad\x00path\n"
                        return read_git(project, arguments, **kwargs)
                    def observe(project):
                        nonlocal seen
                        seen += 1
                        if seen != observation:
                            return identity(project)
                        with patch.object(Path, "resolve", resolving), patch.object(Path, "stat", stating), \
                                patch.object(snapshots, "run_git_bytes", side_effect=reading):
                            return identity(project)
                    with patch.object(snapshots, "_read_snapshot_source_identity", side_effect=observe):
                        with self.assertRaises(GitSnapshotError) as rejected:
                            verify_git_snapshot_commit(repo, candidate, **options, git_validation=validation)
                    self.assertEqual((rejected.exception.code, rejected.exception.field),
                                     ("review_target_mismatch", "completion_revision"))
                    self.assertIsNone(validation.key)
                    self.assertIsNone(validation.snapshot)
                    with patch.object(snapshots, "stream_tree_entries", wraps=snapshots.stream_tree_entries) as walks:
                        self.assertEqual(verify_git_snapshot_commit(repo, candidate, **options,
                                                                   git_validation=validation), expected)
                        self.assertEqual(walks.call_count, 1)

    def test_source_paths_preserve_unicode_separators_and_filesystem_bytes(self):
        project = self.project_copies()
        names = ["repo-" + value + "-path" for value in ("\u0085", "\u2028", "\u2029")]
        if os.name != "nt":
            names += ["repo-with\nembedded-and-final\n", os.fsdecode(b"repo-\xff-path")]
        for name in names:
            with self.subTest(name=name), project(name=name) as (repo, binding), \
                    snapshots.snapshot_commit_validation() as validation:
                candidate = self.candidate(repo, binding)
                options = dict(expected_base_revision=binding["base"], expected_fingerprint=binding["fingerprint"])
                expected = verify_git_snapshot_commit(repo, candidate, **options)
                with patch.object(snapshots, "stream_tree_entries", wraps=snapshots.stream_tree_entries) as walks:
                    self.assertEqual(verify_git_snapshot_commit(repo, candidate, **options,
                                                               git_validation=validation), expected)
                    self.assertEqual(verify_git_snapshot_commit(repo, candidate, **options,
                                                               git_validation=validation), expected)
                    self.assertEqual(walks.call_count, 1)

    def test_sha256_candidate_preserves_full_fingerprint_and_index(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "project"
            repo.mkdir()
            git(repo, "init", "--quiet", "--object-format=sha256")
            git(repo, "config", "user.name", "TaskGov Test")
            git(repo, "config", "user.email", "taskgov@example.invalid")
            (repo / "tracked.txt").write_text("baseline\n")
            git(repo, "add", "tracked.txt")
            git(repo, "commit", "--quiet", "-m", "baseline")
            (repo / "tracked.txt").write_text("reviewed\n")
            git(repo, "add", "tracked.txt")
            snapshot = capture_git_snapshot(repo)
            self.assertEqual(len(snapshot.base_revision), 64)
            binding = dict(base=snapshot.base_revision, fingerprint=snapshot.fingerprint,
                           expected_branch=adapter.branch(repo))
            index = (repo / ".git/index").read_bytes()
            candidate = self.candidate(repo, binding)
            self.assertEqual(len(candidate), 64)
            self.assertEqual(verify_git_snapshot_commit(repo, candidate, expected_base_revision=binding["base"],
                                                       expected_fingerprint=binding["fingerprint"]), snapshot)
            adapter.publish_candidate(repo, candidate=candidate, **binding)
            self.assertEqual((repo / ".git/index").read_bytes(), index)
            self.assertTrue(adapter.published(repo, candidate=candidate, **binding))

    def test_listing_above_byte_capture_limit_keeps_full_snapshot_and_candidate_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "project"
            initial = init_git_repo(repo)
            git(repo, "config", "user.name", "TaskGov Test")
            git(repo, "config", "user.email", "taskgov@example.invalid")
            blob = git(repo, "rev-parse", "HEAD:tracked.txt").stdout.strip()
            paths = [f"{number:06d}-" + "x" * 233 for number in range(60_000)]
            self.assertTrue(all(len(path.encode()) == 240 for path in paths))
            raw = "".join(f"100644 blob {blob}\t{path}\0" for path in paths + ["tracked.txt"])
            tree = git(repo, "mktree", "-z", input_text=raw).stdout.strip()
            base = commit_tree(repo, tree, initial, message="Large unchanged tree")
            git(repo, "update-ref", "HEAD", base, initial)
            git(repo, "read-tree", base)
            (repo / "tracked.txt").write_text("one reviewed change\n", encoding="utf-8")
            git(repo, "add", "tracked.txt")
            snapshot = capture_git_snapshot(repo)
            self.assertEqual(snapshot.changed_paths, (b"tracked.txt",))
            self.assertEqual(snapshot.entry_count, 60_001)
            self.assertGreater(stream_index_fingerprint(repo, base).identity.byte_count, GIT_CAPTURE_BYTE_LIMIT)
            self.assertGreater(stream_tree_entries(repo, tree, object_id_length=40).identity.byte_count,
                               GIT_CAPTURE_BYTE_LIMIT)
            manifest = observe_staged_git_manifest(repo)
            self.assertEqual(manifest.target_value, snapshot.fingerprint)
            self.assertEqual(manifest.target_base_revision, base)
            self.assertEqual(len(build_artifact_entries(manifest.before_leaves, manifest.after_leaves)), 1)
            index, worktree = (repo / ".git/index").read_bytes(), (repo / "tracked.txt").read_bytes()
            binding = dict(base=base, fingerprint=snapshot.fingerprint, expected_branch=adapter.branch(repo))
            candidate = self.candidate(repo, binding)
            with snapshots.snapshot_commit_validation() as validation, patch.object(snapshots, "stream_tree_entries",
                    wraps=snapshots.stream_tree_entries) as walks:
                verified = verify_git_snapshot_commit(repo, candidate, expected_base_revision=base,
                    expected_fingerprint=snapshot.fingerprint, git_validation=validation)
                repeated = verify_git_snapshot_commit(repo, candidate, expected_base_revision=base,
                    expected_fingerprint=snapshot.fingerprint, git_validation=validation)
                self.assertEqual(repeated, verified)
                self.assertEqual(walks.call_count, 1)
            self.assertEqual(verified.fingerprint, snapshot.fingerprint)
            self.assertEqual(verified.entry_count, 60_001)
            self.assertEqual((repo / ".git/index").read_bytes(), index)
            self.assertEqual((repo / "tracked.txt").read_bytes(), worktree)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), base)
            # An unreviewed baseline leaf also participates in the full hash.
            replacement = git(repo, "rev-parse", ":tracked.txt").stdout.strip()
            git(repo, "update-index", "--cacheinfo", f"100644,{replacement},{paths[0]}")
            wrong = commit_tree(repo, git(repo, "write-tree").stdout.strip(), base, message="Wrong unchanged leaf")
            with self.assertRaises(GitSnapshotError) as rejected:
                verify_git_snapshot_commit(repo, wrong, expected_base_revision=base,
                                           expected_fingerprint=snapshot.fingerprint)
            self.assertEqual(rejected.exception.code, "review_target_mismatch")
            with self.assertRaises(adapter.FinalizationGitError):
                self.candidate(repo, binding)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), base)

    @contextmanager
    def project(self, *, name="project"):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / name
            init_git_repo(repo)
            git(repo, "config", "user.name", "TaskGov Test")
            git(repo, "config", "user.email", "taskgov@example.invalid")
            (repo / "nested").mkdir()
            (repo / "nested" / "reviewed.txt").write_text("reviewed\n", encoding="utf-8")
            git(repo, "add", "nested/reviewed.txt")
            snapshot = capture_git_snapshot(repo)
            binding = dict(base=snapshot.base_revision, fingerprint=snapshot.fingerprint,
                           expected_branch=adapter.branch(repo))
            yield repo, binding

    def candidate(self, repo, binding):
        return adapter.create_candidate(repo, **binding, task_id="tg_task_0123456789abcdef")

    def project_copies(self):
        # Capture only the initial repository. Candidate objects and validation
        # contexts are still created separately inside every consuming case.
        with self.project() as (repo, binding):
            image = GitProjectImage.capture(repo)
            binding_items = tuple(binding.items())

        @contextmanager
        def project(*, name="project"):
            with tempfile.TemporaryDirectory() as temporary:
                repo = Path(temporary) / name
                image.materialize(repo)
                yield repo, dict(binding_items)
        return project

    def test_project_copies_isolate_source_index_refs_locks_and_validation(self):
        project = self.project_copies()
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order), project() as left, project() as right:
                pairs = (left, right)
                (changed, binding), (untouched, other_binding) = (pairs[i] for i in order)
                self.assertIsNot(binding, other_binding)
                self.assertEqual(binding, other_binding)
                self.assertEqual(repository_file_state(changed), repository_file_state(untouched))
                for path in changed.rglob("*"):
                    self.assertFalse(path.is_symlink() or path.is_junction())
                    if path.is_file():
                        self.assertFalse(path.samefile(untouched / path.relative_to(changed)))
                before = repository_file_state(untouched)
                (changed / "tracked.txt").write_text("isolated change\n", encoding="utf-8")
                git(changed, "add", "tracked.txt")
                git(changed, "commit", "--quiet", "-m", "isolated change")
                (changed / ".git/index.lock").write_bytes(b"isolated lock")
                self.assertNotEqual(git(changed, "rev-parse", "HEAD").stdout.strip(), binding["base"])
                self.assertEqual(repository_file_state(untouched), before)
                self.assertFalse((untouched / ".git/index.lock").exists())
                self.assertFalse((untouched / ".git/objects/info/alternates").exists())
                with snapshots.snapshot_commit_validation() as first, \
                        snapshots.snapshot_commit_validation() as second:
                    self.assertIsNot(first, second)
                    candidate = adapter.create_candidate(untouched, **other_binding,
                        task_id="tg_task_0123456789abcdef", git_validation=first)
                    self.assertIsNotNone(first.snapshot)
                    self.assertIsNone(second.snapshot)
                    with patch.object(snapshots, "stream_tree_entries", wraps=snapshots.stream_tree_entries) as walks:
                        verify_git_snapshot_commit(untouched, candidate,
                            expected_base_revision=other_binding["base"],
                            expected_fingerprint=other_binding["fingerprint"], git_validation=second)
                        self.assertEqual(walks.call_count, 1)
                self.assertIsNone(first.key)
                self.assertIsNone(second.snapshot)
            self.assertFalse(changed.exists())
            self.assertFalse(untouched.exists())

    def test_fixed_tree_commit_preserves_index_and_unrelated_work(self):
        with self.project() as (repo, binding):
            (repo / "tracked.txt").write_text("unstaged\n")
            (repo / "untracked.txt").write_text("reference only\n")
            before = (repo / ".git/index").read_bytes()
            candidate = self.candidate(repo, binding)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), binding["base"])
            adapter.publish_candidate(repo, candidate=candidate, **binding)
            self.assertTrue(adapter.published(repo, candidate=candidate, **binding))
            self.assertEqual((repo / ".git/index").read_bytes(), before)
            self.assertEqual(git(repo, "show", "HEAD:tracked.txt").stdout, "baseline\n")
            self.assertEqual((repo / "tracked.txt").read_text(), "unstaged\n")
            self.assertEqual((repo / "untracked.txt").read_text(), "reference only\n")
            self.assertEqual(git(repo, "rev-list", "--count", "HEAD").stdout.strip(), "2")

    def test_changed_index_or_base_never_publishes_candidate(self):
        project = self.project_copies()
        for changed in ("index", "base", "branch"):
            with self.subTest(changed=changed), project() as (repo, binding):
                candidate = self.candidate(repo, binding)
                if changed == "index":
                    (repo / "tracked.txt").write_text("later")
                    git(repo, "add", "tracked.txt")
                elif changed == "base":
                    git(repo, "commit", "--quiet", "-m", "other")
                else:
                    git(repo, "checkout", "-b", "other")
                before = git(repo, "rev-parse", "HEAD").stdout.strip()
                with self.assertRaises(adapter.FinalizationGitError):
                    adapter.publish_candidate(repo, candidate=candidate, **binding)
                self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), before)

    def test_pending_merge_with_reviewed_index_cannot_publish_single_parent(self):
        with self.project() as (repo, binding):
            candidate = self.candidate(repo, binding)
            git(repo, "switch", "-c", "incoming")
            git(repo, "commit", "--quiet", "-m", "incoming change")
            incoming = git(repo, "rev-parse", "HEAD").stdout.strip()
            git(repo, "switch", "-")
            git(repo, "merge", "--no-ff", "--no-commit", "incoming")
            self.assertEqual(capture_git_snapshot(repo).fingerprint, binding["fingerprint"])
            with self.assertRaises(adapter.FinalizationGitError) as create:
                self.candidate(repo, binding)
            with self.assertRaises(adapter.FinalizationGitError) as publish:
                adapter.publish_candidate(repo, candidate=candidate, **binding)
            self.assertEqual(create.exception.code, "finalization_git_unsupported")
            self.assertEqual(publish.exception.code, "finalization_git_unsupported")
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), binding["base"])
            self.assertEqual(git(repo, "rev-parse", "MERGE_HEAD").stdout.strip(), incoming)
            self.assertEqual(capture_git_snapshot(repo).fingerprint, binding["fingerprint"])

    def test_merge_marker_appearing_at_final_gate_aborts_prepared_update(self):
        with self.project() as (repo, binding):
            candidate = self.candidate(repo, binding)
            marker = repo / ".git" / "MERGE_HEAD"
            def revalidate():
                if (marker.parent / "HEAD.lock").exists():
                    marker.write_text(binding["base"] + "\n", encoding="ascii")
            with self.assertRaises(adapter.FinalizationGitError) as error:
                adapter.publish_candidate(repo, candidate=candidate, revalidate=revalidate, **binding)
            self.assertEqual(error.exception.code, "finalization_git_unsupported")
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), binding["base"])
            self.assertTrue(marker.is_file())

    def test_merge_marker_belongs_to_the_selected_worktree(self):
        with self.project() as (repo, binding):
            linked = repo.parent / "linked"
            git(repo, "worktree", "add", "-b", "linked", str(linked), binding["base"])
            marker = Path(git(linked, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD").stdout.strip())
            marker.write_text(binding["base"] + "\n", encoding="ascii")
            adapter.require_no_pending_merge(repo)
            with self.assertRaises(adapter.FinalizationGitError) as error:
                adapter.require_no_pending_merge(linked)
            self.assertEqual(error.exception.code, "finalization_git_unsupported")

    def test_foreign_lock_is_preserved_and_no_ref_moves(self):
        with self.project() as (repo, binding):
            candidate = self.candidate(repo, binding)
            lock = repo / ".git/HEAD.lock"
            lock.write_bytes(b"foreign")
            with self.assertRaises(adapter.FinalizationGitError) as raised:
                adapter.publish_candidate(repo, candidate=candidate, **binding)
            self.assertEqual(raised.exception.code, "finalization_git_busy")
            self.assertEqual(lock.read_bytes(), b"foreign")
            self.assertFalse((repo / ".git/index.lock").exists())
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), binding["base"])

    def test_gate_rejection_inside_locks_leaves_branch_unchanged(self):
        with self.project() as (repo, binding):
            candidate = self.candidate(repo, binding)
            def reject():
                raise adapter.FinalizationGitError("completion_check_stale")
            with self.assertRaises(adapter.FinalizationGitError):
                adapter.publish_candidate(repo, candidate=candidate, **binding, revalidate=reject)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), binding["base"])

    def test_lost_publish_response_is_observable_without_second_commit(self):
        with self.project() as (repo, binding):
            candidate = self.candidate(repo, binding)
            original = adapter._publish_transaction
            def lost(*args, **kwargs):
                result = original(*args, **kwargs)
                raise adapter.FinalizationGitError("finalization_git_outcome_unknown")
            with patch.object(adapter, "_publish_transaction", side_effect=lost):
                with self.assertRaises(adapter.FinalizationGitError):
                    adapter.publish_candidate(repo, candidate=candidate, **binding)
            self.assertTrue(adapter.published(repo, candidate=candidate, **binding))
            self.assertEqual(git(repo, "rev-list", "--count", "HEAD").stdout.strip(), "2")

    def test_nested_project_is_explicitly_unsupported(self):
        with self.project() as (repo, binding):
            with self.assertRaises(adapter.FinalizationGitError) as raised:
                self.candidate(repo / "nested", binding)
            self.assertEqual(raised.exception.code, "finalization_git_unsupported")


if __name__ == "__main__":
    unittest.main()
