"""Tests for the fresh-session review records in the ct-check.py readiness gate."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import test_ct_check  # noqa: E402  (its fixture builds a registry that is READY)
from ct_core import digest, identity, review_record_hash  # noqa: E402

BASE = test_ct_check.BASE
REVIEW = os.path.join(ROOT, "scripts", "ct-review.py")
NOTICE = "no current independent review on record"
# A READY under --require-review says who reviewed, as the reviewer stated it.
REVIEWED = "READY (reviewed by fixture harness / fixture model (self-reported))"


def finding(fid="R1", severity="high", state="open", by=None, reason=None):
    history = [{"state": "open", "at": "2026-01-01T00:00:00Z"}]
    if state == "accepted":
        history.append({"state": "accepted", "at": "2026-01-02T00:00:00Z", "by": by, "reason": reason})
    elif state == "resolved":
        history.append({"state": "resolved", "at": "2026-01-02T00:00:00Z", "change": "added a check"})
    return {"id": fid, "target": "F1", "kind": "unsupported_pass", "statement": "The pass has no observation.",
            "severity": severity, "state": state, "history": history}


LAUNCHED = {"command": "fixture-reviewer", "started_at": "2026-01-01T00:00:00Z", "ended_at": "2026-01-01T00:01:00Z",
            "cost_usd": 0, "max_cost_usd": 1, "timeout_seconds": 60, "output": {}}
EXAMINED = [{"flow": "F1", "captures": []}]


def launched_by_adapter(root, packet, data):
    """Record `data` (a findings object) the way `ct-review.py launch` does: through a reviewer command."""
    answer = root / ".clickthrough/runs/r1/answer.json"
    answer.write_text(json.dumps({"cost_usd": 0, **data}))
    adapter = root / ".clickthrough/runs/r1/adapter.py"
    adapter.write_text(f"import sys\nsys.stdin.read()\nprint(open({str(answer)!r}).read())\n")
    return subprocess.run([sys.executable, REVIEW, "--project", str(root), "launch", "--packet", str(packet),
                           "--reviewer", f"{sys.executable} {adapter}", "--timeout", "60", "--max-cost-usd", "1"],
                          capture_output=True, text=True)


def write_review(root, findings=(), kind="evidence", product=None, registry=None, run="r1", review_id=None,
                 adapter=LAUNCHED, examined=EXAMINED):
    """A review record shaped and sealed the way ct-review.py stores one: by default as `launch` records it
    (a reviewer command, and a list of what it examined); adapter=None is one recorded by hand."""
    review_id = review_id or f"{kind}-20260101T000000Z-0000000{len(list((root / '.clickthrough/runs').rglob('reviews/*.json')))}"
    record = {"version": 2, "review_id": review_id, "kind": kind, "run_id": run, "recorded_at": "2026-01-01T00:00:00Z",
              "packet": {"path": f".clickthrough/runs/{run}/review/{kind}", "sha256": "0" * 64,
                         "created_at": "2026-01-01T00:00:00Z", "product": product or identity(root),
                         "registry_sha256": registry or digest(root / ".clickthrough/flows.yaml")},
              "reviewer": {"harness": "fixture harness", "model": "fixture model", "fresh_session": True,
                           "self_reported": True},
              "adapter": adapter, "independence": "self-reported", "examined": list(examined),
              "findings": list(findings)}
    record["record_sha256"] = review_record_hash(record)
    path = root / ".clickthrough/runs" / run / "reviews" / (review_id + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2))
    return path


class ReviewGateTest(unittest.TestCase):
    run_check = test_ct_check.CheckTest.run_check
    verdict = test_ct_check.CheckTest.verdict

    def check_json(self, mutate=None, extra=()):
        code, out = self.run_check(BASE, mutate=mutate, extra_args=["--json", "--require-ready", *extra])
        return code, json.loads(out)

    def test_no_review_keeps_ready_but_says_so(self):
        code, out = self.run_check(BASE, extra_args=["--require-ready"])
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertIn("Independent review: " + NOTICE, out)
        code, result = self.check_json()
        self.assertEqual((code, result["verdict"]), (0, "READY"))
        self.assertEqual(result["reviews"]["status"], "none")
        self.assertFalse(result["reviews"]["required"])
        self.assertIn(NOTICE, result["reviews"]["notice"])
        self.assertIn("cannot prove", result["reviews"]["limit"])
        self.assertTrue(any(NOTICE in w for w in result["warnings"]))

    def test_require_review_blocks_without_a_review(self):
        code, out = self.run_check(BASE, extra_args=["--require-ready", "--require-review"])
        self.assertEqual(code, 2, out)
        self.assertIn(NOTICE, self.verdict(out))
        self.assertIn("CANNOT TELL", self.verdict(out))

    def test_require_review_needs_evaluate_stage(self):
        code, out = self.run_check(BASE, stage="flows", extra_args=["--require-review"])
        self.assertEqual(code, 2, out)
        self.assertIn("--require-review requires --stage evaluate", out)

    def test_current_review_without_findings_satisfies_require_review(self):
        code, result = self.check_json(lambda r: write_review(r, review_id="evidence-ok"), ["--require-review"])
        self.assertEqual((code, result["verdict"]), (0, REVIEWED), result)
        self.assertEqual(result["reviews"]["status"], "current")
        self.assertEqual(result["reviews"]["current_evidence_reviews"], ["evidence-ok"])
        self.assertNotIn(NOTICE, result["reviews"]["notice"])
        record = result["reviews"]["records"][0]
        self.assertEqual(record["reviewer"], {"harness": "fixture harness", "model": "fixture model", "fresh_session": True})
        self.assertTrue(record["self_reported"])

    def test_open_high_or_critical_finding_blocks_ready(self):
        for severity in ("high", "critical", None):  # a missing severity is not read as minor
            def mutate(root, severity=severity):
                write_review(root, [finding("R1", severity)], review_id="evidence-a")
            code, out = self.run_check(BASE, mutate=mutate, extra_args=["--require-ready"])
            self.assertEqual(code, 2, out)
            self.assertEqual(self.verdict(out), "CANNOT TELL (independent review findings open: evidence-a:R1)")
            self.assertIn("Open review finding evidence-a:R1", out)
            code, result = self.check_json(mutate)
            self.assertEqual([f["finding"] for f in result["reviews"]["open_blocking"]], ["evidence-a:R1"])

    def test_open_finding_in_a_stale_review_still_blocks(self):
        stale = {"commit": "none", "product_sha256": "1" * 64}
        code, result = self.check_json(lambda r: write_review(r, [finding()], product=stale, review_id="evidence-old"))
        self.assertEqual(code, 2)
        self.assertIn("independent review findings open: evidence-old:R1", result["verdict"])

    def test_open_medium_finding_does_not_block(self):
        code, result = self.check_json(lambda r: write_review(r, [finding("R2", "medium")]))
        self.assertEqual((code, result["verdict"]), (0, "READY"), result)
        self.assertEqual([f["severity"] for f in result["reviews"]["open_other"]], ["medium"])
        self.assertEqual(result["reviews"]["open_blocking"], [])

    def test_accepted_and_resolved_findings_do_not_block_and_accepted_ones_are_reported(self):
        def mutate(root):
            write_review(root, [finding("R1", "critical", "accepted", by="product owner", reason="billing ships later"),
                                finding("R2", "high", "resolved")], review_id="evidence-b")
        code, result = self.check_json(mutate, ["--require-review"])
        self.assertEqual((code, result["verdict"]), (0, REVIEWED), result)
        self.assertEqual(result["reviews"]["accepted"][0]["finding"], "evidence-b:R1")
        self.assertEqual(result["reviews"]["accepted"][0]["accepted_by"], "product owner")
        self.assertEqual(result["reviews"]["accepted"][0]["reason"], "billing ships later")
        self.assertEqual(result["reviews"]["records"][0]["findings"], {"accepted": 1, "resolved": 1})
        code, out = self.run_check(BASE, mutate=mutate)
        self.assertIn("evidence-b:R1 (critical) accepted by product owner: billing ships later", out)

    def test_tampered_record_is_an_error(self):
        def mutate(root):
            path = write_review(root, [finding("R1", "high")], review_id="evidence-t")
            record = json.loads(path.read_text())
            record["findings"][0]["state"] = "resolved"  # hand edit that would hide the finding
            record["findings"][0]["history"].append({"state": "resolved", "at": "x", "change": "nothing"})
            path.write_text(json.dumps(record))
        code, result = self.check_json(mutate)
        self.assertEqual(code, 1)
        self.assertEqual(result["verdict"], "CANNOT TELL (fix the errors above first)")
        self.assertTrue(any("evidence-t.json is invalid or tampered" in e for e in result["errors"]), result["errors"])
        self.assertEqual(result["reviews"]["invalid"][0]["problem"], "edited outside ct-review since it was recorded")
        self.assertEqual(result["reviews"]["records"], [])

    def test_malformed_or_unreadable_record_is_an_error(self):
        for body in ('{"review_id": "x", "findings": "none"}', "not json"):
            def mutate(root, body=body):
                path = root / ".clickthrough/runs/r1/reviews/bad.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body)
            code, result = self.check_json(mutate)
            self.assertEqual(code, 1, result)
            self.assertTrue(any("bad.json is invalid or tampered" in e for e in result["errors"]))

    def test_review_of_an_older_product_is_stale(self):
        old = {"commit": "none", "product_sha256": "1" * 64}
        mutate = lambda r: write_review(r, product=old, review_id="evidence-old")  # noqa: E731
        code, result = self.check_json(mutate)
        self.assertEqual((code, result["verdict"]), (0, "READY"))
        self.assertEqual(result["reviews"]["status"], "stale")
        self.assertFalse(result["reviews"]["records"][0]["product_current"])
        self.assertIn("older product", result["reviews"]["notice"])
        self.assertIn(NOTICE, result["reviews"]["notice"])
        code, result = self.check_json(mutate, ["--require-review"])
        self.assertEqual(code, 2)
        self.assertIn(NOTICE, result["verdict"])

    def test_review_of_an_older_flows_yaml_is_stale(self):
        code, result = self.check_json(lambda r: write_review(r, registry="2" * 64), ["--require-review"])
        self.assertEqual(code, 2)
        self.assertEqual(result["reviews"]["status"], "stale")
        self.assertTrue(result["reviews"]["records"][0]["product_current"])
        self.assertFalse(result["reviews"]["records"][0]["registry_current"])

    def test_plan_review_is_not_an_evidence_review(self):
        code, result = self.check_json(lambda r: write_review(r, kind="plan"), ["--require-review"])
        self.assertEqual(code, 2)
        self.assertEqual(result["reviews"]["status"], "none")

    def test_reviews_of_the_current_run_are_read(self):
        def mutate(root):
            (root / ".clickthrough/runs/r2").mkdir(parents=True)
            (root / ".clickthrough/runs/CURRENT").write_text("r2\n")
            write_review(root, [finding()], run="r2", review_id="evidence-r2")
        code, result = self.check_json(mutate)
        self.assertEqual(result["reviews"]["runs"], ["r1", "r2"])
        self.assertIn("evidence-r2:R1", result["verdict"])

    def test_open_finding_in_an_earlier_run_blocks_after_a_new_run(self):
        """A new run that reruns every flow does not close a finding recorded in an older run."""
        def mutate(root):
            write_review(root, [finding("R1", "critical")], run="r0", review_id="evidence-r0")
            (root / ".clickthrough/runs/CURRENT").write_text("r1\n")  # every flow's last_run is r1
        code, result = self.check_json(mutate)
        self.assertEqual(code, 2, result)
        self.assertIn("independent review findings open: evidence-r0:R1", result["verdict"])
        self.assertEqual([f["finding"] for f in result["reviews"]["open_blocking"]], ["evidence-r0:R1"])
        self.assertIn("r0", result["reviews"]["runs"])

    def test_tampered_record_in_an_earlier_run_is_an_error(self):
        def mutate(root):
            path = write_review(root, [finding("R1", "high")], run="r0", review_id="evidence-old-t")
            record = json.loads(path.read_text())
            record["findings"][0]["severity"] = "low"
            path.write_text(json.dumps(record))
        code, result = self.check_json(mutate)
        self.assertEqual(code, 1, result)
        self.assertTrue(any("r0/reviews/evidence-old-t.json is invalid or tampered" in e for e in result["errors"]))

    def test_resolved_or_accepted_finding_in_an_earlier_run_does_not_block(self):
        def mutate(root):
            write_review(root, [finding("R1", "critical", "accepted", by="product owner", reason="ships later"),
                                finding("R2", "high", "resolved")], run="r0", review_id="evidence-r0")
        code, result = self.check_json(mutate)
        self.assertEqual((code, result["verdict"]), (0, "READY"), result)

    def test_end_to_end_with_ct_review(self):
        """A review recorded and accepted with ct-review.py itself reaches the gate."""
        def review(root, *args):
            out = subprocess.run([sys.executable, REVIEW, "--project", str(root), *args], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            return out.stdout

        seen = {}

        def mutate(root):
            packet = root / ".clickthrough/runs/r1/review/evidence"
            review(root, "packet", "--kind", "evidence", "--run-id", "r1", "--out", str(packet))
            manifest = json.loads((packet / "manifest.json").read_text())
            out = launched_by_adapter(root, packet, {
                "harness": "fixture harness", "model": "fixture model", "fresh_session": True,
                "packet_sha256": manifest["packet_sha256"], "examined": EXAMINED,
                "findings": [{"id": "R1", "target": "F1", "kind": "unsupported_pass",
                              "statement": "No observation of the saved row.", "severity": "high"}]})
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            seen["review_id"] = next((root / ".clickthrough/runs/r1/reviews").glob("*.json")).stem
            out = subprocess.run([sys.executable, test_ct_check.CHECK, "--json", "--require-ready", "--require-review"],
                                 cwd=root, capture_output=True, text=True)
            seen["open"] = (out.returncode, json.loads(out.stdout))
            review(root, "accept", "--run-id", "r1", "--finding", seen["review_id"] + ":R1",
                   "--by", "release owner", "--reason", "covered by a manual check")

        code, result = self.check_json(mutate, ["--require-review"])
        open_code, open_result = seen["open"]
        self.assertEqual(open_code, 2, open_result)
        self.assertEqual(open_result["verdict"], f"CANNOT TELL (independent review findings open: {seen['review_id']}:R1)")
        self.assertEqual(open_result["reviews"]["status"], "current")
        self.assertEqual((code, result["verdict"]), (0, REVIEWED), result)
        self.assertEqual(result["reviews"]["accepted"][0]["accepted_by"], "release owner")


class WalkedPassReviewTest(unittest.TestCase):
    """An evidence review counts for an agent-reported pass only if its packet showed the captures."""
    run_check = test_ct_check.CheckTest.run_check

    @staticmethod
    def walk(root):
        """Turn F1's receipt into an agent walk resting on one screenshot. flows.yaml does not change."""
        def change(r):
            r["evidence_source"] = "agent_reported"
            r["steps"] = [{"do": "open home"}]
            for key in ("command", "exit_code", "test_file", "test_sha256"):
                r.pop(key, None)
            shot = root / ".clickthrough/runs/r1/walk/home.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"home page" * 4)
            r["artifacts"].append({"path": ".clickthrough/runs/r1/walk/home.png", "sha256": digest(shot)})
        test_ct_check.edit_receipt(root, "F1", change)
        return digest(root / ".clickthrough/runs/r1/walk/home.png")

    def review(self, root, findings=(), examined=None, name="evidence"):
        packet = root / ".clickthrough/runs/r1/review" / name
        out = subprocess.run([sys.executable, REVIEW, "--project", str(root), "packet", "--kind", "evidence",
                              "--run-id", "r1", "--out", str(packet)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        manifest = json.loads((packet / "manifest.json").read_text())
        data = {"harness": "fixture harness", "model": "fixture model", "fresh_session": True,
                "packet_sha256": manifest["packet_sha256"], "findings": list(findings)}
        if examined is not None:
            data["examined"] = examined
        out = launched_by_adapter(root, packet, data)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        return packet, manifest

    def gate(self, mutate, *flags):
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--json", "--require-ready", *flags))
        return code, json.loads(out)

    def test_an_evidence_packet_copies_the_captures_of_walked_passes(self):
        seen = {}

        def mutate(root):
            sha = self.walk(root)
            packet, manifest = self.review(root, examined=[{"flow": "F1", "captures": [sha]}])
            seen.update(sha=sha, manifest=manifest, copied=(packet / "artifacts/.clickthrough/runs/r1/walk/home.png").is_file(),
                        text=(packet / "REVIEW.md").read_text())
        code, result = self.gate(mutate, "--require-review", "--accept-agent-reported")
        walked = seen["manifest"]["agent_reported_passes"]
        self.assertEqual([(w["flow"], w["copied"]) for w in walked], [("F1", True)])
        self.assertEqual([c["sha256"] for c in walked[0]["captures"]], [seen["sha"]])
        self.assertTrue(seen["copied"], "the PNG is in the packet without --include-binaries")
        self.assertIn("does each capture show what the assertion naming it says was observed", seen["text"])
        self.assertEqual(code, 0, result)
        self.assertEqual(result["reviews"]["agent_reported_seen"], ["F1"])
        self.assertEqual(result["reviews"]["agent_reported_unseen"], [])
        self.assertTrue(result["verdict"].startswith("READY (1 of 1 passes agent-reported"), result["verdict"])
        self.assertTrue(result["verdict"].endswith("; reviewed by fixture harness / fixture model (self-reported))"),
                        result["verdict"])

    def test_a_review_with_no_findings_must_list_what_it_examined(self):
        def mutate(root):
            self.walk(root)
            self.review(root)
        code, result = self.gate(mutate, "--require-review", "--accept-agent-reported")
        self.assertEqual(code, 2, result)
        self.assertEqual(result["reviews"]["status"], "unexamined")
        self.assertIn("does not list in `examined` the captures it opened of the agent-reported passes F1",
                      result["verdict"])

    def test_a_review_with_findings_must_still_list_the_captures_its_packet_held(self):
        def mutate(root):
            self.walk(root)
            self.review(root, findings=[{"id": "R1", "target": "F1", "kind": "other", "statement": "naming",
                                         "severity": "low"}])
        code, result = self.gate(mutate, "--require-review", "--accept-agent-reported")
        self.assertEqual(code, 2, result)
        self.assertEqual(result["reviews"]["status"], "unexamined")

    def test_a_sealed_record_with_a_malformed_examined_entry_is_invalid_not_a_crash(self):
        def mutate(root):
            sha = self.walk(root)
            self.review(root, examined=[{"flow": "F1", "captures": [sha]}])
            path = next((root / ".clickthrough/runs/r1/reviews").glob("*.json"))
            record = json.loads(path.read_text())
            record["examined"] = [{"flow": ["F1"], "captures": [sha]}]
            record["agent_reported_passes"] = [{"flow": {"x": 1}, "copied": True, "captures": [sha]}]
            record["record_sha256"] = review_record_hash(record)
            path.write_text(json.dumps(record))
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--json", "--require-ready", "--require-review",
                                                                    "--accept-agent-reported"))
        self.assertNotIn("Traceback", out)
        result = json.loads(out)
        self.assertNotEqual(result["verdict"].split(" ")[0], "READY")

    def test_a_walk_the_reviewed_packet_did_not_show_is_unseen(self):
        def mutate(root):
            # The review is current (same product and flows.yaml) but was built before the walk's capture existed.
            self.review(root, findings=[{"id": "R1", "target": "F1", "kind": "other", "statement": "naming",
                                         "severity": "low"}], examined=EXAMINED)
            self.walk(root)
        code, result = self.gate(mutate, "--require-review", "--accept-agent-reported")
        self.assertEqual(code, 2, result)
        self.assertEqual(result["reviews"]["status"], "current")
        self.assertEqual(result["reviews"]["agent_reported_unseen"], ["F1"])
        self.assertEqual(result["verdict"], "CANNOT TELL (agent-reported passes whose captures no current evidence "
                                            "review saw: F1; build a new evidence packet and review it)")
        code, result = self.gate(mutate, "--accept-agent-reported")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["verdict"], "READY (1 of 1 passes agent-reported, not executed by a test; accepted with "
                                            "--accept-agent-reported; the current evidence review did not see the "
                                            "captures of F1)")


