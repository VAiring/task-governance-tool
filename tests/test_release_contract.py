from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from functools import cache
from pathlib import Path

from tools.release_contract import (
    CHECKER_INVOCATION,
    EXPECTED_RELEASE_ORIGIN,
    OFFICIAL_APACHE_2_LICENSE_SHA256,
    check_release_contract,
    collect_runtime_contract,
    forbidden_tracked_artifact,
    _workflow_checks,
)
from tests.package_fixture_support import read_fresh_files
from tools.test_lanes import (
    CI_CHECK_INVOCATION,
    CI_LANE_INVOCATION,
    CI_MATRIX_INVOCATION,
    CI_PLATFORM_SMOKE_INVOCATION,
)


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "task-governance-tool"


@cache
def tracked_paths() -> tuple[str, ...]:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        shell=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise AssertionError("tracked test inventory is unavailable")
    return tuple(
        item.decode("utf-8")
        for item in result.stdout.split(b"\0")
        if item
    )


RUNTIME_CONTRACT = collect_runtime_contract()


def copy_release_fixture(destination: Path, *, source_root: Path = ROOT) -> Path:
    fixture = destination / "repository"
    fixture.mkdir()
    shutil.copy2(source_root / "LICENSE", fixture / "LICENSE")
    shutil.copy2(source_root / "README.md", fixture / "README.md")

    (fixture / ".github" / "workflows").mkdir(parents=True)
    shutil.copy2(
        source_root / ".github" / "workflows" / "ci.yml",
        fixture / ".github" / "workflows" / "ci.yml",
    )

    (fixture / "tools").mkdir()
    for name in ("release_contract.py", "document_contract.py", "test_lanes.py", "windows_ci_shards.py", "ci_candidate.py"):
        shutil.copy2(source_root / "tools" / name, fixture / "tools" / name)

    (fixture / "docs" / "releases").mkdir(parents=True)
    for relative in (
        "specification.md",
        "design.md",
        "release-install.md",
        "releases/v0.10.0.md",
        "releases/v0.11.0.md",
        "releases/v0.12.0.md",
        "releases/v0.13.0.md",
    ):
        source = source_root / "docs" / Path(*relative.split("/"))
        target = fixture / "docs" / Path(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

    shutil.copytree(
        source_root / "task-governance-tool",
        fixture / "task-governance-tool",
        ignore=shutil.ignore_patterns(
            "config",
            "state",
            "__pycache__",
            "*.pyc",
            ".pytest_cache",
        ),
    )
    # Preserve the original manifest, even if missing or corrupt. Release
    # qualification must not use the manifest-regenerating current basis.
    read_fresh_files(path for path in fixture.rglob("*") if path.is_file())
    return fixture


def file_snapshot(root: Path) -> tuple[tuple[str, str], ...]:
    return tuple(
        (
            path.relative_to(root).as_posix(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in sorted(root.rglob("*"), key=lambda item: item.as_posix())
        if path.is_file()
    )


def issue_codes(result) -> set[str]:
    return {issue.code for issue in result.issues}


def check_fixture(
    fixture: Path,
    *,
    inventory: tuple[str, ...] | None = None,
):
    return check_release_contract(
        fixture,
        tracked_paths=tracked_paths() if inventory is None else inventory,
        runtime_contract=RUNTIME_CONTRACT,
    )


class ReleaseContractCheckerTests(unittest.TestCase):
    def test_current_repository_passes_with_owner_derived_runtime_values(self):
        result = check_release_contract(ROOT)
        runtime = collect_runtime_contract()

        self.assertTrue(result.ok, result.issues)
        self.assertEqual(result.runtime, runtime)
        self.assertEqual(len(runtime.public_commands), 24)
        self.assertEqual(result.ci_python_versions, ("3.12", "3.14"))
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(result.manifest_core_count, len(manifest["core_files"]))
        self.assertEqual(manifest["release_origin"], EXPECTED_RELEASE_ORIGIN)
        self.assertEqual(
            hashlib.sha256((ROOT / "LICENSE").read_bytes()).hexdigest(),
            OFFICIAL_APACHE_2_LICENSE_SHA256,
        )

    def test_clean_fixture_is_deterministic_and_read_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            before = file_snapshot(fixture)

            first = check_fixture(fixture)
            second = check_fixture(fixture)

            self.assertTrue(first.ok, first.issues)
            self.assertEqual(first, second)
            self.assertEqual(file_snapshot(fixture), before)
            self.assertFalse(any(fixture.rglob("__pycache__")))

    def test_manifest_missing_declared_missing_extra_and_hash_mismatch_fail(self):
        cases = (
            (
                "manifest_missing",
                lambda fixture: (
                    fixture
                    / "task-governance-tool"
                    / "release-manifest.json"
                ).unlink(),
                tracked_paths(),
                "manifest_missing",
            ),
            (
                "declared_file_missing",
                lambda fixture: (
                    fixture
                    / "task-governance-tool"
                    / "assets"
                    / "task-viewer.template.html"
                ).unlink(),
                tracked_paths(),
                "package_integrity_mismatch",
            ),
            (
                "extra_core_file",
                lambda fixture: (
                    fixture / "task-governance-tool" / "unexpected.txt"
                ).write_text("unexpected\n", encoding="utf-8"),
                (*tracked_paths(), "task-governance-tool/unexpected.txt"),
                "package_integrity_mismatch",
            ),
            (
                "hash_mismatch",
                lambda fixture: (
                    fixture / "task-governance-tool" / "SKILL.md"
                ).write_text("changed\n", encoding="utf-8"),
                tracked_paths(),
                "package_integrity_mismatch",
            ),
        )
        for name, mutate, inventory, expected_code in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                mutate(fixture)

                result = check_fixture(fixture, inventory=inventory)

                self.assertFalse(result.ok)
                self.assertIn(expected_code, issue_codes(result))

    def test_license_mismatch_manifest_coverage_and_notice_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            (fixture / "LICENSE").write_text(
                "not the approved license\n",
                encoding="utf-8",
            )

            mismatch = check_fixture(fixture)

            self.assertIn("license_mismatch", issue_codes(mismatch))
            self.assertIn("license_not_official", issue_codes(mismatch))

        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            manifest_path = (
                fixture / "task-governance-tool" / "release-manifest.json"
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["core_files"].pop("LICENSE")
            manifest_path.write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            (fixture / "NOTICE").write_text("unreviewed\n", encoding="utf-8")

            result = check_fixture(
                fixture,
                inventory=(*tracked_paths(), "NOTICE"),
            )

            self.assertIn("license_manifest_mismatch", issue_codes(result))
            self.assertIn("notice_present", issue_codes(result))

    def test_manifest_skill_and_agent_metadata_invalidity_fail(self):
        cases = (
            (
                "manifest",
                lambda fixture: _replace_manifest_origin(
                    fixture,
                    "not-a-release-origin",
                ),
                "manifest_invalid",
            ),
            (
                "valid_but_wrong_origin",
                lambda fixture: _replace_manifest_origin(
                    fixture,
                    "github:OtherOwner/other-repository",
                ),
                "release_origin_mismatch",
            ),
            (
                "skill",
                lambda fixture: (
                    fixture / "task-governance-tool" / "SKILL.md"
                ).write_text(
                    "---\nname: wrong-name\ndescription: task trigger\n---\n",
                    encoding="utf-8",
                ),
                "skill_metadata_invalid",
            ),
            (
                "agent",
                lambda fixture: (
                    fixture
                    / "task-governance-tool"
                    / "agents"
                    / "openai.yaml"
                ).write_text(
                    'interface:\n  short_description: "too short"\n',
                    encoding="utf-8",
                ),
                "agent_metadata_invalid",
            ),
        )
        for name, mutate, expected_code in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                mutate(fixture)

                result = check_fixture(fixture)

                self.assertFalse(result.ok)
                self.assertIn(expected_code, issue_codes(result))

    def test_each_command_inventory_and_release_identity_drift_fail(self):
        command_documents = (
            (
                "docs/specification.md",
                "`taskgov task show`",
                "`taskgov task bogus`",
            ),
            (
                "task-governance-tool/references/cli_contracts.md",
                "8. `task show`",
                "8. `task bogus`",
            ),
        )
        for relative, original, changed in command_documents:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                path = fixture / Path(*relative.split("/"))
                text = path.read_text(encoding="utf-8")
                self.assertIn(original, text)
                path.write_text(text.replace(original, changed, 1), encoding="utf-8")

                result = check_fixture(fixture)

                self.assertIn("documented_cli_mismatch", issue_codes(result))
                self.assertIn(
                    relative,
                    {issue.subject for issue in result.issues},
                )

        identity_mutations = (
            (f"| SQLite schema | v{RUNTIME_CONTRACT.schema_version} |", "| SQLite schema | v99 |"),
            (
                "| Supported runtime | Python 3.12 or newer on Windows, Linux, "
                "and macOS (ordinary functions) |",
                "| Supported runtime | Python 3.12 or newer on Windows |",
            ),
        )
        for original, changed in identity_mutations:
            with self.subTest(original=original), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                release = fixture / "docs" / "release-install.md"
                text = release.read_text(encoding="utf-8")
                self.assertIn(original, text)
                release.write_text(text.replace(original, changed, 1), encoding="utf-8")

                result = check_fixture(fixture)

                self.assertIn("documented_runtime_mismatch", issue_codes(result))

    def test_command_reference_sections_reject_missing_wrong_and_hidden_routes(self):
        routes = (
            ("README.md", "## Public Commands", "docs/specification.md"),
            ("docs/design.md", "### Command Surface", "specification.md"),
            ("docs/release-install.md", "## Public CLI Surface", "specification.md"),
        )
        mutations = (
            "missing", "wrong_owner", "wrong_anchor", "outside_section",
            "fenced", "comment", "inline_code", "quoted", "indented",
        )
        for relative, heading, owner in routes:
            for mutation in mutations:
                with self.subTest(relative=relative, mutation=mutation), tempfile.TemporaryDirectory() as temporary:
                    fixture = copy_release_fixture(Path(temporary))
                    path = fixture / relative
                    text = path.read_text(encoding="utf-8")
                    original = f"[formal command inventory]({owner}#command-inventory)"
                    self.assertIn(original, text)
                    replacement = {
                        "missing": "formal command inventory",
                        "wrong_owner": f"[formal command inventory]({owner.replace('specification', 'design')}#command-inventory)",
                        "wrong_anchor": f"[formal command inventory]({owner}#missing-inventory)",
                        "outside_section": "formal command inventory",
                        "fenced": f"\n\n```markdown\n{original}\n```\n\n",
                        "comment": f"<!-- {original} -->",
                        "inline_code": f"`{original}`",
                        "quoted": f"\n\n> {original}\n\n",
                        "indented": f"\n\n    {original}\n\n",
                    }[mutation]
                    text = text.replace(original, replacement, 1)
                    if mutation == "outside_section":
                        text = text.replace(heading, f"{original}\n\n{heading}", 1)
                    path.write_text(text, encoding="utf-8")
                    result = check_fixture(fixture)
                    self.assertIn(
                        ("documented_cli_reference_invalid", relative),
                        {(issue.code, issue.subject) for issue in result.issues},
                    )

    def test_command_routes_require_package_guide_and_existing_target_heading(self):
        for relative in ("README.md", "docs/design.md", "docs/release-install.md"):
            with self.subTest(source=relative), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                path = fixture / relative
                text = path.read_text(encoding="utf-8")
                self.assertIn("#invocation-and-public-inventory", text)
                path.write_text(text.replace("#invocation-and-public-inventory", "#contents"), encoding="utf-8")
                self.assertIn(
                    ("documented_cli_reference_invalid", relative),
                    {(issue.code, issue.subject) for issue in check_fixture(fixture).issues},
                )
        for relative, heading in (
            ("docs/specification.md", "### Command Inventory"),
            ("task-governance-tool/references/cli_contracts.md", "## Invocation And Public Inventory"),
        ):
            with self.subTest(target=relative), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                path = fixture / relative
                text = path.read_text(encoding="utf-8")
                path.write_text(text.replace(heading, heading + " Removed"), encoding="utf-8")
                result = check_fixture(fixture)
                self.assertIn("documented_cli_mismatch", issue_codes(result))
                self.assertEqual(
                    {issue.subject for issue in result.issues if issue.code == "documented_cli_reference_invalid"},
                    {"README.md", "docs/design.md", "docs/release-install.md"},
                )

    def test_shared_document_scanner_is_a_required_checker_dependency(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            (fixture / "tools" / "document_contract.py").unlink()
            self.assertIn(
                ("required_file_missing", "tools/document_contract.py"),
                {(issue.code, issue.subject) for issue in check_fixture(fixture).issues},
            )

    def test_project_root_generated_state_is_excluded_from_tracked_source(self):
        forbidden = (
            ".taskgov/current/evidence/index.json",
            ".taskgov/current/evidence/bundles/example.json",
            ".taskgov/taskgov-state.lock",
            ".taskgov/transition.json",
            ".taskgov/retained-source/inventory",
            ".taskgov/current/verification-runner/attempts/example/input/README",
            ".taskgov/current/verification-runner/quarantine/example/record.json",
            "././.TASKGOV/current/write-lock",
            r".\.TASKGOV\current\evidence\index.json",
        )
        for relative in forbidden:
            with self.subTest(relative=relative):
                self.assertTrue(forbidden_tracked_artifact(relative))

        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            result = check_fixture(
                fixture, inventory=(*tracked_paths(), *forbidden)
            )
            self.assertEqual(
                {
                    issue.subject
                    for issue in result.issues
                    if issue.code == "generated_artifact_tracked"
                },
                {relative.replace("\\", "/") for relative in forbidden},
            )

    def test_project_state_exclusion_allows_similarly_named_source(self):
        allowed = (
            ".taskgov.json",
            ".taskgov-template/transition.json",
            "taskgov/current/evidence/index.json",
            "docs/.taskgov-format.md",
            "tests/fixtures/.taskgov/transition.json",
        )
        for relative in allowed:
            with self.subTest(relative=relative):
                self.assertFalse(forbidden_tracked_artifact(relative))

        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            result = check_fixture(fixture, inventory=(*tracked_paths(), *allowed))
            self.assertTrue(result.ok, result.issues)

    def test_generated_tracked_artifacts_fail_but_untracked_state_does_not(self):
        forbidden = (
            "references/copied.md",
            "research.md",
            "task-governance-tool/state/current/taskgov.sqlite",
            "task-governance-tool/config/verification-runner.json",
            "task-governance-tool/config/viewer.json",
            "task-governance-tool/config/effort-advisory.json",
            "task-governance-tool/config/setup-features.json",
            "task-governance-tool/config/unrecognized-local.json",
            ".agents/skills/example/state/taskgov.sqlite-wal",
            "output/task-viewer.html",
            "cache/__pycache__/module.pyc",
            "scratch/run.log",
            "scratch/output.tmp",
        )
        for relative in forbidden:
            with self.subTest(relative=relative):
                self.assertTrue(forbidden_tracked_artifact(relative))
                with tempfile.TemporaryDirectory() as temporary:
                    fixture = copy_release_fixture(Path(temporary))
                    result = check_fixture(
                        fixture,
                        inventory=(*tracked_paths(), relative),
                    )
                    matching = [
                        issue
                        for issue in result.issues
                        if issue.code == "generated_artifact_tracked"
                        and issue.subject == relative
                    ]
                    self.assertEqual(len(matching), 1)

        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            state = (
                fixture
                / "task-governance-tool"
                / "state"
                / "current"
                / "taskgov.sqlite"
            )
            state.parent.mkdir(parents=True)
            state.write_bytes(b"local generated state")
            config = fixture / "task-governance-tool" / "config"
            config.mkdir()
            for name in (
                "verification-runner.json",
                "viewer.json",
                "effort-advisory.json",
            ):
                (config / name).write_text("local config", encoding="utf-8")

            result = check_fixture(fixture)

            self.assertTrue(result.ok, result.issues)

    def test_ci_uses_one_checker_without_the_removed_duplicate_matrices(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )

        self.assertEqual(workflow.count(CHECKER_INVOCATION), 1)
        self.assertEqual(workflow.count(CI_CHECK_INVOCATION), 1)
        self.assertEqual(workflow.count(CI_MATRIX_INVOCATION), 1)
        self.assertEqual(workflow.count(CI_LANE_INVOCATION), 1)
        self.assertEqual(workflow.count(CI_PLATFORM_SMOKE_INVOCATION), 1)
        for removed in (
            "$requiredFiles",
            "$publicTokens",
            "Get-FileHash",
            "Guard generated artifacts",
        ):
            self.assertNotIn(removed, workflow)
        self.assertNotIn("python -m unittest discover -s tests", workflow)
        self.assertIn("Full release-candidate gate", workflow)
        self.assertIn(
            "matrix: ${{ fromJSON(needs.policy.outputs.matrix) }}",
            workflow,
        )
        self.assertIn("doctor --repo . --read-only --json", workflow)

        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            fixture_workflow = fixture / ".github" / "workflows" / "ci.yml"
            fixture_workflow.write_text(
                fixture_workflow.read_text(encoding="utf-8").replace(
                    f"run: {CHECKER_INVOCATION}",
                    f"# run: {CHECKER_INVOCATION}",
                    1,
                ),
                encoding="utf-8",
            )
            commented = check_fixture(fixture)
            self.assertIn("ci_checker_wiring_invalid", issue_codes(commented))

    def test_ci_policy_wiring_event_and_candidate_drift_fail(self):
        def relocate_candidate_condition(text: str) -> str:
            candidate = (
                "    if: ${{ always() && github.event_name == "
                "'workflow_dispatch' && !inputs.platform_only && !inputs.r3_only && !inputs.compare_shards && !inputs.serial_diagnostic }}\n"
            )
            changed = text.replace(
                candidate,
                "    if: ${{ always() && github.event_name == 'push' }}\n",
                1,
            )
            return changed.replace(
                "  test:\n",
                f"  test:\n{candidate}",
                1,
            )

        mutations = (
            (
                "lane_commented",
                lambda text: text.replace(
                    f"run: {CI_LANE_INVOCATION}",
                    f"# run: {CI_LANE_INVOCATION}",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "matrix_commented",
                lambda text: text.replace(
                    f"          $matrix = {CI_MATRIX_INVOCATION}",
                    f"          # $matrix = {CI_MATRIX_INVOCATION}",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "matrix_overridden",
                lambda text: text.replace(
                    '          "matrix=$matrix" | Out-File',
                    "          $matrix = '{\"include\":[]}'\n"
                    '          "matrix=$matrix" | Out-File',
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "test_job_restricted_to_dispatch",
                lambda text: text.replace(
                    "    if: ${{ github.event_name != 'workflow_dispatch' || (!inputs.platform_only && !inputs.r3_only && inputs.serial_diagnostic) }}\n",
                    "    if: github.event_name == 'workflow_dispatch'\n",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "test_job_continue_on_error",
                lambda text: text.replace(
                    "  test:\n",
                    "  test:\n    continue-on-error: true\n",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "permission_write",
                lambda text: text.replace(
                    "  contents: read",
                    "  contents: write",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "extra_job_with_write_permission",
                lambda text: text
                + "\n  unapproved:\n"
                "    runs-on: windows-latest\n"
                "    permissions:\n"
                "      contents: write\n"
                "    steps:\n"
                "      - name: Mutate repository\n"
                "        run: Write-Output mutation\n",
                "ci_test_policy_wiring_invalid",
            ),
            (
                "extra_policy_step",
                lambda text: text.replace(
                    "  test:\n",
                    "      - name: Unapproved policy action\n"
                    "        run: Write-Output mutation\n\n"
                    "  test:\n",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
            (
                "push_branch",
                lambda text: text.replace("- main", "- release", 1),
                "ci_event_policy_invalid",
            ),
            (
                "extra_event",
                lambda text: text.replace(
                    "  workflow_dispatch:\n",
                    "  workflow_dispatch:\n  schedule:\n",
                    1,
                ),
                "ci_event_policy_invalid",
            ),
            (
                "candidate_event",
                lambda text: text.replace(
                    "github.event_name == 'workflow_dispatch'",
                    "github.event_name == 'push'",
                    1,
                ),
                "ci_candidate_gate_invalid",
            ),
            (
                "candidate_condition_relocated",
                relocate_candidate_condition,
                "ci_candidate_gate_invalid",
            ),
            (
                "matrix_source",
                lambda text: text.replace(
                    "matrix: ${{ fromJSON(needs.policy.outputs.matrix) }}",
                    "matrix: ${{ fromJSON('{}') }}",
                    1,
                ),
                "ci_test_policy_wiring_invalid",
            ),
        )
        for name, mutate, expected_code in mutations:
            with self.subTest(name=name):
                original = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
                changed = mutate(original)
                self.assertNotEqual(changed, original)
                issues = []
                _workflow_checks(changed, issues)
                self.assertIn(expected_code, {issue.code for issue in issues}, issues)

        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            (fixture / "tools" / "test_lanes.py").unlink()

            result = check_fixture(fixture)

            self.assertIn("required_file_missing", issue_codes(result))

    def test_r3_dispatch_isolated(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        issues = []
        _workflow_checks(workflow, issues)
        self.assertEqual(issues, [])
        for section, before, after, code in (
            ("r3_only", "type: boolean", "type: string", "ci_event_policy_invalid"),
            ("r3_only", "default: false", "default: true", "ci_event_policy_invalid"),
            ("test", " && !inputs.r3_only", "", "ci_test_policy_wiring_invalid"),
            ("platform-smoke", "inputs.platform_only || ", "", "ci_platform_invalid"),
            ("platform-smoke", " || !inputs.r3_only", "", "ci_platform_invalid"),
            ("release-candidate", " && !inputs.r3_only", "", "ci_candidate_gate_invalid"),
            ("windows-shards", " && !inputs.r3_only", "", "ci_shard_wiring_invalid"),
            ("r3-platform", "github.event_name == 'workflow_dispatch' && ", "", "ci_platform_invalid"),
            ("r3-platform", "!inputs.platform_only && ", "", "ci_platform_invalid"),
            ("r3-platform", " && inputs.r3_only", "", "ci_platform_invalid"),
            ("r3-platform", "needs: policy", "needs: test", "ci_platform_invalid"),
            ("r3-platform", "ubuntu-24.04, ", "", "ci_platform_invalid"),
            ("r3-platform", ", macos-15", "", "ci_platform_invalid"),
            ("r3-platform", 'python-version: "3.12"', 'python-version: "3.14"', "ci_platform_invalid"),
            ("r3-platform", "persist-credentials: false", "persist-credentials: true", "ci_platform_invalid"),
            ("r3-platform", "--r3-platform", "--platform-smoke", "ci_platform_invalid"),
        ):
            with self.subTest(section=section, before=before):
                indent = 6 if section == "r3_only" else 2
                prefix, marker, rest = workflow.partition(f"\n{' ' * indent}{section}:\n")
                self.assertTrue(marker)
                self.assertIn(before, rest)
                issues = []
                _workflow_checks(prefix + marker + rest.replace(before, after, 1), issues)
                self.assertIn(code, {issue.code for issue in issues}, issues)

    def test_ci_platform_description_wording_can_change(self):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        original = (
            "description: Run platform checks only "
            "(not a release candidate)"
        )
        self.assertIn(original, text)
        issues = []
        versions = _workflow_checks(
            text.replace(original, "description: Initial OS smoke checks", 1), issues
        )
        self.assertEqual(issues, [])
        self.assertEqual(versions, ("3.12", "3.14"))

    def test_manual_shard_comparison_keeps_matrix_history_reports_and_candidate_isolation(self):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        prefix, marker, comparison = text.partition("  windows-shards:\n")
        for before, after in (
            ('["3.12", "3.14"]', '["3.12"]'),
            ("[1, 2, 3]", "[1, 2, 2]"),
            ("fetch-depth: 0", "fetch-depth: 1"),
            ("needs: windows-shards", "needs: policy"),
            ("--shard", "--verify"),
            ("--verify", "--shard 1"),
            ("if-no-files-found: error", "if-no-files-found: warn"),
            (" && !inputs.platform_only", ""),
            (" && !inputs.serial_diagnostic", ""),
        ):
            with self.subTest(before=before):
                self.assertIn(before, comparison)
                issues = []
                _workflow_checks(prefix + marker + comparison.replace(before, after, 1), issues)
                self.assertIn("ci_shard_wiring_invalid", {issue.code for issue in issues})
        for bypass in (" && !inputs.compare_shards", " && !inputs.serial_diagnostic"):
            issues = []
            _workflow_checks(text.replace(bypass, ""), issues)
            self.assertIn("ci_candidate_gate_invalid", {issue.code for issue in issues})

    def test_ci_initial_platform_and_full_candidate_boundaries_fail_closed(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
        platform_job = workflow[
            workflow.index("\n  platform-smoke:\n") :
            workflow.index("\n  release-candidate:\n")
        ]
        mutations = (
            (
                "platform_job_missing",
                platform_job,
                "",
                "ci_platform_invalid",
            ),
            (
                "platform_entry_replaced",
                CI_PLATFORM_SMOKE_INVOCATION,
                "python tools/test_lanes.py --repo . --lane all",
                "ci_platform_invalid",
            ),
            (
                "platform_entry_commented",
                f"run: {CI_PLATFORM_SMOKE_INVOCATION}",
                f"# run: {CI_PLATFORM_SMOKE_INVOCATION}",
                "ci_platform_invalid",
            ),
            (
                "macos_missing",
                "os: [ubuntu-24.04, macos-15]",
                "os: [ubuntu-24.04]",
                "ci_platform_invalid",
            ),
            (
                "ubuntu_version_changed",
                "os: [ubuntu-24.04, macos-15]",
                "os: [ubuntu-22.04, macos-15]",
                "ci_platform_invalid",
            ),
            (
                "macos_intel",
                "os: [ubuntu-24.04, macos-15]",
                "os: [ubuntu-24.04, macos-15-intel]",
                "ci_platform_invalid",
            ),
            (
                "platform_input_not_boolean",
                "        type: boolean",
                "        type: string",
                "ci_event_policy_invalid",
            ),
            (
                "platform_only_by_default",
                "        default: false",
                "        default: true",
                "ci_event_policy_invalid",
            ),
            (
                "windows_only_for_initial_mode",
                "    if: ${{ github.event_name != 'workflow_dispatch' || (!inputs.platform_only && !inputs.r3_only && inputs.serial_diagnostic) }}",
                "    if: ${{ inputs.platform_only == true }}",
                "ci_test_policy_wiring_invalid",
            ),
            (
                "initial_mode_claims_candidate",
                " && !inputs.platform_only",
                "",
                "ci_candidate_gate_invalid",
            ),
            (
                "candidate_platform_dependency_missing",
                "      - platform-smoke\n",
                "",
                "ci_candidate_gate_invalid",
            ),
            ("candidate_coverage_dependency_missing", "      - shard-coverage\n", "", "ci_candidate_gate_invalid"),
            ("candidate_windows_dependency_missing", "      - windows-shards\n", "", "ci_candidate_gate_invalid"),
            ("candidate_attempt_omitted", "/attempts/$env:GITHUB_RUN_ATTEMPT/jobs", "/jobs", "ci_candidate_gate_invalid"),
            ("candidate_api_write", "      actions: read\n", "      actions: write\n", "ci_candidate_gate_invalid"),
            ("candidate_job_verification_omitted", " | python -B -m tools.ci_candidate", "", "ci_candidate_gate_invalid"),
            (
                "candidate_platform_result_missing",
                "          PLATFORM_RESULT: ${{ needs.platform-smoke.result }}\n",
                "",
                "ci_candidate_gate_invalid",
            ),
            (
                "candidate_platform_check_missing",
                "            $env:COVERAGE_RESULT -ne 'success' -or\n"
                "            $env:PLATFORM_RESULT -ne 'success'\n",
                "            $env:COVERAGE_RESULT -ne 'success'\n",
                "ci_candidate_gate_invalid",
            ),
            (
                "candidate_platform_failure_accepted",
                "$env:PLATFORM_RESULT -ne 'success'",
                "$env:PLATFORM_RESULT -notin @('success', 'failure')",
                "ci_candidate_gate_invalid",
            ),
            (
                "candidate_platform_skip_accepted",
                "$env:PLATFORM_RESULT -ne 'success'",
                "$env:PLATFORM_RESULT -notin @('success', 'skipped')",
                "ci_candidate_gate_invalid",
            ),
        )
        for name, original, changed, expected_code in mutations:
            with self.subTest(name=name):
                self.assertIn(original, workflow)
                issues = []
                _workflow_checks(workflow.replace(original, changed, 1), issues)
                self.assertIn(expected_code, {issue.code for issue in issues}, issues)

    def test_uninjected_runtime_facts_fail_closed_for_another_repository(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))

            result = check_release_contract(
                fixture,
                tracked_paths=tracked_paths(),
            )

            self.assertIn("runtime_owner_mismatch", issue_codes(result))

    def test_workflow_validation_remains_connected_to_real_release_checker(self):
        original = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        cases = (
            (original.replace("- main", "- release", 1), "ci_event_policy_invalid"),
            (original.replace("  contents: read", "  contents: write", 1), "ci_test_policy_wiring_invalid"),
            (original.replace("github.event_name == 'workflow_dispatch'", "github.event_name == 'push'", 1), "ci_candidate_gate_invalid"),
            (original.replace("os: [ubuntu-24.04, macos-15]", "os: [ubuntu-24.04]", 1), "ci_platform_invalid"),
            (original.replace("description: Run platform checks only (not a release candidate)", "description: Initial OS smoke checks", 1), None),
        )
        for text, code in cases:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                (fixture / ".github/workflows/ci.yml").write_text(
                    text, encoding="utf-8", newline="\n"
                )
                expected = []
                versions = _workflow_checks(text, expected)
                result = check_fixture(fixture)
                self.assertEqual(result.issues, tuple(sorted(set(expected))))
                self.assertEqual(result.ci_python_versions, versions)
                if code is None:
                    self.assertTrue(result.ok, result.issues)
                else:
                    self.assertIn(code, issue_codes(result))

    def test_workflow_missing_or_invalid_encoding_is_rejected_from_real_file(self):
        for content, code in ((None, "required_file_missing"), (b"\xff", "required_file_invalid")):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as temporary:
                fixture = copy_release_fixture(Path(temporary))
                workflow = fixture / ".github/workflows/ci.yml"
                if content is None:
                    workflow.unlink()
                else:
                    workflow.write_bytes(content)
                result = check_fixture(fixture)
                self.assertIn((code, ".github/workflows/ci.yml"),
                              {(issue.code, issue.subject) for issue in result.issues})

    def test_copies_preserve_original_manifest_corruption_and_missing_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = copy_release_fixture(root)
            manifest = source / "task-governance-tool/release-manifest.json"
            original = manifest.read_bytes()
            payload = json.loads(original)
            payload["core_files"]["SKILL.md"] = "sha256:" + "0" * 64
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            before = file_snapshot(source)
            (root / "corrupt").mkdir()
            copied = copy_release_fixture(root / "corrupt", source_root=source)
            self.assertEqual(file_snapshot(copied), before)
            self.assertEqual(file_snapshot(source), before)
            self.assertNotEqual(manifest.read_bytes(), original)
            self.assertIn("package_integrity_mismatch", issue_codes(check_fixture(copied)))
            for relative, _ in before:
                left, right = source / relative, copied / relative
                self.assertFalse(left.samefile(right))
                self.assertFalse(right.is_symlink())
                self.assertEqual(right.stat().st_nlink, 1)
            (copied / "task-governance-tool/SKILL.md").write_bytes(b"changed copy")
            self.assertEqual(file_snapshot(source), before)
            manifest.unlink()
            (root / "missing").mkdir()
            missing = copy_release_fixture(root / "missing", source_root=source)
            self.assertFalse((missing / "task-governance-tool/release-manifest.json").exists())
            self.assertIn("manifest_missing", issue_codes(check_fixture(missing)))

    def test_real_git_inventory_rejects_untracked_packaged_core(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = copy_release_fixture(Path(temporary))
            for arguments in (("init", "--quiet"), ("-c", "core.autocrlf=false", "add", "--", "task-governance-tool")):
                subprocess.run(["git", "-C", str(fixture), *arguments], check=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=30)
            result = check_release_contract(fixture, runtime_contract=RUNTIME_CONTRACT)
            self.assertTrue(result.ok, result.issues)
            index_before = (fixture / ".git/index").read_bytes()
            subprocess.run(["git", "-C", str(fixture), "rm", "--cached", "--", "task-governance-tool/SKILL.md"],
                           check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=30)
            index_changed = (fixture / ".git/index").read_bytes()
            self.assertNotEqual(index_before, index_changed)
            result = check_release_contract(fixture, runtime_contract=RUNTIME_CONTRACT)
            self.assertIn("package_tracked_inventory_mismatch", issue_codes(result))
            self.assertNotIn("package_integrity_mismatch", issue_codes(result))
            self.assertEqual((fixture / ".git/index").read_bytes(), index_changed)


def _replace_manifest_origin(fixture: Path, origin: str) -> None:
    manifest_path = fixture / "task-governance-tool" / "release-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["release_origin"] = origin
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    unittest.main()
