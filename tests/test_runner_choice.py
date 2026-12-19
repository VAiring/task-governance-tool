"""Candidate Runner consent, physical grant and local preparation in disposable installs."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from task_governance_tool import cli, review_answer_hook_setup, setup, setup_feature_config as config
from task_governance_tool.cli_parser import CommandLineError, build_parser
from task_governance_tool.setup_runner_choice import (
    RunnerChoice, RunnerChoiceUnavailable, read_runner_choice,
)
from tests.m14_test_support import file_snapshot, make_current_physical_install


class RunnerChoiceParserTests(unittest.TestCase):
    def test_task_edit_help_scopes_selection_and_rebind_to_the_candidate(self):
        def edit_help(candidate):
            output = StringIO()
            with mock.patch.dict("os.environ", COLUMNS="120"), redirect_stdout(output), self.assertRaises(SystemExit) as shown:
                build_parser(runner_candidate=candidate).parse_args(["task", "edit", "--help"])
            self.assertEqual(shown.exception.code, 0)
            return " ".join(output.getvalue().split())

        current = edit_help(False)
        candidate = edit_help(True)
        original = "Keep later Contract edits separate from metadata, status, review-tier and other edits."
        exception = ("Only an explicitly authorized --runner-plan-action may accompany a later Contract revision. "
                     "Keep metadata, status, review-tier and other edits separate.")
        self.assertIn(original, current)
        self.assertIn(exception, candidate)
        self.assertNotIn(original, candidate)
        self.assertEqual(candidate.split("Contract edits:")[-1],
                         current.split("Contract edits:")[-1].replace(original, exception))
        self.assertIn("disable sets global trusted_local=false", current)
        self.assertNotIn("trusted_local", candidate)
        self.assertNotIn("data.runner_procedure.rebind", current)
        for phrase in ("approve one inline/shared procedure without selecting it",
                       "Use alone, with a later Contract revision or with a change to verification text",
                       "data.runner_procedure.rebind object from task show --json TASK_ID on stdin",
                       "keep version and retained", "contract_revision and criterion_digest for the resulting Task",
                       "detach to clear selection without input"):
            self.assertIn(phrase, candidate)

    def test_candidate_rejects_conflicting_choices_before_context_or_input(self):
        parser = build_parser(runner_candidate=True)
        setup = ["setup", "--runner"]
        action = "--runner-plan-action"
        edit = ["task", "edit", "tg_task_0000000000000000", action]
        for args, code, hint in (
            (setup + ["off", "--runner=on"], "invalid_option_combination", "--runner"),
            (setup + ["on", "--runner=off"], "invalid_option_combination", "--runner"),
            (edit + ["disable", action, "replace"], "invalid_argument", "setup --runner off"),
            (edit + ["replace", action + "=disable"], "invalid_argument", "setup --runner off"),
            (edit + ["detach", action, "rebind", action, "disable"], "invalid_argument", "setup --runner off"),
            (edit + ["unknown-value", action, "replace"], "invalid_argument", "arguments are invalid"),
        ):
            stream = StringIO()
            with self.subTest(args=args), redirect_stdout(stream), mock.patch.object(
                cli.cli_parser, "build_parser", return_value=parser,
            ), mock.patch.object(cli, "make_context") as context, mock.patch("sys.stdin") as stdin:
                self.assertEqual(cli.main([*args, "--json"]), 1)
                context.assert_not_called()
                self.assertFalse(stdin.mock_calls)
                reply = json.loads(stream.getvalue())
                self.assertEqual(reply["command"], "parse")
                self.assertEqual(reply["errors"][0]["code"], code)
                self.assertIn(hint, reply["errors"][0]["message"])
                self.assertNotIn("unknown-value", stream.getvalue())

    def test_candidate_repeats_one_choice_and_rejects_distinct_actions_in_either_order(self):
        parser = build_parser(runner_candidate=True)
        for value in ("on", "off"):
            args = parser.parse_args(["setup", "--runner", value, "--runner=" + value])
            self.assertEqual(args.runner, value)
        option = "--runner-plan-action"
        edit = ["task", "edit", "tg_task_0000000000000000"]
        self.assertFalse(hasattr(parser.parse_args(edit), "runner_plan_action"))
        self.assertEqual(build_parser().parse_args([*edit, option, "disable"]).runner_plan_action, "disable")
        actions = ("replace", "rebind", "detach")
        for first in actions:
            for second in actions:
                args = [*edit, option, first, option + "=" + second]
                if first == second:
                    self.assertEqual(parser.parse_args(args).runner_plan_action, first)
                else:
                    with self.assertRaises(CommandLineError) as error:
                        parser.parse_args(args)
                    self.assertEqual(error.exception.code, "invalid_option_combination")

    def test_candidate_offers_only_explicit_unified_switch_and_rejects_each_old_one(self):
        current = build_parser()
        candidate = build_parser(runner_candidate=True)
        text = StringIO()
        with redirect_stdout(text), self.assertRaises(SystemExit) as help_exit:
            candidate.parse_args(["setup", "--help"])
        self.assertEqual(help_exit.exception.code, 0)
        self.assertIn("--runner", text.getvalue())
        self.assertIsNone(candidate.parse_args(["setup"]).runner)
        for value in ("on", "off"):
            args = ["setup", "--runner", value]
            self.assertEqual(candidate.parse_args(args).runner, value)
            with self.assertRaises(CommandLineError):
                current.parse_args(args)
        for name in config.LEGACY_RUNNER_FEATURES:
            option = "--" + name.replace("_", "-")
            self.assertNotIn(option, text.getvalue())
            self.assertEqual(getattr(current.parse_args(["setup", option, "on"]), name), "on")
            with self.assertRaisesRegex(CommandLineError, "setup --help.*--runner"):
                candidate.parse_args(["setup", "--runner", "on", option, "off"])


class RunnerChoiceTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.install = make_current_physical_install(Path(temp).resolve(), git_managed=True)
        self.root = self.install.project_root
        self.skill = self.install.skill_root
        self.path = self.skill / "config/verification-runner.json"
        self.hooks = self.root / ".codex/hooks.json"
        self.server = self.root / ".codex/config.toml"
        self.ignore = self.root / ".gitignore"
        with self.ignore.open("a", encoding="utf-8") as stream:
            stream.write("/.agents/skills/task-governance-tool/config/verification-runner.json\n")

    def apply(self, *, preview=False, **choices):
        result = setup.run_setup(repo=str(self.root), repo_explicit=True,
            script_path=self.install.entrypoint, read_only=preview, runner_candidate=True,
            backup_interval_minutes=None, backup_generations=None, feature_selections=choices)
        self.assertTrue(result.ok, result)
        report = result.data["optional_features"]
        self.assertEqual(tuple(report["features"]), config.CANDIDATE_FEATURES)
        if "runner_guidance" in report:
            self.assertIn(report["runner_guidance"], result.text)
        return report

    def read(self):
        return read_runner_choice(self.root, self.skill)

    def test_initial_offer_preview_and_omission_grant_no_authority(self):
        before = file_snapshot(self.root)
        with self.assertRaisesRegex(ValueError, "--runner"):
            self.apply(verification_runner=True)
        preview = self.apply(preview=True, runner=True)
        self.assertEqual(file_snapshot(self.root), before)
        row = preview["features"]["runner"]
        self.assertEqual((row["requested"], row["selection"], row["effective"], row["status"]),
                         (True, "undecided", "off", "preview"))
        for key in ("answer_collection_setup", "verification_entry_setup"):
            self.assertTrue(preview[key]["planned_writes"])
            self.assertEqual(preview[key]["completed_writes"], [])
        report = self.apply()
        self.assertEqual(report["offer"], list(config.CANDIDATE_FEATURES))
        self.assertIn("Recommend setup --runner on", report["runner_guidance"])
        self.assertEqual(self.read(), RunnerChoice(None, None))
        self.assertFalse(self.path.exists() or self.hooks.exists() or self.server.exists())

    def test_isolated_setup_handler_passes_only_supplied_choices(self):
        parser = build_parser(runner_candidate=True)
        context = cli.make_context(parser.parse_args([
            "setup", "--repo", str(self.root), "--runner", "off", "--json",
        ]))
        with mock.patch.object(cli, "cli_script_path", return_value=self.install.entrypoint):
            result = cli.handle_setup(context, runner_candidate=True)
        self.assertTrue(result.ok, result.errors)
        rows = result.data["optional_features"]["features"]
        self.assertEqual({key: row["requested"] for key, row in rows.items()
                          if row["requested"] is not None}, {"runner": False})
        self.assertIs(self.read().enabled, False)
        self.assertFalse(self.hooks.exists() or self.server.exists())

    def test_choice_and_revision_track_real_transitions_not_hook_readiness(self):
        report = self.apply(runner=True)
        for key in ("answer_collection_setup", "verification_entry_setup"):
            self.assertEqual(report[key]["status"], "connection_required")
            self.assertEqual(report[key]["trust"], "unknown")
        first = self.read()
        self.assertIs(first.enabled, True)
        initial = self.path.read_bytes()
        self.assertEqual(json.loads(initial), {"version": 3, "enabled": True, "revision": first.revision})
        self.assertFalse((self.skill / config.CHOICES_PATH).exists() or self.server.exists())
        hooks = self.hooks.read_bytes()
        self.assertEqual(set(json.loads(hooks)["hooks"]), {"PostToolUse", "SubagentStop"})
        self.assertEqual(self.apply()["features"]["runner"]["selection"], "on")
        self.assertEqual(self.apply(preview=True, runner=False)["features"]["runner"]["effective"], "on")
        self.assertEqual(self.apply(runner=True)["features"]["runner"]["status"], "unchanged")
        self.assertEqual(self.path.read_bytes(), initial)
        off = self.apply(runner=False, review_answer_correction=True)
        self.assertEqual(off["features"]["review_answer_correction"]["effective"], "off")
        self.assertEqual(config.read_choices(self.skill)[1], {"review_answer_correction": True})
        self.assertEqual(self.hooks.read_bytes(), hooks)
        denied = self.read()
        self.assertIs(denied.enabled, False)
        self.assertEqual(self.apply()["features"]["runner"]["selection"], "off")
        self.assertEqual(self.read(), denied)
        on = self.apply(runner=True)
        self.assertEqual(on["features"]["review_answer_correction"]["effective"], "on")
        self.assertEqual(len({first.revision, denied.revision, self.read().revision}), 3)

    def test_legacy_or_corrupt_plan_is_never_replaced_or_treated_as_absent(self):
        self.path.parent.mkdir(exist_ok=True)
        for value in ({"version": 1, "plan_id": "taskgov-local-plan", "trusted_local": True, "entries": []},
                      {"version": 3, "enabled": 1, "revision": "a"*32},
                      {"version": 3, "enabled": True, "revision": "wrong"}):
            with self.subTest(value=value):
                raw = config.encode(value)
                self.path.write_bytes(raw)
                with self.assertRaises(RunnerChoiceUnavailable):
                    self.read()
                row = self.apply(runner=True)["features"]["runner"]
                self.assertEqual((row["effective"], row["status"]), ("unknown", "unavailable"))
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertFalse(self.hooks.exists())

    def test_without_git_exclusion_setup_never_publishes_or_prepares_runner(self):
        self.ignore.write_text("/.taskgov/\n", encoding="utf-8")
        report = self.apply(runner=True)
        self.assertEqual(report["features"]["runner"]["status"], "unavailable")
        self.assertEqual(report["answer_collection_setup"], config.hook_diagnostic("review_answer"))
        self.assertEqual(report["verification_entry_setup"], config.hook_diagnostic("verification_entry"))
        self.assertFalse(self.path.exists() or self.hooks.exists())

    def test_failed_withdrawal_reports_saved_grant_and_both_unavailable_hooks(self):
        self.apply(runner=True)
        original = self.read()
        hooks = self.hooks.read_bytes()
        with mock.patch("task_governance_tool.setup_runner_choice.runner_plan_mutation_lock",
                        side_effect=OSError("private")):
            report = self.apply(runner=False)
        row = report["features"]["runner"]
        self.assertEqual((row["requested"], row["selection"], row["effective"], row["status"]),
                         (False, "on", "on", "unavailable"))
        for key, error in (("answer_collection_setup", "review_answer_setup_unavailable"),
                           ("verification_entry_setup", "verification_entry_setup_unavailable")):
            self.assertEqual(report[key], dict(status="unavailable", connection="unknown", trust="unknown",
                                               planned_writes=[], completed_writes=[], error=error))
        self.assertEqual(self.read(), original)
        self.assertEqual(self.hooks.read_bytes(), hooks)
        self.assertNotIn("private", str(report))

    def test_partial_preparation_keeps_grant_and_completed_prefix_without_extending_entry_rights(self):
        self.server.parent.mkdir(exist_ok=True)
        initial = b'[mcp_servers.taskgov_review_wait]\ncommand="fixture"\nenabled_tools=["review_wait_inspect"]\n'
        self.server.write_bytes(initial)
        publish = review_answer_hook_setup._publish

        def fail_allowlist(path, *args):
            if path == self.server:
                raise OSError("private")
            publish(path, *args)

        with mock.patch.object(review_answer_hook_setup, "_publish", side_effect=fail_allowlist):
            report = self.apply(runner=True)
        self.assertNotIn("private", str(report))
        row = report["features"]["runner"]
        self.assertEqual((row["selection"], row["status"]), ("on", "unavailable"))
        self.assertEqual(report["answer_collection_setup"]["completed_writes"], ["review_answer_hook_prepare"])
        self.assertEqual(report["verification_entry_setup"]["connection"], "tool_not_allowed")
        self.assertEqual(self.server.read_bytes(), initial)
        original = self.read()
        retry = self.apply()
        self.assertEqual(self.read(), original)
        self.assertEqual(retry["answer_collection_setup"]["completed_writes"], ["review_answer_tool_allowlist_prepare"])
        self.assertEqual(retry["verification_entry_setup"]["connection"], "tool_not_allowed")
        with mock.patch("task_governance_tool.setup_runner_choice.setup_verification_entry_hook",
                        side_effect=ImportError("private")):
            failed = self.apply()
        self.assertEqual(failed["verification_entry_setup"]["error"], "verification_entry_setup_unavailable")
        self.assertEqual(failed["answer_collection_setup"]["status"], "current")
        self.assertEqual(self.read(), original)