class RequireReviewSourceTest(unittest.TestCase):
    """--require-review counts a review that `ct-review.py launch` recorded and that lists what it examined."""
    run_check = test_ct_check.CheckTest.run_check

    def gate(self, mutate, *flags):
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--json", "--require-ready", "--require-review", *flags))
        return code, json.loads(out)

    def test_a_review_recorded_by_hand_needs_an_explicit_accept(self):
        hand = lambda root: write_review(root, review_id="evidence-hand", adapter=None)  # noqa: E731
        code, result = self.gate(hand)
        self.assertEqual(code, 2, result)
        self.assertEqual(result["verdict"], "CANNOT TELL (no current evidence review that --require-review accepts: "
                                            "evidence-hand was recorded by hand (ct-review.py record), not by "
                                            "ct-review.py launch running a reviewer command; accept it with "
                                            "--accept-self-reported-review)")
        self.assertEqual(result["reviews"]["required_review_ids"], [])
        code, result = self.gate(hand, "--accept-self-reported-review")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["verdict"], "READY (reviewed by fixture harness / fixture model (self-reported); a "
                                            "review recorded by hand, accepted with --accept-self-reported-review)")

    def test_the_skills_and_guide_say_which_reviews_require_review_counts(self):
        # An agent follows these texts; a hand-recorded review followed to the letter must not look sufficient.
        for name in ("skills/ct-evaluate/SKILL.md", "skills/ct-ready-check/SKILL.md", "skills/ct-run/SKILL.md",
                     "templates/guide.md", "docs/runner.md"):
            with self.subTest(name=name), open(os.path.join(ROOT, name), encoding="utf-8") as handle:
                self.assertIn("--accept-self-reported-review", handle.read())

    def test_a_review_that_lists_nothing_examined_never_counts(self):
        for adapter, flags in ((LAUNCHED, ()), (None, ("--accept-self-reported-review",))):
            with self.subTest(launched=bool(adapter)):
                code, result = self.gate(lambda root: write_review(root, review_id="evidence-empty", adapter=adapter,
                                                                   examined=()), *flags)
                self.assertEqual(code, 2, result)
                # The verdict says how to get a review that counts, not only why this one does not.
                self.assertIn("evidence-empty lists nothing in `examined`; review again and list each flow checked in "
                              "`examined` (with `captures: []` when only its JSON files were read)", result["verdict"])

    def test_a_review_run_through_ct_review_launch_counts(self):
        def mutate(root):
            packet = root / ".clickthrough/runs/r1/review/evidence"
            out = subprocess.run([sys.executable, REVIEW, "--project", str(root), "packet", "--kind", "evidence",
                                  "--run-id", "r1", "--out", str(packet)], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("List in `examined` every flow whose evidence you checked", (packet / "REVIEW.md").read_text())
            manifest = json.loads((packet / "manifest.json").read_text())
            out = launched_by_adapter(root, packet, {"harness": "fixture harness", "model": "fixture model",
                                                     "fresh_session": True, "packet_sha256": manifest["packet_sha256"],
                                                     "examined": EXAMINED, "findings": []})
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, result = self.gate(mutate)
        self.assertEqual((code, result["verdict"]), (0, REVIEWED), result)


if __name__ == "__main__":
    unittest.main()
