"""experiment/run-cost.py counts tokens once per message, across subagent logs, with stated definitions."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "experiment" / "run-cost.py"


def usage(inp=0, out=0, create=0, read=0):
    return {"input_tokens": inp, "output_tokens": out,
            "cache_creation_input_tokens": create, "cache_read_input_tokens": read}


def assistant(mid, at, use, blocks=()):
    return {"type": "assistant", "timestamp": at,
            "message": {"id": mid, "role": "assistant", "content": list(blocks), "usage": use}}


def tool_use(tool_id, name, **data):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": data}


def tool_result(tool_id, at, text):
    return {"type": "user", "timestamp": at,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tool_id, "content": text}]}}


class RunCostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, path, entries, raw=()):
        path = self.tmp / path
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(entry) for entry in entries] + list(raw)
        path.write_text("\n".join(lines) + "\n")
        return path

    def cost(self, *args, expect=0):
        r = subprocess.run([sys.executable, str(SCRIPT)] + [str(a) for a in args],
                           text=True, capture_output=True)
        self.assertEqual(r.returncode, expect, r.stdout + r.stderr)
        return json.loads(r.stdout) if expect == 0 else r

    def test_streamed_lines_of_one_message_count_once(self):
        log = self.write("s.jsonl", [
            assistant("m1", "2026-01-01T00:00:00Z", usage(10, 1, 100, 1000)),
            assistant("m1", "2026-01-01T00:00:01Z", usage(10, 7, 100, 1000)),
            assistant("m2", "2026-01-01T00:00:02Z", usage(1, 2, 3, 4))])
        out = self.cost(log)
        self.assertEqual((out["input"], out["output"], out["cache_creation"], out["cache_read"]),
                         (11, 9, 103, 1004))
        self.assertEqual(out["total"], 11 + 9 + 103 + 1004)
        self.assertEqual(out["assistant_messages"], 2)

    def test_subagent_log_is_added_and_skill_names_the_phase(self):
        main = self.write("raw/sid.jsonl", [
            assistant("a", "2026-01-01T00:00:00Z", usage(1, 1, 1, 1)),
            assistant("b", "2026-01-01T00:01:00Z", usage(2, 2, 2, 2),
                      [tool_use("t1", "Skill", skill="ct-flows")])])
        self.write("raw/sid/subagents/agent-x.jsonl", [
            assistant("c", "2026-01-01T00:02:00Z", usage(4, 4, 4, 4))])
        for target in (main, self.tmp / "raw"):
            out = self.cost(target)
            self.assertEqual(out["total"], 4 + 8 + 16)
            self.assertEqual(out["logs"], 2)
            # Each log starts without a phase: the subagent's turn is not in ct-flows.
            self.assertEqual(out["by_phase"]["(before first skill)"]["total"], 4 + 16)
            self.assertEqual(out["by_phase"]["ct-flows"]["total"], 8)
            self.assertEqual(out["wall_minutes"], 2.0)

    def test_reading_a_skill_file_starts_a_phase(self):
        log = self.write("s.jsonl", [
            assistant("a", "2026-01-01T00:00:00Z", usage(1),
                      [tool_use("t1", "Read", file_path="/p/.claude/skills/ct-new/SKILL.md")]),
            assistant("b", "2026-01-01T00:00:01Z", usage(2))])
        out = self.cost(log)
        self.assertEqual(set(out["by_phase"]), {"ct-new"})
        self.assertEqual(out["by_phase"]["ct-new"]["input"], 3)

    def test_by_tool_counts_issuing_turns_and_result_bytes(self):
        log = self.write("s.jsonl", [
            assistant("a", "2026-01-01T00:00:00Z", usage(0, 5),
                      [tool_use("t1", "Bash", command="ls"), tool_use("t2", "Read", file_path="/x")]),
            tool_result("t1", "2026-01-01T00:00:01Z", "abcd"),
            tool_result("t2", "2026-01-01T00:00:02Z", "ef"),
            assistant("b", "2026-01-01T00:00:03Z", usage(0, 3), [tool_use("t3", "Bash", command="pwd")]),
            tool_result("t3", "2026-01-01T00:00:04Z", "gh")])
        tools = self.cost(log)["by_tool"]
        self.assertEqual((tools["Bash"]["output"], tools["Bash"]["calls"], tools["Bash"]["result_bytes"]), (8, 2, 6))
        self.assertEqual((tools["Read"]["output"], tools["Read"]["result_bytes"]), (5, 2))

    def test_idle_gaps_are_not_active_time(self):
        log = self.write("s.jsonl", [
            assistant("a", "2026-01-01T00:00:00Z", usage(1)),
            assistant("b", "2026-01-01T00:02:00Z", usage(1)),
            assistant("c", "2026-01-01T01:02:00Z", usage(1))])
        out = self.cost(log)
        self.assertEqual(out["wall_minutes"], 62.0)
        self.assertEqual(out["active_minutes"], 2.0)
        self.assertEqual(self.cost(log, "--gap-minutes", "120")["active_minutes"], 62.0)

    def test_definition_is_in_the_output(self):
        out = self.cost(self.write("s.jsonl", [assistant("a", "2026-01-01T00:00:00Z", usage(1))]))
        self.assertIn("total = input + output + cache_creation + cache_read", out["token_definition"])

    def test_malformed_lines_are_counted_not_dropped_silently(self):
        log = self.write("s.jsonl", [assistant("a", "2026-01-01T00:00:00Z", usage(1))],
                         raw=["{not json", "[1, 2]"])
        out = self.cost(log)
        self.assertEqual(out["skipped_lines"], 2)
        self.assertEqual(out["total"], 1)

    def test_empty_input_exits_2(self):
        empty = self.tmp / "empty.jsonl"
        empty.write_text("")
        for target in (empty, self.tmp / "missing.jsonl", self.tmp / "no-logs"):
            (self.tmp / "no-logs").mkdir(exist_ok=True)
            r = self.cost(target, expect=2)
            self.assertIn("no session log lines", r.stderr)

    def test_a_token_kind_no_log_reports_is_unknown_not_zero(self):
        entry = assistant("a", "2026-01-01T00:00:00Z", {"input_tokens": 3, "output_tokens": 4})
        out = self.cost(self.write("s.jsonl", [entry]))
        self.assertEqual((out["input"], out["output"]), (3, 4))
        self.assertIsNone(out["cache_read"])
        self.assertIsNone(out["total"])

    def test_run_json_gets_tokens_minutes_and_breakdown_and_keeps_other_keys(self):
        log = self.write("s.jsonl", [
            assistant("a", "2026-01-01T00:00:00Z", usage(1, 2, 3, 4)),
            assistant("b", "2026-01-01T00:03:00Z", usage(1, 1, 1, 1))])
        run = self.tmp / "run.json"
        original = {"version": 1, "run_id": "r1", "tokens": None, "notes": "kept"}
        run.write_text(json.dumps(original))
        self.cost(log, "--run-json", run)
        data = json.loads(run.read_text())
        self.assertEqual(data["tokens"], 14)
        self.assertEqual(data["minutes"], 3.0)
        self.assertEqual({k: data["tokens_breakdown"][k] for k in
                          ("input", "output", "cache_creation", "cache_read")},
                         {"input": 2, "output": 3, "cache_creation": 4, "cache_read": 5})
        for key in ("version", "run_id", "notes"):
            self.assertEqual(data[key], original[key])
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.startswith(".run-cost-")], [])

    def test_timeline_dates_tool_calls_and_text_once_each(self):
        text = {"type": "text", "text": "Sign-up is broken."}
        log = self.write("raw/s.jsonl", [
            {"type": "user", "timestamp": "2026-01-01T00:00:00Z", "message": {"role": "user", "content": "go"}},
            assistant("a", "2026-01-01T00:00:10Z", usage(1), [tool_use("t1", "Bash", command="npm test")]),
            assistant("a", "2026-01-01T00:00:11Z", usage(1), [tool_use("t1", "Bash", command="npm test")]),
            tool_result("t1", "2026-01-01T00:00:20Z", "ok"),
            assistant("b", "2026-01-01T00:01:00Z", usage(1), [text]),
            assistant("b", "2026-01-01T00:01:01Z", usage(1), [text])])
        self.write("raw/s/subagents/agent-x.jsonl", [
            assistant("c", "2026-01-01T00:00:30Z", usage(1),
                      [tool_use("t2", "mcp__playwright__browser_click", element="Save")])])
        out = self.cost(log)
        self.assertEqual([(e["seconds"], e["kind"], e.get("tool")) for e in out["timeline"]],
                         [(10.0, "tool_use", "Bash"), (30.0, "tool_use", "mcp__playwright__browser_click"),
                          (60.0, "text", None)])
        self.assertEqual(out["timeline"][0]["detail"], "npm test")
        self.assertEqual(out["timeline"][1]["log"], "agent-x.jsonl")
        self.assertEqual(out["timeline"][2]["detail"], "Sign-up is broken.")
        self.assertIn("not when the agent learned it", out["timeline_definition"])

    def test_test_executions_are_counted_with_their_outcome(self):
        def failed(tool_id, at):
            entry = tool_result(tool_id, at, "1 failing")
            entry["message"]["content"][0]["is_error"] = True
            return entry
        log = self.write("s.jsonl", [
            assistant("a", "2026-01-01T00:00:00Z", usage(1), [tool_use("t1", "Bash", command="cd app && npm test")]),
            tool_result("t1", "2026-01-01T00:00:01Z", "ok"),
            assistant("b", "2026-01-01T00:00:02Z", usage(1),
                      [tool_use("t2", "Bash", command="node --disable-warning=X --test tests/a.test.js")]),
            failed("t2", "2026-01-01T00:00:03Z"),
            assistant("c", "2026-01-01T00:00:04Z", usage(1),
                      [tool_use("t3", "Bash", command="python3 .clickthrough/bin/ct.py run --flow f -- pytest")]),
            assistant("d", "2026-01-01T00:00:05Z", usage(1), [tool_use("t4", "Bash", command="ls tests"),
                                                              tool_use("t5", "Read", file_path="/x/test.js")])])
        tests = self.cost(log)["test_executions"]
        self.assertEqual((tests["count"], tests["failed"], tests["unknown"]), (3, 1, 1))
        self.assertEqual(tests["by_runner"], {"npm test": 1, "node --test": 1, "Clickthrough check": 1})
        self.assertEqual([c["id"] for c in tests["calls"]], ["t1", "t2", "t3"])
        out = self.cost(log)
        self.assertIn("Whether a test was necessary is not in the logs", out["test_executions_definition"])

    def test_models_named_in_the_log_are_counted(self):
        first = assistant("a", "2026-01-01T00:00:00Z", usage(1))
        first["message"]["model"] = "model-x"
        second = assistant("b", "2026-01-01T00:00:01Z", usage(1))
        out = self.cost(self.write("s.jsonl", [first, second]))
        self.assertEqual(out["models"], {"model-x": 1})

    def test_run_json_is_not_changed_when_tokens_are_unknown(self):
        log = self.write("s.jsonl", [assistant("a", "2026-01-01T00:00:00Z", {"input_tokens": 3})])
        run = self.tmp / "run.json"
        run.write_text('{"tokens": null}')
        self.cost(log, "--run-json", run, expect=2)
        self.assertEqual(run.read_text(), '{"tokens": null}')


if __name__ == "__main__":
    unittest.main()
