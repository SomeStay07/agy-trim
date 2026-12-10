"""End-to-end stdin/stdout JSON contract tests for AGY and Gemini CLI adapters."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run_adapter(script: Path, event: str, payload: dict) -> dict:
    proc = subprocess.run(
        [sys.executable, str(script), event],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=ROOT,
        check=True,
    )
    return json.loads(proc.stdout)


class TestAgyAdapterContract(unittest.TestCase):
    script = ROOT / "adapters" / "agy.py"

    def test_pre_tool_use_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_adapter(
                self.script,
                "pre_tool_use",
                {
                    "conversationId": "conv-1",
                    "cwd": tmp,
                    "artifactDirectoryPath": tmp,
                    "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "git push --force"}},
                },
            )
            self.assertEqual(set(res.keys()), {"decision", "reason"})
            self.assertEqual(res["decision"], "deny")

            ok = _run_adapter(
                self.script,
                "pre_tool_use",
                {
                    "conversationId": "conv-1",
                    "cwd": tmp,
                    "artifactDirectoryPath": tmp,
                    "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": "pytest"}},
                },
            )
            self.assertEqual(ok, {"decision": "allow"})

    def test_session_start_injects_handoff_protojson(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / ".agents").mkdir()
            (ws / ".agents" / "HANDOFF.md").write_text("# Session Handoff\n- Goal: Ship", encoding="utf-8")
            res = _run_adapter(
                self.script,
                "session_start",
                {"conversationId": "conv-2", "cwd": tmp, "artifactDirectoryPath": tmp},
            )
            self.assertEqual(set(res.keys()), {"injectSteps"})
            step = res["injectSteps"][0]
            self.assertIn("systemMessage", step)
            self.assertIn("systemMessage", step["systemMessage"])
            self.assertIn("Goal: Ship", step["systemMessage"]["systemMessage"])

    def test_stop_allows_when_unmutated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_adapter(
                self.script,
                "stop",
                {
                    "conversationId": "conv-3",
                    "cwd": tmp,
                    "artifactDirectoryPath": tmp,
                    "terminationReason": "NO_TOOL_CALL",
                    "fullyIdle": True,
                    "continuationActive": False,
                },
            )
            self.assertEqual(res, {"decision": "allow"})

    def test_subagent_broad_audit_and_define_subagent_via_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_adapter(
                self.script,
                "pre_tool_use",
                {
                    "conversationId": "conv-4",
                    "cwd": tmp,
                    "artifactDirectoryPath": tmp,
                    "modelName": "auto",
                    "toolCall": {
                        "id": "t3",
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "research",
                            "Role": "Auditor",
                            "Model": "pro",
                            "Prompt": "Audit the entire repo for bugs",
                        },
                    },
                },
            )
            self.assertEqual(res["decision"], "force_ask")
            self.assertIn("subagent guard", res["reason"].lower())

            res_def = _run_adapter(
                self.script,
                "pre_tool_use",
                {
                    "conversationId": "conv-4",
                    "cwd": tmp,
                    "artifactDirectoryPath": tmp,
                    "toolCall": {
                        "id": "t4",
                        "name": "define_subagent",
                        "args": {"Name": "nested", "EnableSubagentTools": True},
                    },
                },
            )
            self.assertEqual(res_def["decision"], "force_ask")
            self.assertIn("recursive", res_def["reason"].lower())


class TestGeminiAdapterContract(unittest.TestCase):
    script = ROOT / "adapters" / "gemini.py"

    def test_before_tool_blocks_force_push_and_maps_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            deny = _run_adapter(
                self.script,
                "before_tool",
                {
                    "session_id": "gem-1",
                    "cwd": tmp,
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "git reset --hard"},
                },
            )
            self.assertEqual(deny["decision"], "deny")

            ask = _run_adapter(
                self.script,
                "before_tool",
                {
                    "session_id": "gem-1",
                    "cwd": tmp,
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "git push origin main"},
                },
            )
            self.assertEqual(ask["decision"], "ask")

    def test_after_agent_allows_clean_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_adapter(
                self.script,
                "after_agent",
                {"session_id": "gem-2", "cwd": tmp},
            )
            self.assertEqual(res, {"decision": "allow"})

    def test_session_start_emits_hook_specific_output_additional_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / ".agents").mkdir()
            (ws / ".agents" / "HANDOFF.md").write_text("# Handoff\n- Goal: Verify Gemini", encoding="utf-8")
            res = _run_adapter(
                self.script,
                "session_start",
                {"session_id": "gem-3", "cwd": tmp},
            )
            self.assertIn("hookSpecificOutput", res)
            self.assertEqual(res["hookSpecificOutput"]["hookEventName"], "SessionStart")
            self.assertIn("Goal: Verify Gemini", res["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main()
