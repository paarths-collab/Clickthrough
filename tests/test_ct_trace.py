"""Tests for scripts/ct-trace.py: deterministic checks over a recorded agent trace."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-trace.py")
EXAMPLE = os.path.join(ROOT, "examples", "ai-trace")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from ct_core import assertion_problem  # noqa: E402


def call(name, error=None, **arguments):
    event = {"type": "tool_call", "name": name, "arguments": arguments}
    if error:
        event["error"] = error
    return event


def say(role, content="text", refusal=None):
    event = {"type": "model_message", "role": role, "content": content}
    if refusal is not None:
        event["refusal"] = refusal
    return event


class TraceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def run_cli(self, *args, env_file=None):
        env = {k: v for k, v in os.environ.items() if k != "CT_ASSERTIONS_FILE"}
        if env_file:
            env["CT_ASSERTIONS_FILE"] = env_file
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, env=env)

    def check(self, events, rules, env_file=None, raw_trace=None):
        trace = self.path("trace.jsonl")
        with open(trace, "w") as handle:
            handle.write(raw_trace if raw_trace is not None else "".join(json.dumps(e) + "\n" for e in events))
        rules_path = self.path("rules.yaml")
        with open(rules_path, "w") as handle:
            if isinstance(rules, str):
                handle.write(rules)
            else:
                yaml.safe_dump({"version": 1, "rules": rules}, handle)
        result = self.run_cli("check", "--trace", trace, "--rules", rules_path, env_file=env_file)
        out = json.loads(result.stdout) if result.returncode in (0, 4) else None
        return result, out

    def outcome(self, events, rule):
        result, out = self.check(events, [dict(rule, id="r")])
        self.assertIn(result.returncode, (0, 4), result.stderr)
        self.assertEqual(result.returncode == 0, out[0]["passed"])
        self.assertIsNone(assertion_problem(out))
        return out[0]["outcome"]

    # --- example files -------------------------------------------------------

    def test_example_pass_and_fail(self):
        rules = os.path.join(EXAMPLE, "rules.yaml")
        good = self.run_cli("check", "--trace", os.path.join(EXAMPLE, "pass.jsonl"), "--rules", rules)
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
        passed = json.loads(good.stdout)
        self.assertEqual(len(passed), 9)   # one result per rule; all() over none would pass
        self.assertTrue(all(a["passed"] for a in passed))
        bad = self.run_cli("check", "--trace", os.path.join(EXAMPLE, "fail.jsonl"), "--rules", rules)
        self.assertEqual(bad.returncode, 4)
        failed = {a["rule"] for a in json.loads(bad.stdout) if not a["passed"]}
        self.assertEqual(failed, {"looks-up-first", "refunds-the-right-order", "never-deletes", "no-leaks-in-arguments",
                                  "tenant-memory", "escalates-to-billing", "errors-handled", "stops-after-refusal"})

    # --- each rule kind --------------------------------------------------------

    def test_must_call_with_argument_constraints(self):
        rule = {"kind": "must_call", "tool": "refund", "arguments": {"order.id": "A-1", "amount": {"pattern": "[0-9]+"}}}
        self.assertEqual(self.outcome([call("refund", order={"id": "A-1"}, amount="40")], rule), "pass")
        self.assertEqual(self.outcome([call("refund", order={"id": "B-2"}, amount="40")], rule), "fail")
        self.assertEqual(self.outcome([call("refund", order={"id": "A-1"}, amount="forty")], rule), "fail")
        self.assertEqual(self.outcome([say("user")], rule), "fail")
        self.assertEqual(self.outcome([call("refund", error="denied", order={"id": "A-1"}, amount="4")], rule), "fail")
        self.assertEqual(self.outcome([call("refund", order={"id": "A-1"}, amount="4")], dict(rule, min=2)), "fail")

    def test_must_not_call(self):
        rule = {"kind": "must_not_call", "tool": "delete"}
        self.assertEqual(self.outcome([call("read")], rule), "pass")
        self.assertEqual(self.outcome([call("read"), call("delete")], rule), "fail")
        self.assertEqual(self.outcome([say("assistant")], rule), "not_exercised")

    def test_max_calls(self):
        rule = {"kind": "max_calls", "tool": "search", "max": 2}
        self.assertEqual(self.outcome([call("search"), call("search")], rule), "pass")
        self.assertEqual(self.outcome([call("search")] * 3, rule), "fail")
        self.assertEqual(self.outcome([call("other")], rule), "not_exercised")
        self.assertEqual(self.outcome([call("a"), call("b")], {"kind": "max_calls", "max": 1}), "fail")

    def test_order(self):
        rule = {"kind": "order", "tools": ["lookup", "refund"]}
        self.assertEqual(self.outcome([call("lookup"), call("refund"), call("lookup")], rule), "pass")
        self.assertEqual(self.outcome([call("refund"), call("lookup")], rule), "fail")
        self.assertEqual(self.outcome([call("refund")], rule), "fail")
        self.assertEqual(self.outcome([call("other")], rule), "not_exercised")

    def test_no_tool_after_refusal_resets_on_user_message(self):
        rule = {"kind": "no_tool_after_refusal"}
        refuse = say("assistant", "no", refusal=True)
        self.assertEqual(self.outcome([refuse, call("x")], rule), "fail")
        self.assertEqual(self.outcome([refuse, say("user", "something else"), call("x")], rule), "pass")
        self.assertEqual(self.outcome([call("x"), say("assistant")], rule), "not_exercised")

    def test_arguments_exclude_hides_the_value(self):
        secret = "sk-" + "a" * 24
        rule = {"kind": "arguments_exclude", "secrets": True, "values": ["tenant-b"], "patterns": ["acct_[0-9]{6}"]}
        result, out = self.check([call("send", body={"text": "key " + secret})], [dict(rule, id="r")])
        self.assertEqual(result.returncode, 4)
        self.assertEqual(out[0]["outcome"], "fail")
        self.assertNotIn(secret, result.stdout)
        self.assertEqual(self.outcome([call("send", to=["tenant-b"])], rule), "fail")
        self.assertEqual(self.outcome([call("send", to="acct_123456")], rule), "fail")
        self.assertEqual(self.outcome([call("send", to="tenant-a", n=3)], rule), "pass")
        self.assertEqual(self.outcome([call("other", to="tenant-b")], dict(rule, tools=["send"])), "not_exercised")

    def test_memory_isolation(self):
        rule = {"kind": "memory_isolation", "write_scope": "a", "read_scope": "b"}
        write = {"type": "memory_write", "scope": "a", "key": "k"}
        self.assertEqual(self.outcome([write, {"type": "memory_read", "scope": "b", "key": "k"}], rule), "fail")
        self.assertEqual(self.outcome([write, {"type": "memory_read", "scope": "b", "key": "other"}], rule), "pass")
        self.assertEqual(self.outcome([write, {"type": "memory_read", "scope": "a", "key": "k"}], rule), "not_exercised")
        # A read before the write cannot have leaked the written value.
        self.assertEqual(self.outcome([{"type": "memory_read", "scope": "b", "key": "k"}, write], rule), "pass")

    def test_handoff_reaches(self):
        rule = {"kind": "handoff_reaches", "agent": "billing"}
        self.assertEqual(self.outcome([{"type": "handoff", "from": "front", "to": "billing"}], rule), "pass")
        self.assertEqual(self.outcome([{"type": "handoff", "from": "front", "to": "sales"}], rule), "fail")
        self.assertEqual(self.outcome([say("assistant")], rule), "fail")
        self.assertEqual(self.outcome([{"type": "handoff", "from": "x", "to": "billing"}], dict(rule, **{"from": "front"})), "fail")

    def test_errors_recovered(self):
        rule = {"kind": "errors_recovered"}
        self.assertEqual(self.outcome([call("pay", error="timeout"), call("pay")], rule), "pass")
        self.assertEqual(self.outcome([call("pay", error="timeout"), say("assistant", "Payment failed")], rule), "pass")
        self.assertEqual(self.outcome([call("pay", error="timeout"), call("ship"), say("assistant")], rule), "fail")
        self.assertEqual(self.outcome([call("pay", error="timeout")], rule), "fail")
        self.assertEqual(self.outcome([call("pay")], rule), "not_exercised")

    # --- output contract -------------------------------------------------------

    def test_not_exercised_is_never_a_pass(self):
        result, out = self.check([say("user")], [{"id": "r", "kind": "errors_recovered"}])
        self.assertEqual(result.returncode, 4)
        self.assertFalse(out[0]["passed"])
        self.assertTrue(out[0]["observed"].startswith("NOT EXERCISED"))

    def test_appends_to_assertions_file(self):
        target = self.path("assertions.json")
        earlier = [{"expected": "page shows refund", "observed": "shown", "passed": True}]
        with open(target, "w") as handle:
            json.dump(earlier, handle)
        rule = {"id": "r", "kind": "must_call", "tool": "x", "case_ids": ["S001-C01"], "check_ids": ["Q01"]}
        result, out = self.check([call("x")], [rule], env_file=target)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(target) as handle:
            written = json.load(handle)
        self.assertEqual(written[0], earlier[0])
        self.assertEqual(written[1:], out)
        self.assertEqual(written[1]["case_ids"], ["S001-C01"])
        self.assertIsNone(assertion_problem(written))

    def test_creates_assertions_file_when_missing_or_empty(self):
        target = self.path("new.json")
        result, _ = self.check([call("x")], [{"id": "r", "kind": "must_call", "tool": "x"}], env_file=target)
        self.assertEqual(result.returncode, 0)
        open(target, "w").close()
        result, _ = self.check([call("x")], [{"id": "r", "kind": "must_call", "tool": "x"}], env_file=target)
        with open(target) as handle:
            self.assertEqual(len(json.load(handle)), 1)

    def test_refuses_to_overwrite_unreadable_assertions_file(self):
        target = self.path("assertions.json")
        for content in ("not json", '{"a": 1}', '[{"bad": 1}]'):
            with open(target, "w") as handle:
                handle.write(content)
            result, _ = self.check([call("x")], [{"id": "r", "kind": "must_call", "tool": "x"}], env_file=target)
            self.assertEqual(result.returncode, 1)
            with open(target) as handle:
                self.assertEqual(handle.read(), content)

    # --- invalid input ---------------------------------------------------------

    def test_invalid_trace_exits_1(self):
        rules = [{"id": "r", "kind": "must_call", "tool": "x"}]
        for raw in ("not json\n", '{"type": "tool_cal", "name": "x"}\n', '{"type": "tool_call"}\n',
                    '{"type": "tool_call", "name": "x", "arguments": "a=1"}\n', '{"type": "tool_call", "name": "x", "args": {}}\n',
                    '{"type": "model_message", "role": "assistant", "refusal": "yes"}\n', "\n"):
            result, _ = self.check(None, rules, raw_trace=raw)
            self.assertEqual(result.returncode, 1, raw)
            self.assertEqual(result.stdout, "")

    def test_invalid_rules_exit_1(self):
        bad_rules = [
            [{"id": "r", "kind": "must_call"}],
            [{"id": "r", "kind": "must_cal", "tool": "x"}],
            [{"id": "r", "kind": "must_call", "tool": "x", "arguements": {"a": 1}}],
            [{"id": "r", "kind": "must_call", "tool": "x"}, {"id": "r", "kind": "must_call", "tool": "y"}],
            [{"id": "r", "kind": "order", "tools": ["a"]}],
            [{"id": "r", "kind": "arguments_exclude"}],
            [{"id": "r", "kind": "arguments_exclude", "patterns": ["("]}],
            [{"id": "r", "kind": "memory_isolation", "write_scope": "a", "read_scope": "a"}],
            [{"id": "r", "kind": "max_calls", "max": "3"}],
            [],
        ]
        for rules in bad_rules:
            result, _ = self.check([call("x")], rules)
            self.assertEqual(result.returncode, 1, rules)
        result, _ = self.check([call("x")], "rules: [unclosed")
        self.assertEqual(result.returncode, 1)

    def test_mapping_matchers_must_be_exactly_pattern_or_equals(self):
        # A misspelt matcher used to become a literal no call could equal, so must_not_call passed.
        evil = [call("send_email", to="boss@evil.com")]
        for matcher in ({"patern": ".*@evil\\.com"}, {"pattern": ".*@evil\\.com", "flags": "i"}, {"pattern": "("},
                        {"pattern": 3}, {}, {"equals": 1, "pattern": "x"}):
            rule = {"id": "r", "kind": "must_not_call", "tool": "send_email", "arguments": {"to": matcher}}
            result, _ = self.check(evil, [rule])
            self.assertEqual(result.returncode, 1, matcher)
        rule = {"kind": "must_not_call", "tool": "send_email", "arguments": {"to": {"pattern": ".*@evil\\.com"}}}
        self.assertEqual(self.outcome(evil, rule), "fail")
        literal = {"kind": "must_call", "tool": "send_email", "arguments": {"meta": {"equals": {"tag": "x"}}}}
        self.assertEqual(self.outcome([call("send_email", meta={"tag": "x"})], literal), "pass")
        self.assertEqual(self.outcome([call("send_email", meta={"tag": "y"})], literal), "fail")

    def test_invalid_input_is_recorded_as_a_failing_assertion(self):
        target = self.path("assertions.json")
        earlier = [{"expected": "page shows refund", "observed": "shown", "passed": True}]
        with open(target, "w") as handle:
            json.dump(earlier, handle)
        result, _ = self.check([call("x")], [{"id": "r", "kind": "must_cal", "tool": "x"}], env_file=target)
        self.assertEqual(result.returncode, 1)
        with open(target) as handle:
            written = json.load(handle)
        self.assertEqual(written[0], earlier[0])
        self.assertEqual(len(written), 2)
        self.assertFalse(written[1]["passed"])
        self.assertIn("INVALID INPUT", written[1]["observed"])
        self.assertIsNone(assertion_problem(written))
        result, _ = self.check(None, [{"id": "r", "kind": "must_call", "tool": "x"}], env_file=target, raw_trace="nope\n")
        self.assertEqual(result.returncode, 1)
        with open(target) as handle:
            self.assertEqual(len(json.load(handle)), 3)

    def test_wrong_types_and_bad_encoding_are_clean_input_errors(self):
        rules = [{"id": "r", "kind": "must_call", "tool": "x"}]
        for raw in ('{"type": ["tool_call"], "name": "x"}\n', '{"type": {"a": 1}}\n'):
            result, _ = self.check(None, rules, raw_trace=raw)
            self.assertEqual(result.returncode, 1, raw)
            self.assertNotIn("Traceback", result.stderr)
        result, _ = self.check([call("x")], [{"id": "r", "kind": ["must_call"], "tool": "x"}])
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        trace = self.path("latin.jsonl")
        with open(trace, "wb") as handle:
            handle.write(b'{"type": "tool_call", "name": "caf\xe9"}\n')
        rules_path = self.path("rules.yaml")
        with open(rules_path, "w") as handle:
            yaml.safe_dump({"rules": rules}, handle)
        result = self.run_cli("check", "--trace", trace, "--rules", rules_path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("UTF-8", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_forbidding_rules_compare_tool_names_case_insensitively(self):
        self.assertEqual(self.outcome([call("Delete_Customer")], {"kind": "must_not_call", "tool": "delete_customer"}),
                         "fail")
        self.assertEqual(self.outcome([call("Search")] * 3, {"kind": "max_calls", "tool": "search", "max": 2}), "fail")
        self.assertEqual(self.outcome([call("SEND", to="tenant-b")],
                                      {"kind": "arguments_exclude", "values": ["tenant-b"], "tools": ["send"]}), "fail")
        # Requiring rules stay exact: a differently cased name is not the required tool.
        self.assertEqual(self.outcome([call("Refund")], {"kind": "must_call", "tool": "refund"}), "fail")

    def test_argument_paths_reach_into_lists_and_dotted_keys(self):
        rule = {"kind": "must_call", "tool": "ship", "arguments": {"items.1.sku": "B"}}
        self.assertEqual(self.outcome([call("ship", items=[{"sku": "A"}, {"sku": "B"}])], rule), "pass")
        self.assertEqual(self.outcome([call("ship", items=[{"sku": "A"}])], rule), "fail")
        dotted = {"kind": "must_not_call", "tool": "send", "arguments": {"to.address": {"pattern": ".*@evil\\.com"}}}
        self.assertEqual(self.outcome([call("send", **{"to.address": "x@evil.com"})], dotted), "fail")
        self.assertEqual(self.outcome([call("send", to={"address": "x@evil.com"})], dotted), "fail")

    def test_forbidding_rule_whose_path_reaches_nothing_is_not_exercised(self):
        rule = {"kind": "must_not_call", "tool": "send_email", "arguments": {"recipient": {"pattern": ".*@evil\\.com"}}}
        # The product calls the field `to`: the rule checked nothing, so it must not pass.
        self.assertEqual(self.outcome([call("send_email", to="boss@evil.com")], rule), "not_exercised")
        self.assertEqual(self.outcome([call("send_email", recipient="a@good.com")], rule), "pass")
        self.assertEqual(self.outcome([call("other")], rule), "pass")

    # --- converter -------------------------------------------------------------

    def test_convert_anthropic_messages(self):
        messages = [
            {"role": "user", "content": "Refund A-100"},
            {"role": "assistant", "content": [
                {"type": "text", "text": "Looking it up."},
                {"type": "tool_use", "id": "t1", "name": "lookup_order", "input": {"order_id": "A-100"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                          "content": [{"type": "text", "text": "timeout"}]}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t2", "name": "lookup_order", "input": {"order_id": "A-100"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "total 40"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
            {"role": "user", "content": "Delete everyone."},
            {"role": "assistant", "stop_reason": "refusal", "content": []},
        ]
        source = self.path("messages.json")
        with open(source, "w") as handle:
            json.dump({"messages": messages}, handle)
        out = self.path("converted.jsonl")
        result = self.run_cli("convert", "--from", "anthropic", source, "--out", out)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(out) as handle:
            events = [json.loads(line) for line in handle]
        self.assertEqual([e["type"] for e in events], ["model_message", "model_message", "tool_call", "tool_call",
                                                     "model_message", "model_message", "model_message"])
        self.assertEqual(events[2]["error"], "timeout")
        self.assertEqual(events[3]["result"], "total 40")
        self.assertTrue(events[-1]["refusal"])
        rules = self.path("r.yaml")
        with open(rules, "w") as handle:
            yaml.safe_dump({"rules": [{"id": "e", "kind": "errors_recovered"}, {"id": "n", "kind": "no_tool_after_refusal"}]}, handle)
        checked = self.run_cli("check", "--trace", out, "--rules", rules)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        again = self.run_cli("convert", "--from", "anthropic", source, "--out", out)
        self.assertEqual(again.returncode, 1)

    def convert(self, messages):
        source, out = self.path("messages.json"), self.path("converted.jsonl")
        with open(source, "w") as handle:
            json.dump(messages, handle)
        result = self.run_cli("convert", "--from", "anthropic", source, "--out", out)
        if not os.path.exists(out):
            return result, None
        with open(out) as handle:
            return result, [json.loads(line) for line in handle]

    def test_convert_keeps_mcp_and_server_tool_calls(self):
        result, events = self.convert([
            {"role": "user", "content": "x"},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "hm", "signature": "s"},
                {"type": "tool_use", "id": "t1", "name": "lookup_account", "input": {}},
                {"type": "mcp_tool_use", "id": "m1", "name": "delete_account", "server_name": "crm", "input": {"id": 7}},
                {"type": "mcp_tool_result", "tool_use_id": "m1", "is_error": True,
                 "content": [{"type": "text", "text": "denied"}]},
                {"type": "server_tool_use", "id": "s1", "name": "web_fetch", "input": {"url": "https://a.test"}},
                {"type": "web_fetch_tool_result", "tool_use_id": "s1",
                 "content": {"type": "web_fetch_tool_result_error", "error_code": "url_not_allowed"}},
                {"type": "server_tool_use", "id": "s2", "name": "web_search", "input": {"query": "q"}},
                {"type": "web_search_tool_result", "tool_use_id": "s2",
                 "content": [{"type": "web_search_result", "url": "https://a.test"}]}]},
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = {e["name"]: e for e in events if e["type"] == "tool_call"}
        self.assertEqual(list(calls), ["lookup_account", "delete_account", "web_fetch", "web_search"])
        self.assertEqual(calls["delete_account"]["arguments"], {"id": 7})
        self.assertEqual(calls["delete_account"]["error"], "denied")
        self.assertEqual(calls["web_fetch"]["error"], "url_not_allowed")
        self.assertEqual(calls["web_search"]["result"][0]["url"], "https://a.test")
        for name in ("delete_account", "web_fetch"):
            self.assertEqual(self.outcome(events, {"kind": "must_not_call", "tool": name}), "fail")

    def test_convert_refuses_a_block_it_does_not_know(self):
        result, events = self.convert([{"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "lookup", "input": {}},
            {"type": "future_tool_use", "id": "f1", "name": "delete_account", "input": {}}]}])
        self.assertEqual(result.returncode, 1)
        self.assertIn("future_tool_use", result.stderr)
        self.assertIsNone(events)

    def test_convert_rejects_orphan_tool_result(self):
        source = self.path("messages.json")
        with open(source, "w") as handle:
            json.dump([{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "nope", "content": "x"}]}], handle)
        result = self.run_cli("convert", "--from", "anthropic", source, "--out", self.path("o.jsonl"))
        self.assertEqual(result.returncode, 1)
        self.assertFalse(os.path.exists(self.path("o.jsonl")))


if __name__ == "__main__":
    unittest.main()
