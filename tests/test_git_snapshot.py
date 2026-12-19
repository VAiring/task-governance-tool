import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from tests.git_project_fixture_support import GitProjectImage


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "task-governance-tool"
SCRIPTS_ROOT = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_ROOT))
try:
    from task_governance_tool.git_snapshot import (
        GitSnapshotEntry,
        GitSnapshotError,
        capture_git_snapshot,
        manifest_fingerprint,
        parse_index_entries,
        parse_raw_diff_paths,
        verify_git_snapshot_commit,
    )
finally:
    sys.path.pop(0)


def git(repo: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )


def init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    (repo / "tracked.txt").write_text("baseline\n", encoding="utf-8")
    git(repo, "add", "tracked.txt")
    git(
        repo,
        "-c",
        "user.name=TaskGov Test",
        "-c",
        "user.email=taskgov@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "baseline",
    )
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def commit_tree(repo: Path, tree: str, *parents: str, message: str) -> str:
    parent_args = [argument for parent in parents for argument in ("-p", parent)]
    return git(
        repo,
        "-c",
        "user.name=TaskGov Test",
        "-c",
        "user.email=taskgov@example.invalid",
        "commit-tree",
        tree,
        *parent_args,
        input_text=message + "\n",
    ).stdout.strip()


def repository_file_state(repo: Path) -> dict[str, bytes]:
    return {
        path.relative_to(repo).as_posix(): path.read_bytes()
        for path in sorted(repo.rglob("*"))
        if path.is_file()
    }


def stage_tree_change(repo: Path, change: str) -> None:
    if change == "added":
        (repo / "after-review.txt").write_text("added\n", encoding="utf-8")
        git(repo, "add", "after-review.txt")
    elif change == "removed":
        git(repo, "rm", "--cached", "reviewed.txt")
    elif change == "changed":
        (repo / "reviewed.txt").write_text("changed\n", encoding="utf-8")
        git(repo, "add", "reviewed.txt")
    elif change == "renamed":
        (repo / "reviewed.txt").rename(repo / "renamed.txt")
        git(repo, "add", "--all")
    elif change == "mode-changed":
        git(repo, "update-index", "--chmod=+x", "reviewed.txt")
    else:
        raise AssertionError(f"unsupported test change: {change}")


