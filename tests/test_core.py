"""Unit tests for agy-trim v0.3 core engine modules."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.circuit_breaker import check_pre_tool, record_post_tool
from core.config import DEFAULT_CONFIG, load_config
from core.detect import detect_stacks, get_recommended_verify_commands
from core.doctor import run_doctor
from core.guardrails import evaluate_guardrails
from core.handoff import handle_pre_invocation, handle_session_start
from core.state import clear_parent_subagent_spawn, default_state
from core.verification import evaluate_stop_gate, record_verification_event


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init"], cwd=path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, capture_output=True, check=True)


class TestGuardrails(unittest.TestCase):
    def test_blocks_destructive_commands(self) -> None:
        for cmd in (
            "rm -rf /",
            "rm -rf ~",
            "git push --force origin main",
            "git push -f",
            "git reset --hard HEAD~1",
            "psql -c 'DROP TABLE users;'",
        ):
            res = evaluate_guardrails("run_command", {"CommandLine": cmd}, DEFAULT_CONFIG)
            self.assertEqual(res.decision, "deny", f"Expected deny for: {cmd}")

    def test_git_push_uses_cacheable_ask_while_publish_uses_force_ask(self) -> None:
        res_push = evaluate_guardrails("run_command", {"CommandLine": "git push origin main"}, DEFAULT_CONFIG)
        self.assertEqual(res_push.decision, "ask")

        for cmd in ("npm publish", "cargo publish", "terraform apply"):
            res = evaluate_guardrails("run_command", {"CommandLine": cmd}, DEFAULT_CONFIG)
            self.assertEqual(res.decision, "force_ask", f"Expected force_ask for: {cmd}")

    def test_bare_env_dump_blocked_but_env_prefix_allowed(self) -> None:
        self.assertEqual(evaluate_guardrails("run_command", {"CommandLine": "env"}, DEFAULT_CONFIG).decision, "force_ask")
        self.assertEqual(evaluate_guardrails("run_command", {"CommandLine": "printenv"}, DEFAULT_CONFIG).decision, "force_ask")
        self.assertEqual(evaluate_guardrails("run_command", {"CommandLine": "env | grep TOKEN"}, DEFAULT_CONFIG).decision, "force_ask")
        # Setting an env var for pytest must NOT false-trip
        self.assertEqual(
            evaluate_guardrails("run_command", {"CommandLine": "env DEBUG=1 pytest tests/mock.key.py"}, DEFAULT_CONFIG).decision,
            "allow",
        )

    def test_allows_safe_commands(self) -> None:
        for cmd in (
            "pytest -q",
            "npm test",
            "git status",
            "rm -rf ./tmp/cache",
            'git commit -m "docs: mention DROP TABLE guardrail"',
            'grep -rn "git push --force" core/',
            'git log --grep="DROP TABLE" -n 5',
            'python3 -c "print(\'git reset --hard\')"',
        ):
            res = evaluate_guardrails("run_command", {"CommandLine": cmd}, DEFAULT_CONFIG)
            self.assertEqual(res.decision, "allow", f"Expected allow for: {cmd}")

    def test_protects_secret_files_but_allows_examples(self) -> None:
        self.assertEqual(evaluate_guardrails("read_file", {"Path": "/repo/.env.production"}, DEFAULT_CONFIG).decision, "force_ask")
        self.assertEqual(evaluate_guardrails("read_file", {"Path": "/home/user/.ssh/id_ed25519"}, DEFAULT_CONFIG).decision, "force_ask")
        self.assertEqual(evaluate_guardrails("read_file", {"Path": "/repo/.env.example"}, DEFAULT_CONFIG).decision, "allow")

    def test_subagent_broad_audit_and_define_subagent_recursion_guard(self) -> None:
        # Unscoped whole-repo audit on pro/auto asks
        broad_pro = {"TypeName": "research", "Role": "Auditor", "Model": "pro", "Prompt": "Audit the entire repo"}
        self.assertEqual(evaluate_guardrails("invoke_subagent", broad_pro, DEFAULT_CONFIG).decision, "force_ask")

        broad_auto = {"TypeName": "research", "Role": "Auditor", "Model": "inherit", "Prompt": "Review the whole codebase"}
        self.assertEqual(evaluate_guardrails("invoke_subagent", broad_auto, DEFAULT_CONFIG, parent_model="auto").decision, "force_ask")

        # Scoped directory review ("all files in auth/") must NOT false-trip!
        scoped = {"TypeName": "research", "Role": "Auditor", "Model": "pro", "Prompt": "Review all files in auth/ for bugs"}
        self.assertEqual(evaluate_guardrails("invoke_subagent", scoped, DEFAULT_CONFIG).decision, "allow")

        # Cheap flash_lite discovery is allowed
        cheap = {"TypeName": "research", "Role": "Scout", "Model": "flash_lite", "Prompt": "Scan the entire codebase"}
        self.assertEqual(evaluate_guardrails("invoke_subagent", cheap, DEFAULT_CONFIG).decision, "allow")

        # define_subagent with EnableSubagentTools=True asks (prevents /boost grandchild recursion)
        self.assertEqual(
            evaluate_guardrails("define_subagent", {"Name": "nested", "EnableSubagentTools": True}, DEFAULT_CONFIG).decision,
            "force_ask",
        )


class TestCircuitBreaker(unittest.TestCase):
    def test_trips_and_stays_tripped_until_edit_makes_progress(self) -> None:
        state = default_state()
        args = {"CommandLine": "npm test"}
        for _ in range(3):
            record_post_tool("run_command", args, "exit status 1", state)

        # Trips on 4th attempt AND stays tripped on 5th (no self-reset hole!)
        self.assertTrue(check_pre_tool("run_command", args, state, DEFAULT_CONFIG).tripped)
        self.assertTrue(check_pre_tool("run_command", args, state, DEFAULT_CONFIG).tripped)

        # Editing code clears the failure counter so re-running tests works
        record_post_tool("edit_file", {"Path": "/repo/app.ts"}, "", state)
        self.assertFalse(check_pre_tool("run_command", args, state, DEFAULT_CONFIG).tripped)

    def test_fast_fail_on_exit_41_but_not_on_mocked_401_in_pytest(self) -> None:
        state = default_state()
        # Real CLI exit 41 trips immediately on 1st retry
        cli_args = {"CommandLine": "gemini -p 'hello'"}
        record_post_tool("run_command", cli_args, "exit status 41", state)
        dec = check_pre_tool("run_command", cli_args, state, DEFAULT_CONFIG)
        self.assertTrue(dec.tripped)
        self.assertIn("code 41", dec.reason.lower())

        # Unit test mentioning 401 unauthorized / quota exceeded must NOT fast-fail on 1st error
        test_args = {"CommandLine": "pytest tests/test_auth.py"}
        record_post_tool("run_command", test_args, "AssertionError: expected 401 unauthorized, got 200", state)
        self.assertFalse(check_pre_tool("run_command", test_args, state, DEFAULT_CONFIG).tripped)

    def test_subagent_parallel_scopes_allowed_while_duplicate_and_cap_stay_enforced(self) -> None:
        state = default_state()
        s1 = {"TypeName": "research", "Role": "Scout", "Prompt": "Inspect module A"}
        s2 = {"TypeName": "research", "Role": "Scout", "Prompt": "Inspect module B"}
        s3 = {"TypeName": "research", "Role": "Scout", "Prompt": "Inspect module C"}
        s4 = {"TypeName": "research", "Role": "Scout", "Prompt": "Inspect module D"}

        # Distinct prompts with same Role are ALLOWED (parallel scouting!)
        self.assertFalse(check_pre_tool("invoke_subagent", s1, state, DEFAULT_CONFIG).tripped)
        record_post_tool("invoke_subagent", s1, "", state)
        self.assertFalse(check_pre_tool("invoke_subagent", s2, state, DEFAULT_CONFIG).tripped)

        # Exact duplicate (Role + Prompt) is blocked AND stays blocked (no self-reset!)
        self.assertTrue(check_pre_tool("invoke_subagent", s1, state, DEFAULT_CONFIG).tripped)
        self.assertTrue(check_pre_tool("invoke_subagent", s1, state, DEFAULT_CONFIG).tripped)

        # Turn cap (3) trips on 4th distinct spawn AND stays tripped until next turn
        record_post_tool("invoke_subagent", s2, "", state)
        record_post_tool("invoke_subagent", s3, "", state)
        self.assertTrue(check_pre_tool("invoke_subagent", s4, state, DEFAULT_CONFIG).tripped)
        self.assertTrue(check_pre_tool("invoke_subagent", s4, state, DEFAULT_CONFIG).tripped)

    def test_recursive_subagent_deadlock_blocked_across_conversations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent_state = default_state()
            child_state = default_state()
            ws = "/repo/project"

            # Parent spawns a subagent
            record_post_tool(
                "invoke_subagent",
                {"TypeName": "self", "Role": "Worker", "Prompt": "Do task"},
                "",
                parent_state,
                workspace=ws,
                conversation_id="parent-conv",
                plugin_data_dir=tmp,
                now_epoch=1000.0,
            )

            # Child (different conversationId in same workspace) tries to spawn a grandchild -> BLOCKED!
            dec = check_pre_tool(
                "invoke_subagent",
                {"TypeName": "self", "Role": "Grandchild", "Prompt": "Do nested task"},
                child_state,
                DEFAULT_CONFIG,
                workspace=ws,
                conversation_id="child-conv",
                plugin_data_dir=tmp,
                now_epoch=1010.0,
            )
            self.assertTrue(dec.tripped)
            self.assertIn("recursion guard", dec.reason.lower())

            # Once parent finishes and clears tracker, new spawns are allowed again
            clear_parent_subagent_spawn(ws, "parent-conv", plugin_data_dir=tmp)
            dec_after = check_pre_tool(
                "invoke_subagent",
                {"TypeName": "self", "Role": "Fresh", "Prompt": "New task"},
                child_state,
                DEFAULT_CONFIG,
                workspace=ws,
                conversation_id="child-conv",
                plugin_data_dir=tmp,
                now_epoch=1020.0,
            )
            self.assertFalse(dec_after.tripped)

    def test_read_loop_trips_and_resets_on_successful_shell_command(self) -> None:
        state = default_state()
        args = {"Path": "/repo/output.log", "StartLine": 1, "EndLine": 100}
        for _ in range(4):
            record_post_tool("read_file", args, "", state)
        self.assertTrue(check_pre_tool("read_file", args, state, DEFAULT_CONFIG).tripped)

        # Running a shell command that succeeds clears readCounts so updated log can be re-read
        record_post_tool("run_command", {"CommandLine": "./run_build.sh"}, "", state)
        self.assertFalse(check_pre_tool("read_file", args, state, DEFAULT_CONFIG).tripped)


class TestDetectAndDoctor(unittest.TestCase):
    def test_detects_top_five_stacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(
                json.dumps({"scripts": {"test": "vitest run", "typecheck": "tsc --noEmit"}}),
                encoding="utf-8",
            )
            (root / "pnpm-lock.yaml").write_text("", encoding="utf-8")
            (root / "Cargo.toml").write_text("[package]\nname='x'\n", encoding="utf-8")
            (root / "go.mod").write_text("module example.com/x\n", encoding="utf-8")
            (root / "pubspec.yaml").write_text("name: app\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
            (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n[tool.ruff]\n", encoding="utf-8")

            stacks = {s.name: s.verify_commands for s in detect_stacks(root)}
            self.assertIn("pnpm test", stacks["TypeScript/JavaScript"])
            self.assertIn("pnpm run typecheck", stacks["TypeScript/JavaScript"])
            self.assertIn("cargo test", stacks["Rust"])
            self.assertIn("go test ./...", stacks["Go"])
            self.assertIn("flutter test", stacks["Flutter/Dart"])
            self.assertIn("pytest", stacks["Python"])

    def test_doctor_v3_global_rule_duplicates_and_240k_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            fake_home = Path(tmp) / "home"
            root.mkdir()
            (root / "node_modules").mkdir()
            (root / "AGENTS.md").write_text("workspace rule\n", encoding="utf-8")
            # Duplicate AGENTS.md in global ~/.gemini/config/
            gl_cfg = fake_home / ".gemini" / "config"
            gl_cfg.mkdir(parents=True)
            (gl_cfg / "AGENTS.md").write_text("global rule\n", encoding="utf-8")

            # One warm session (180k tok = 720 KB) and one bloated session (260k tok = 1.04 MB)
            t_warm = fake_home / ".gemini" / "antigravity-cli" / "brain" / "conv-warm" / ".system_generated" / "logs" / "transcript.jsonl"
            t_warm.parent.mkdir(parents=True)
            t_warm.write_text("a" * 720_000, encoding="utf-8")

            t_bloat = fake_home / ".gemini" / "antigravity-cli" / "brain" / "conv-bloat" / ".system_generated" / "logs" / "transcript.jsonl"
            t_bloat.parent.mkdir(parents=True)
            t_bloat.write_text("b" * 1_040_000, encoding="utf-8")

            report = run_doctor(root, include_sessions=True, redact=True, home_dir=fake_home)
            self.assertEqual(report["categoryBreakdown"]["duplicateRuleNames"], ["AGENTS.md"])
            self.assertEqual(report["sessions"]["warmOver150k"], 1)
            self.assertEqual(report["sessions"]["bloatedOver240k"], 1)
            self.assertNotIn("conv-bloat", json.dumps(report))


class TestVerificationAndHandoff(unittest.TestCase):
    def test_stop_gate_defaults_to_single_retry_and_clears_on_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, capture_output=True, check=True)

            (root / "app.py").write_text("x = 2\n", encoding="utf-8")
            state = default_state()
            record_verification_event("edit_file", {"Path": str(root / "app.py")}, "", str(root), state, DEFAULT_CONFIG)

            # Default maxStopRetries is now 1 -> 1st Stop continues, 2nd allows stop
            d1 = evaluate_stop_gate(str(root), "NO_TOOL_CALL", True, False, state, DEFAULT_CONFIG)
            self.assertTrue(d1.should_continue)
            self.assertIn("1/1", d1.reason)

            d2 = evaluate_stop_gate(str(root), "NO_TOOL_CALL", True, True, state, DEFAULT_CONFIG)
            self.assertFalse(d2.should_continue)

            # Passing verification clears gate cleanly
            state["stopContinueCount"] = 0
            record_verification_event("run_command", {"CommandLine": "pytest"}, "", str(root), state, DEFAULT_CONFIG)
            d_pass = evaluate_stop_gate(str(root), "NO_TOOL_CALL", True, False, state, DEFAULT_CONFIG)
            self.assertFalse(d_pass.should_continue)

    def test_transcript_token_guard_and_stall_watchdog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            (root / "a.txt").write_text("1", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "c1"], cwd=root, capture_output=True, check=True)

            transcript = root / "transcript.jsonl"
            # Small transcript (~20k tokens) -> zero nag even after many turns (protects hot cache!)
            transcript.write_text("x" * 80_000, encoding="utf-8")
            state = default_state()
            handle_session_start(str(root), state, DEFAULT_CONFIG, now_epoch=1000.0)
            msgs_small = handle_pre_invocation(
                str(root), 0, state, DEFAULT_CONFIG, transcript_path=str(transcript), now_epoch=1060.0
            )
            self.assertEqual(msgs_small, [])

            # Large transcript (~245k tokens) -> triggers cache-aware critical warning once
            transcript.write_text("x" * 980_000, encoding="utf-8")
            msgs_big = handle_pre_invocation(
                str(root), 0, state, DEFAULT_CONFIG, transcript_path=str(transcript), now_epoch=1120.0
            )
            self.assertTrue(any("auto-compaction zone" in m for m in msgs_big))

            # Debounced on next turn
            msgs_big_2 = handle_pre_invocation(
                str(root), 0, state, DEFAULT_CONFIG, transcript_path=str(transcript), now_epoch=1180.0
            )
            self.assertEqual(msgs_big_2, [])

            # Mid-turn 6m gap triggers stall watchdog
            msgs_stall = handle_pre_invocation(
                str(root), 1, state, DEFAULT_CONFIG, transcript_path=str(transcript), now_epoch=1540.0
            )
            self.assertTrue(any("stall watchdog" in m.lower() for m in msgs_stall))

    def test_config_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".agy-trim.json").write_text(
                json.dumps({"verification": {"verifyCommands": ["just check"]}}),
                encoding="utf-8",
            )
            cfg = load_config(root)
            cmds = get_recommended_verify_commands(root, cfg["verification"]["verifyCommands"])
            self.assertEqual(cmds, ["just check"])

    def test_monorepo_subdir_verify_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "apps" / "web"
            sub.mkdir(parents=True)
            (sub / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run"}}), encoding="utf-8")
            cmds = get_recommended_verify_commands(root, mutated_files=["apps/web/src/index.ts"])
            self.assertEqual(cmds, ["(cd apps/web && npm test)"])


if __name__ == "__main__":
    unittest.main()
