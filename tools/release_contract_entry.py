"""Task-specific release check for a metadata-free, pinned Runner source copy."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
SOURCE_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE_ROOT), str(SOURCE_ROOT / "task-governance-tool/scripts")]

from tools import release_contract  # noqa: E402
from task_governance_tool.completion import safe_git_environment  # noqa: E402


class SnapshotInventoryError(ValueError):
    """A fixed source copy cannot establish the approved tracked inventory."""


def snapshot_tracked_paths(source: Path, expected_tree: str, *, scratch_root: Path | None = None) -> tuple[str, ...]:
    """Reconstruct outside source and require an independently pinned tree."""
    if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", expected_tree) is None:
        raise SnapshotInventoryError("invalid_expected_tree")
    source = source.resolve(strict=True)
    if not source.is_dir() or os.path.lexists(source / ".git"):
        raise SnapshotInventoryError("source_has_git_metadata")
    if scratch_root is not None:
        try:
            if not scratch_root.is_absolute():
                raise SnapshotInventoryError("invalid_scratch_root")
            scratch_root = scratch_root.resolve(strict=True)
            if not scratch_root.is_dir() or scratch_root == source or source in scratch_root.parents:
                raise SnapshotInventoryError("invalid_scratch_root")
        except OSError:
            raise SnapshotInventoryError("invalid_scratch_root") from None
    environment = safe_git_environment()
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    with tempfile.TemporaryDirectory(prefix="taskgov-release-index-", dir=scratch_root) as directory:
        git_dir = Path(directory) / "metadata.git"

        def run(arguments: list[str]) -> bytes:
            return subprocess.run(
                ["git", *arguments], cwd=source, env=environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                check=True, timeout=180,
            ).stdout

        run(["init", "--bare", "--quiet", "--template=",
             "--object-format=" + ("sha1" if len(expected_tree) == 40 else "sha256"),
             str(git_dir)])
        prefix = ["--git-dir", str(git_dir), "--work-tree", str(source),
                  "-c", "core.autocrlf=false"]
        run([*prefix, "add", "--all", "--force", "--", "."])
        actual_tree = run([*prefix, "write-tree"]).decode("ascii").strip()
        if actual_tree != expected_tree:
            raise SnapshotInventoryError("snapshot_tree_mismatch")
        return tuple(path.decode("utf-8") for path in
                     run([*prefix, "ls-files", "-z"]).split(b"\0") if path)


def check_snapshot(source: Path, expected_tree: str, *, scratch_root: Path | None = None) -> dict:
    tracked = snapshot_tracked_paths(source, expected_tree, scratch_root=scratch_root)
    # The full existing checker is unchanged; no checks are filtered or waived.
    return release_contract.check_release_contract(source, tracked_paths=tracked).to_data()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--scratch-root", type=Path,
                        help="explicit existing temporary parent outside the fixed source")
    args = parser.parse_args(argv)
    try:
        source = args.repo.resolve(strict=True)
        if source != SOURCE_ROOT:
            raise SnapshotInventoryError("source_owner_mismatch")
        result = check_snapshot(source, args.expected_tree, scratch_root=args.scratch_root)
    except SnapshotInventoryError as error:
        result = {"ok": False, "issues": [{"code": str(error)}]}
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {"ok": False, "issues": [{"code": "snapshot_inventory_unavailable"}]}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