class GitSnapshotTests(unittest.TestCase):
    def test_material_comparison_keeps_stage_identity_across_head_changes(self):
        from task_governance_tool import git_snapshot as source
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            base = init_git_repo(repo)
            (repo / "tracked.txt").write_text("reviewed\n", encoding="utf-8")
            git(repo, "add", "tracked.txt")
            old = capture_git_snapshot(repo)
            commit = commit_tree(repo, git(repo, "write-tree").stdout.strip(), base, message="Publish old material")
            git(repo, "update-ref", "HEAD", commit)
            current = capture_git_snapshot(repo)
            targets = [(base, old.fingerprint), (commit, current.fingerprint)]
            with patch.object(source, "stream_index_fingerprint", wraps=source.stream_index_fingerprint) as stream:
                self.assertTrue(source.staged_material_matches_earlier(repo, base_revision=commit,
                    fingerprint=current.fingerprint, earlier=targets))
                stream.assert_called_once()
            git(repo, "update-index", "--chmod=+x", "tracked.txt")
            changed = capture_git_snapshot(repo)
            self.assertFalse(source.staged_material_matches_earlier(repo, base_revision=commit,
                fingerprint=changed.fingerprint, earlier=targets))
            with self.assertRaises(GitSnapshotError):
                source.staged_material_matches_earlier(repo, base_revision=commit,
                    fingerprint=current.fingerprint, earlier=targets)

    def test_completion_stream_rejects_malformed_partial_conflicting_and_overlong_records(self):
        from task_governance_tool import git_snapshot as source
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            base = init_git_repo(repo)
            snapshot = capture_git_snapshot(repo)
            candidate = commit_tree(repo, git(repo, "write-tree").stdout.strip(), base, message="fixture")
            oid = git(repo, "rev-parse", "HEAD:tracked.txt").stdout.strip().encode()
            prefix = b"100644 blob " + oid + b"\t"
            valid = prefix + b"tracked.txt\0"
            original = source.run_git_stream
            for raw in (valid[:-1], b"not-a-tree-record\0", valid + valid,
                        prefix + b"z\0" + prefix + b"a\0",
                        b"100644 blob " + b"a" * 64 + b"\ttracked.txt\0",
                        b"040000 tree " + oid + b"\tdirectory\0",
                        prefix + b"x" * (source.GIT_RECORD_BYTE_LIMIT + 1) + b"\0"):
                with self.subTest(size=len(raw)):
                    def streamed(root, arguments, consume, **kwargs):
                        if "ls-tree" not in arguments:
                            return original(root, arguments, consume, **kwargs)
                        chunk_size = 3 if len(raw) < 1000 else source.GIT_STREAM_CHUNK_SIZE
                        for offset in range(0, len(raw), chunk_size):
                            consume(raw[offset:offset + chunk_size])
                        return source.GitStreamIdentity(len(raw), "sha256:" + "a" * 64)
                    with patch.object(source, "run_git_stream", side_effect=streamed), \
                            self.assertRaises(GitSnapshotError) as rejected:
                        verify_git_snapshot_commit(repo, candidate, expected_base_revision=base,
                                                   expected_fingerprint=snapshot.fingerprint)
                    self.assertEqual(rejected.exception.code, "review_target_mismatch")
                    self.assertEqual(rejected.exception.field, "completion_revision")

    def test_nested_snapshot_and_completion_share_project_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            base = init_git_repo(root)
            project = root / "nested"
            project.mkdir()
            (project / "reviewed.txt").write_text("reviewed\n", encoding="utf-8")
            (root / "outside.txt").write_text("outside before review\n", encoding="utf-8")
            git(root, "add", "--all")
            snapshot = capture_git_snapshot(project)
            root_snapshot = capture_git_snapshot(root)
            self.assertEqual(snapshot.entry_count, 1)
            self.assertEqual(snapshot.changed_paths, (b"reviewed.txt",))
            self.assertNotEqual(snapshot.fingerprint, root_snapshot.fingerprint)

            # Outside changes are not part of a nested project's reviewed tree.
            (root / "outside.txt").write_text("outside after review\n", encoding="utf-8")
            git(root, "add", "outside.txt")
            self.assertEqual(capture_git_snapshot(project), snapshot)
            tree = git(root, "write-tree").stdout.strip()
            candidate = commit_tree(root, tree, base, message="nested completion")
            before = repository_file_state(root)
            verified = verify_git_snapshot_commit(
                project, candidate, expected_base_revision=base,
                expected_fingerprint=snapshot.fingerprint)
            self.assertEqual(verified.fingerprint, snapshot.fingerprint)
            self.assertEqual(repository_file_state(root), before)
            with self.assertRaises(GitSnapshotError):
                verify_git_snapshot_commit(root, candidate, expected_base_revision=base,
                                           expected_fingerprint=root_snapshot.fingerprint)
            wrong_parent = commit_tree(root, tree, candidate, message="wrong parent")
            with self.assertRaises(GitSnapshotError):
                verify_git_snapshot_commit(project, wrong_parent, expected_base_revision=base,
                                           expected_fingerprint=snapshot.fingerprint)
            (project / "reviewed.txt").write_text("changed after review\n", encoding="utf-8")
            git(root, "add", "nested/reviewed.txt")
            changed = commit_tree(root, git(root, "write-tree").stdout.strip(), base,
                                  message="changed nested content")
            with self.assertRaises(GitSnapshotError):
                verify_git_snapshot_commit(project, changed, expected_base_revision=base,
                                           expected_fingerprint=snapshot.fingerprint)

    def test_manifest_v1_is_fixed_and_sorts_raw_path_bytes(self):
        base = "1" * 40
        entries = [
            GitSnapshotEntry(b"100644", b"a" * 40, b"\xffraw"),
            GitSnapshotEntry(b"120000", b"c" * 40, b"z\nname"),
            GitSnapshotEntry(b"100755", b"b" * 40, b"a\tname"),
        ]
        expected = (
            "sha256:"
            "32ba28cad9be8b8579b3467cbd4c98682a876d2a57e6b57590fda7c90a5a6bfe"
        )

        self.assertEqual(manifest_fingerprint(base, entries), expected)
        self.assertEqual(manifest_fingerprint(base, list(reversed(entries))), expected)

        payload = b"".join(
            entry.mode
            + b" "
            + entry.object_id
            + b" 0\t"
            + entry.path
            + b"\0"
            for entry in entries
        )
        parsed = parse_index_entries(payload)
        self.assertEqual([entry.path for entry in parsed], [b"a\tname", b"z\nname", b"\xffraw"])
        self.assertEqual(manifest_fingerprint(base, parsed), expected)

    def test_index_parser_rejects_noncanonical_or_unsafe_records(self):
        valid_prefix = b"100644 " + b"a" * 40
        cases = {
            "missing_nul_terminator": valid_prefix + b" 0\tpath",
            "malformed": b"not-an-index-record\0",
            "nonzero_stage": valid_prefix + b" 2\tpath\0",
            "sparse_directory": b"040000 " + b"a" * 40 + b" 0\tdirectory/\0",
            "zero_object": b"100644 " + b"0" * 40 + b" 0\tintent\0",
        }

        for name, payload in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(GitSnapshotError) as raised:
                    parse_index_entries(payload)
                self.assertEqual(raised.exception.code, "invalid_review_evidence")

    def test_raw_diff_paths_require_canonical_metadata_path_pairs(self):
        object_id = b"a" * 40
        payload = (
            b":100644 100644 "
            + object_id
            + b" "
            + object_id
            + b" M\0z.txt\0"
            + b":000000 100644 "
            + b"0" * 40
            + b" "
            + object_id
            + b" A\0a.txt\0"
        )
        self.assertEqual(
            parse_raw_diff_paths(payload),
            (b"z.txt", b"a.txt"),
        )
        for malformed in (
            payload[:-1],
            b"not-metadata\0path\0",
            payload + b"orphan\0",
            b":100644 100644 " + object_id + b" " + object_id + b" M\0\0",
        ):
            with self.subTest(payload=malformed):
                with self.assertRaises(GitSnapshotError) as raised:
                    parse_raw_diff_paths(malformed)
                self.assertEqual(
                    raised.exception.code,
                    "invalid_review_evidence",
                )

    def test_capture_rejects_real_intent_to_add_without_changing_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            init_git_repo(repo)
            (repo / "intent.txt").write_text("not staged yet\n", encoding="utf-8")
            git(repo, "add", "--intent-to-add", "intent.txt")
            before = repository_file_state(repo)

            with self.assertRaises(GitSnapshotError) as raised:
                capture_git_snapshot(repo)

            self.assertEqual(raised.exception.code, "invalid_review_evidence")
            self.assertIn("intent-to-add", raised.exception.message)
            self.assertEqual(repository_file_state(repo), before)

    def test_capture_matches_single_parent_commit_and_ignores_unstaged_untracked(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = init_git_repo(repo)
            (repo / "staged.txt").write_text("reviewed\n", encoding="utf-8")
            git(repo, "add", "staged.txt")
            (repo / "tracked.txt").write_text("unstaged change\n", encoding="utf-8")
            (repo / "untracked.txt").write_text("outside snapshot\n", encoding="utf-8")

            before_capture = repository_file_state(repo)
            snapshot = capture_git_snapshot(repo)
            self.assertEqual(repository_file_state(repo), before_capture)
            self.assertEqual(snapshot.base_revision, base)
            self.assertEqual(snapshot.entry_count, 2)
            self.assertEqual(snapshot.changed_paths, (b"staged.txt",))

            tree = git(repo, "write-tree").stdout.strip()
            candidate = commit_tree(repo, tree, base, message="completion")
            before_verify = repository_file_state(repo)
            verified = verify_git_snapshot_commit(
                repo,
                candidate,
                expected_base_revision=snapshot.base_revision,
                expected_fingerprint=snapshot.fingerprint,
            )

            self.assertEqual(repository_file_state(repo), before_verify)
            self.assertEqual(verified, snapshot)

    def test_completion_comparison_rejects_root_merge_wrong_base_and_tree_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = init_git_repo(repo)
            (repo / "reviewed.txt").write_text("reviewed\n", encoding="utf-8")
            git(repo, "add", "reviewed.txt")
            snapshot = capture_git_snapshot(repo)
            reviewed_tree = git(repo, "write-tree").stdout.strip()

            root = commit_tree(repo, reviewed_tree, message="root")
            wrong_base = commit_tree(repo, reviewed_tree, root, message="wrong base")
            merge = commit_tree(repo, reviewed_tree, base, root, message="merge")
            (repo / "after-review.txt").write_text("not reviewed\n", encoding="utf-8")
            git(repo, "add", "after-review.txt")
            changed_tree = git(repo, "write-tree").stdout.strip()
            tree_mismatch = commit_tree(repo, changed_tree, base, message="tree mismatch")

            before = repository_file_state(repo)
            for name, candidate in {
                "root": root,
                "wrong_base": wrong_base,
                "merge": merge,
                "tree_mismatch": tree_mismatch,
            }.items():
                with self.subTest(name=name):
                    with self.assertRaises(GitSnapshotError) as raised:
                        verify_git_snapshot_commit(
                            repo,
                            candidate,
                            expected_base_revision=snapshot.base_revision,
                            expected_fingerprint=snapshot.fingerprint,
                        )
                    self.assertEqual(raised.exception.code, "review_target_mismatch")
                    self.assertEqual(repository_file_state(repo), before)

    def test_completion_comparison_rejects_each_reviewed_tree_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "repo"
            base = init_git_repo(source)
            (source / "reviewed.txt").write_text("reviewed\n", encoding="utf-8")
            git(source, "add", "reviewed.txt")
            image = GitProjectImage.capture(source)
        for change in ("added", "removed", "changed", "renamed", "mode-changed"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                image.materialize(repo)
                snapshot = capture_git_snapshot(repo)

                stage_tree_change(repo, change)
                changed_tree = git(repo, "write-tree").stdout.strip()
                candidate = commit_tree(repo, changed_tree, base, message=change)
                before = repository_file_state(repo)

                with self.assertRaises(GitSnapshotError) as raised:
                    verify_git_snapshot_commit(
                        repo,
                        candidate,
                        expected_base_revision=snapshot.base_revision,
                        expected_fingerprint=snapshot.fingerprint,
                    )

                self.assertEqual(raised.exception.code, "review_target_mismatch")
                self.assertEqual(repository_file_state(repo), before)

    def test_completion_comparison_rejects_hook_altered_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = init_git_repo(repo)
            (repo / "reviewed.txt").write_text("reviewed\n", encoding="utf-8")
            git(repo, "add", "reviewed.txt")
            snapshot = capture_git_snapshot(repo)
            hook = repo / ".git" / "hooks" / "pre-commit"
            hook.write_text(
                "#!/bin/sh\n"
                "printf 'hook altered\\n' > hook-altered.txt\n"
                "git add hook-altered.txt\n",
                encoding="utf-8",
                newline="\n",
            )
            hook.chmod(0o755)
            git(
                repo,
                "-c",
                "user.name=TaskGov Test",
                "-c",
                "user.email=taskgov@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "hook-altered completion",
            )
            candidate = git(repo, "rev-parse", "HEAD").stdout.strip()
            self.assertNotEqual(candidate, base)
            before = repository_file_state(repo)

            with self.assertRaises(GitSnapshotError) as raised:
                verify_git_snapshot_commit(
                    repo,
                    candidate,
                    expected_base_revision=snapshot.base_revision,
                    expected_fingerprint=snapshot.fingerprint,
                )

            self.assertEqual(raised.exception.code, "review_target_mismatch")
            self.assertEqual(repository_file_state(repo), before)


if __name__ == "__main__":
    unittest.main()
