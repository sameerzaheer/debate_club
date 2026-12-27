"""Tests for subagents with fake claude, codex and grok commands, so they cost nothing.

Run with: .venv/bin/python -m unittest
"""
import json
import re
import sys
import threading
import time
import unittest
from unittest import mock

import streamlit as st
from streamlit.testing.v1 import AppTest

import debate
import orchestrator
from debate import FINAL_SCHEMA, DebateError, PauseRun, cli_error, parse_reply
from orchestrator import Run, RunSettings, argument_number, fill, opener_for
from test_debate import MEET, PRINT_REPLY, FakeCliTest, wait_until

# Behaves like the real CLIs, but answers from the prompt. Files next to it change what it does:
# moderator.json holds the arguments to open after each reply, fail/limit/hang hold a text that makes
# every call with that text in its prompt fail, hit a usage limit or never finish.
FAKE_CLI = f"#!{sys.executable} -IS" + '''
import json, os, sys, time, uuid
name, folder = os.path.basename(sys.argv[0]), os.path.dirname(sys.argv[0])
if sys.argv[1:] == ["login", "status"]:
    open(folder + "/logins", "a").write("x")
    sys.exit(print("Logged in using ChatGPT"))
if sys.argv[1:] == ["whoami", "--format", "json"]:
    sys.exit(print(json.dumps({"status": "authenticated"})))
if sys.argv[1:] == ["debug", "models"]:
    sys.exit(print(json.dumps({"models": [{"slug": "good", "visibility": "list"}]})))
prompt = sys.stdin.read()
schemas = [line for line in prompt.splitlines() if line.startswith('{"type": "object"')]
assert len(schemas) == 1, "every prompt must show its exact schema once"
schema = json.loads(schemas[0])
if name != "grok":
    flag = "--json-schema" if name == "claude" else "--output-schema"
    value = sys.argv[sys.argv.index(flag) + 1]
    assert schema == json.loads(value if name == "claude" else open(value).read())
os.makedirs(folder + "/prompts", exist_ok=True)
with open(f"{folder}/prompts/{time.time_ns()}-{name}-{uuid.uuid4().hex}", "w") as f:
    f.write(prompt)

def triggered(kind):
    path = f"{folder}/{kind}"
    return os.path.exists(path) and open(path).read() in prompt

''' + MEET + '''
if triggered("hang"):
    time.sleep(60)
if triggered("limit"):
    print(json.dumps({"result": "You've hit your usage limit"}))
    sys.exit(1)
if triggered("fail"):
    print(json.dumps({"result": "something broke"}))
    sys.exit(1)

reply = {"summary": name + " summary", "full_response": name + " full"}
if prompt.startswith("Conduct the closing review"):
    path = folder + "/closing.json"
    reply = {"checks": json.load(open(path)) if os.path.exists(path) else []}
elif "Summarize each disputed argument" in prompt:
    reply = {number: {"agreement": "none", "disagreement": "Different prices for " + number,
                      "resolution": "Get comparable quotes.",
                      "comparison": "| Basis | Total |\\n|---|---|\\n| Drone | $5 |"}
             for number in schema["required"]}
elif "You are the moderator" in prompt:
    plan = json.load(open(folder + "/moderator.json"))
    done = folder + "/moderated"
    number = len(open(done).read()) if os.path.exists(done) else 0
    open(done, "a").write("x")
    items = plan[number] if number < len(plan) else []
    blank = {"claim_details": "none", "context": "Some context", "raised_by": "both", "source": "argument", "reopens": "none",
             "new_evidence": "none", "evidence_from": ["none"], "covers": ["none"]}
    reply = {"open": [{**blank, **item} for item in items],
             "already_on_board": []}
    if os.path.exists(folder + "/same.json"):
        reply["already_on_board"] = json.load(open(folder + "/same.json"))
elif "debating ONE argument" in prompt:
    if "status" in schema["properties"]:
        status = "weak_argument" if "FALSE" in prompt else "strong_argument"
        if "UNCERTAIN" in prompt:
            status = "unclear"
        if "SPLIT" in prompt and name == "codex":
            status = "moderate_argument"
        # The verdicts differ at first and match after reply 4. All other threads end after the openings.
        if "MOVES" in prompt and "THREAD SO FAR" not in prompt and name == "codex":
            status = "weak_argument"
        reply.update(status=status)
    if "suggested_argument" in schema["properties"]:
        reply.update(suggested_argument="suggested by " + name,
                     suggested_evidence="thread evidence from " + name)
elif "Write your own final" in prompt:
    number = schema["properties"]["rests_on"]["items"]["properties"]["argument_id"]["enum"][0]
    speaker = schema["properties"]["positions"]["items"]["properties"]["speaker"]["enum"][0]
    reply = {"verdict": name + " verdict", "answer": name + " says yes.", "confidence": "medium", "full_response": "why",
             "rests_on": [{"argument_id": number, "argument": "a | b", "meaning": "it decides"},
                          {"argument_id": "not debated", "argument": "new", "meaning": "unclear"}],
             "disagreements": [], "still_unknown": [{"unknown": "u", "cheapest_way_to_find_out": "ask"}],
             "would_change_the_answer": ["a law"], "position_change": "position changed modestly",
             "positions": [{"speaker": speaker, "opening": "no", "final": "yes", "changed_by": "001"}],
             "position_change_reason": "because"}
else:
    if "significant_disagreements" in schema["properties"]:
        reply["significant_disagreements"] = [] if os.path.exists(folder + "/agree") else [
            {"their_position": "their view", "my_position": name + " view", "evidence": "both sides"}]
    reply.update(verdict=name + " verdict", context=name + " context", missing="nobody said this", reopen=[],
                 missing_evidence="none",
                 arguments=[{"argument": f"{name} argument {i}", "claim_details": f"{name} nuance {i}", "if_wrong": "SECRET-IF-WRONG",
                             "evidence": f"5 {{x}} * 2 = 10\\n\\nhttps://example.com/{name}/{i}"} for i in range(9)])
    if os.path.exists(folder + "/reopen.json"):
        reply["reopen"] = json.load(open(folder + "/reopen.json"))
if "source_checks" in schema["properties"]:
    reply["source_checks"] = []
    if "debating ONE argument" in prompt and os.path.exists(folder + "/checks.json"):
        reply["source_checks"] = json.load(open(folder + "/checks.json"))
        reply["full_response"] += " https://example.com/report"
assert set(reply) == set(schema["required"]), (set(reply), schema["required"])
''' + PRINT_REPLY


def codex_output(reply):
    return json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                                                          "text": json.dumps(reply)}})


class RunTest(FakeCliTest):
    fake_cli = FAKE_CLI

    def setUp(self):
        super().setUp()
        # The fake masters always make 9 arguments. Most tests are about the few that the moderator opens,
        # so by default nothing is added to those. Tests about that call open_what_is_left_out().
        self.nothing_left_out = mock.patch.object(Run, "_left_out", return_value=[])
        self.nothing_left_out.start()
        self.addCleanup(mock.patch.stopall)

    def open_what_is_left_out(self):
        self.nothing_left_out.stop()

    def plan(self, *replies):
        """What the moderator opens after each reply. A string is short for an argument."""
        (self.folder / "moderator.json").write_text(json.dumps(
            [[{"argument": c} if isinstance(c, str) else c for c in arguments] for arguments in replies]))

    def prompts(self, text):
        """Every prompt with this text in it, oldest first."""
        files = sorted((self.folder / "prompts").iterdir())
        return [p for p in (f.read_text() for f in files) if text in p]

    def new_run(self, **settings):
        """Shorter than the defaults, unless a test asks for more."""
        return Run(RunSettings("Q?", **{"max_turns": 3, "thread_turns": 2} | settings))

    def statuses(self, run):
        return [c["status"] for c in run.arguments]

    # --- Order of play ---

    def test_full_run(self):
        self.plan(["A", "B is FALSE", "SPLIT"], ["D"])
        run = self.new_run()
        run.run()
        self.assertIsNone(run.error)
        self.assertEqual(run.status, "finished")
        self.assertEqual([r.speaker for r in run.master_replies],
                         ["Claude", "Codex"] * 3)
        self.assertEqual([r.speaker for r in run.moderator_replies], ["Claude"] * 4)
        self.assertEqual([r.speaker for r in run.final_replies], ["Claude", "Codex"])
        self.assertEqual(self.statuses(run), ["strong_argument", "weak_argument", "disputed", "strong_argument"])
        self.assertEqual(run.calls_used, 6 + 4 + (2 + 2 + 4 + 2) + 1 + 1 + 2)  # summary and review
        self.assertEqual((self.folder / "logins").read_text(), "x")  # checked once per run

        for path in ("state.json", "arguments.json", "master.md", "final.md", "arguments/001/debate.md",
                     "arguments/001/claude.md", "arguments/001/codex.md", "arguments/004/debate.md"):
            self.assertTrue((run.folder / path).exists(), path)
        self.assertFalse(list(run.folder.rglob(".*")))  # no temporary files left behind
        self.assertIn("**Verdict: weak_argument**", (run.folder / "arguments/002/debate.md").read_text())
        self.assertIn("Debate rating: position changed modestly", (run.folder / "final.md").read_text())
        state = json.loads((run.folder / "state.json").read_text())
        self.assertEqual((state["status"], state["calls_used"], state["moderated"]), ("finished", 24, 5))

    def test_both_masters_write_a_final_answer_without_seeing_the_other_one(self):
        self.plan(["A"])
        run = self.new_run(max_turns=2)
        run.run()
        claude, codex = [r.call.prompt for r in run.final_replies]
        self.assertTrue(claude.startswith("You are Claude. Your debate with Codex,"))
        self.assertTrue(codex.startswith("You are Codex. Your debate with Claude,"))
        for prompt in (claude, codex):
            self.assertIn("Answer the original question using the user's criteria", prompt)
            self.assertIn("only disputes that still matter to the answer", prompt)
            self.assertIn("[Reply 4 of 4, Codex]", prompt)
            self.assertIn("[001] strong_argument", prompt)
            self.assertNotIn("says yes", prompt)
        final = (run.folder / "final.md").read_text()
        self.assertLess(final.index("## Final answer: Claude"), final.index("claude says yes."))
        self.assertLess(final.index("claude says yes."), final.index("## Final answer: Codex"))
        self.assertLess(final.index("## Final answer: Codex"), final.index("codex says yes."))

    def test_continue_asks_only_for_the_final_answer_that_is_missing(self):
        self.plan([])
        (self.folder / "fail").write_text("You are Codex. Your debate with Claude")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIn("something broke", run.error)
        self.assertEqual((run.status, len(run.final_replies)), ("error", 1))
        self.assertFalse((run.folder / "final.md").exists())  # never with only one of the two
        (self.folder / "fail").unlink()
        run = Run.load(run.folder)
        run.run()
        self.assertEqual(run.status, "finished")
        self.assertEqual([r.speaker for r in run.final_replies], ["Claude", "Codex"])
        self.assertEqual(len(self.prompts("You are Claude. Your debate with Codex")), 1)

    def test_a_run_saved_when_one_ai_wrote_the_final_answer_can_be_opened(self):
        self.plan([])
        run = self.new_run(max_turns=2)
        run.run()
        path = run.folder / "state.json"
        for saved, speakers in ((None, []), (run.final_replies[1], ["Codex"])):
            state = json.loads(path.read_text())
            state.pop("final_replies", None)
            state["settings"]["final"] = "Codex"
            state["final_reply"] = saved and orchestrator.reply_to_json(saved)
            path.write_text(json.dumps(state))
            loaded = Run.load(run.folder)
            self.assertEqual([r.speaker for r in loaded.final_replies], speakers)
            loaded.run()
            self.assertEqual({r.speaker for r in loaded.final_replies}, {"Claude", "Codex"})

    def test_every_reply_waits_for_the_threads_and_gets_their_results(self):
        self.plan(["A"], ["B"])
        run = self.new_run(max_turns=2)
        run.run()
        first, second, third, last = [r.call.prompt for r in run.master_replies]
        for prompt in (first, second, third, last):
            self.assertIn("Before proposing a check, compare the plausible outcomes", prompt)
            self.assertIn("Use [] if none qualify", prompt)
            self.assertIn("omit this argument", prompt)
        for prompt in (first, second):  # the openings see neither each other nor the board
            self.assertIn("This is your opening answer", prompt)
            for hidden in ("SUBAGENT RESULTS:", "MASTER AGENT SO FAR", "claude full", "Argument: A",
                           "- significant_disagreements:", "conclusion is wrong"):
                self.assertNotIn(hidden, prompt)
            self.assertIn(f"do not open any saved debate in {self.folder}/debates", prompt)
        swapped = second.replace("Codex", "X").replace("Claude", "Codex").replace("X", "Claude")
        self.assertEqual(first.split("HOW SUBAGENTS WORK")[0],
                         swapped.split("HOW SUBAGENTS WORK")[0])
        self.assertIn("Make the strongest honest case that Codex's conclusion is wrong. Then say whether "
                      "that case succeeds.", third)
        self.assertIn("Make the strongest honest case that Claude's conclusion is wrong.", last)
        for prompt in (third, last):
            self.assertIn("Reassess the whole question", prompt)
            self.assertIn("use the shared facts and move on", prompt)
            self.assertIn("[Reply 1 of 4, Claude]\n**Verdict:** claude verdict\n\nclaude full", prompt)
            self.assertIn("[Reply 2 of 4, Codex]\n**Verdict:** codex verdict\n\ncodex full", prompt)
            self.assertIn("[001] strong_argument\nArgument: A", prompt)
            self.assertIn("Claude (strong_argument): claude summary", prompt)
            self.assertIn(f"Full thread: {run.folder}/arguments/001/debate.md", prompt)
        self.assertNotIn("Argument: B", third)
        self.assertIn("Argument: B", last)
        self.assertEqual(["This is your last reply" in p for p in (first, second, third, last)],
                         [False, False, True, True])
        self.assertEqual(["The moderator will check for unresolved issues" in p for p in (second, third, last)],
                         [False, False, True])
        self.assertIn("about 10 minute(s)", second)
        self.assertIn("about 3 minute(s)", third)

    def test_every_reply_starts_with_a_verdict(self):
        self.plan(["MOVES"])
        run = self.new_run(max_turns=2)
        run.run()
        for file, count in (("master.md", 4), ("final.md", 2), ("arguments/001/debate.md", 4)):
            replies = re.split(r"\n?## (?=Reply|Final answer:)", (run.folder / file).read_text())[1:]
            self.assertEqual(len(replies), count)
            for reply in replies:
                self.assertRegex(reply.split("\n\n")[2], r"^\*\*Verdict:(\*\* \w+ verdict| \w+\*\*)$")
        self.assertEqual(["your previous verdict" in r.call.prompt
                          for r in run.master_replies + run.final_replies], [False] * 2 + [True] * 4)
        del run.master_replies[0].data["verdict"]  # as in a run saved before this was added
        run._save()
        self.assertTrue(Run.load(run.folder)._master_transcript().startswith("[Reply 1 of 4, Claude]\n"))

    def test_opening_replies_are_written_at_the_same_time(self):
        for text in ("This is your opening answer", "This is your first reply"):  # masters, threads
            self.plan(["A"])
            (self.folder / "together").write_text(text)
            for file in self.folder.glob("here-*"):
                file.unlink()
            (self.folder / "moderated").unlink(missing_ok=True)
            run = self.new_run(max_turns=2)
            run.run()
            self.assertIsNone(run.error)
            self.assertEqual([r.speaker for r in run.master_replies], ["Claude", "Codex"] * 2)
            self.assertEqual(self.statuses(run), ["strong_argument"], run.arguments)
            self.assertEqual([v["speaker"] for v in run.arguments[0]["history"]], ["Claude", "Codex"])

    def test_moderator_gets_both_opening_replies_at_once(self):
        self.plan(["A"], ["B"])
        run = self.new_run(max_turns=2, arguments_per_master=2)
        run.run()
        self.assertEqual([r.title for r in run.moderator_replies],
                         ["Moderator, after replies 1 and 2", "Moderator, after reply 3"])
        first = run.moderator_replies[0].call.prompt
        parts = first.split("REPLY 1, BY Claude\n")[1].split("REPLY 2, BY Codex\n")
        for part, name, labels in ((parts[0], "claude", ("A1", "A2", "M1")),
                                   (parts[1], "codex", ("A3", "A4", "M2"))):
            self.assertTrue(part.startswith(f"Context: {name} context\n"))
            self.assertEqual(re.findall(r"^- \[(\w+)\]", part, re.M), list(labels))
        self.assertIn("need the same investigation", first)
        self.assertEqual([c["reply"] for c in run.arguments], [2, 3])

    def test_a_run_saved_when_the_moderator_got_the_openings_one_by_one_can_be_continued(self):
        self.plan(["B"], ["C"])
        (self.folder / "fail").write_text("You are the moderator")
        run = self.new_run(max_turns=2, arguments_per_master=1)
        run.run()
        self.assertIn("something broke", run.error)
        path = run.folder / "state.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "moderated": 1}))
        path = run.folder / "arguments.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "arguments": [
            {"id": "001", "argument": "A", "reply": 1, "raised_by": "Claude", "status": "open"}]}))
        (self.folder / "fail").unlink()
        run = Run.load(run.folder)
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual([(c["argument"], c["reply"], c["status"]) for c in run.arguments], [
            (name, reply, "strong_argument") for name, reply in (("A", 1), ("B", 2), ("C", 3))])
        self.assertNotIn("REPLY 1", run.moderator_replies[0].call.prompt)  # it had seen that one

    def test_a_run_saved_with_a_separate_limit_for_the_board_can_be_opened(self):
        run = self.new_run(arguments_per_master=3)
        run._save()
        path = run.folder / "state.json"
        state = json.loads(path.read_text())
        state["settings"]["new_arguments_per_reply"] = 7
        path.write_text(json.dumps(state))
        self.assertEqual(Run.load(run.folder).settings, run.settings)

    def test_an_early_second_reply_survives_a_restart(self):
        self.plan(["A"])
        (self.folder / "fail").write_text("You are Claude. You and Codex, another AI model, are working out")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIn("something broke", run.error)
        self.assertEqual((run.master_replies, run.early_reply.speaker), ([], "Codex"))
        (self.folder / "fail").unlink()
        run = Run.load(run.folder)
        run.run()
        self.assertTrue(run.finished)
        self.assertIsNone(run.early_reply)
        self.assertEqual([r.speaker for r in run.master_replies], ["Claude", "Codex"] * 2)
        self.assertEqual(len(self.prompts("This is your opening answer")), 3)  # Claude twice, Codex once

    def test_ends_when_neither_master_disagrees(self):
        self.plan(["A"], ["B"], ["C"])
        (self.folder / "agree").touch()
        run = self.new_run()
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual([r.disagreements for r in run.master_replies], [None, None, [], []])
        self.assertEqual([c["argument"] for c in run.arguments], ["A", "B"])
        self.assertIn("The masters agreed. The closing review found no new checks", run.board_note(4))
        self.assertEqual(Run.load(run.folder).board_note(4), run.board_note(4))

    def closing_checks(self, *claims):
        (self.folder / "closing.json").write_text(json.dumps([
            dict(argument=c, claim_details="Only on eligible sites", context="Ontario",
                 evidence="Check the product label") for c in claims]))

    def test_agreement_still_investigates_overlooked_issues_before_both_finals(self):
        self.plan(["A"], ["B"])
        (self.folder / "agree").touch()
        self.closing_checks("A", "UNCERTAIN product eligibility", "UNCERTAIN product eligibility")
        run = self.new_run()
        run.run()
        self.assertIsNone(run.error)
        self.assertEqual(len(run.master_replies), 4)
        self.assertEqual(self.statuses(run), ["strong_argument", "strong_argument", "unclear"])
        self.assertIn("nobody said this", run.closing_review.call.prompt)
        self.assertIn("suggested by claude", run.closing_review.call.prompt)
        self.assertIn("Check the product label", self.prompts("ARGUMENT:\nUNCERTAIN")[0])
        self.assertEqual(run.arguments[-1]["source"], "closing review")
        for final in run.final_replies:
            self.assertIn("[003] unclear\nArgument: UNCERTAIN product eligibility", final.call.prompt)
        self.assertIn("unclear · 2 replies", run.to_markdown())
        self.assertEqual(Run.load(run.folder).closing_review, run.closing_review)

    def test_closing_checks_resume_without_repeating_review(self):
        self.plan([])
        self.closing_checks("Eligibility")
        (self.folder / "limit").write_text("ARGUMENT:\nEligibility")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertEqual(self.statuses(run), ["open"])
        self.assertFalse(run.final_replies)
        (self.folder / "limit").unlink()
        loaded = Run.load(run.folder)
        loaded.run()
        self.assertTrue(loaded.finished, loaded.error)
        self.assertEqual(self.statuses(loaded), ["strong_argument"])
        self.assertEqual(len(self.prompts("Conduct the closing review")), 1)

    def test_closing_review_respects_removed_arguments_and_budget(self):
        self.plan(["Removed"])
        self.closing_checks("Removed", "No room")
        run = self.new_run(max_turns=1, auto_approve=False, max_arguments=2, max_calls=10)
        run.run()
        run.approve([{"argument": "Keep"}])
        run.run()
        self.assertTrue(run.finished, run.error)
        self.assertLessEqual(run.calls_used, 10)
        self.assertEqual([c["argument"] for c in run.arguments], ["Keep", "No room"])
        self.assertEqual(self.statuses(run), ["strong_argument", "not_debated"])
        for reply in run.final_replies:
            self.assertIn("Unchecked — No room", reply.summary)

    def test_checks_follow_the_claim_and_uncited_verification_is_rejected(self):
        self.plan(["MOVES"])
        checks = [
            dict(fact="2023 payment $1,916/ha", status="verified", url="none", basis="Prompt"),
            dict(fact="Forecast", status="verified", url="https://example.com/report", basis="Table 2"),
            dict(fact="Missing page", status="verified", url="https://example.com/report", basis="none"),
            dict(fact="Uncited price", status="verified", url="https://example.com/else", basis="Table 4"),
            dict(fact="Climber share 5%", status="assumed", url="none", basis="Scenario"),
            dict(fact="Annual spend", status="calculated", url="none", basis="Price × volume")]
        (self.folder / "checks.json").write_text(json.dumps(checks))
        run = self.new_run(max_turns=2)
        run.run()
        self.assertTrue(run.finished, run.error)
        result = run.arguments[0]["source_checks"]
        self.assertEqual([c["status"] for c in result],
                         ["unverified", "verified", "unverified", "unverified", "assumed", "calculated"])
        prompts = [self.prompts("THREAD SO FAR:")[0], run.master_replies[2].call.prompt,
                   run.moderator_replies[-1].call.prompt, run.closing_review.call.prompt,
                   *(r.call.prompt for r in run.final_replies)]
        for prompt in prompts:
            self.assertIn("unverified: 2023 payment $1,916/ha", prompt)
            self.assertIn("verified: Forecast — Table 2 https://example.com/report", prompt)
        for reply in run.final_replies:
            self.assertIn("Unverified — 2023 payment $1,916/ha", reply.summary)
            self.assertIn("Assumed — Climber share 5%", reply.summary)
        self.assertEqual(Run.load(run.folder).arguments[0]["source_checks"], result)

    def test_prose_cannot_relabel_an_unverified_price_without_new_evidence(self):
        payment = dict(fact="Hydro One 2023 payment $1,916/ha", status="unverified")
        forecast = dict(fact="Forecast $1,739/ha", status="verified")
        text = "Hydro One's sourced $1,916/ha and $1,739/ha (verified)."
        answer = dict(answer=text, verdict="Verified Hydro One 2023 payment $1,916/ha",
                      full_response="I have not verified $1,916/ha. The $1,916/ha (sourced) figure.")
        orchestrator.guard_source_labels(answer, [payment, forecast])
        self.assertEqual(answer["answer"], "Hydro One's unverified $1,916/ha and $1,739/ha (verified).")
        self.assertEqual(answer["verdict"], "unverified Hydro One 2023 payment $1,916/ha")
        self.assertIn("not verified $1,916/ha. The $1,916/ha (unverified)", answer["full_response"])
        updated = [payment, forecast, dict(payment, status="verified")]
        answer = dict(answer=text)
        orchestrator.guard_source_labels(answer, updated)
        self.assertEqual(answer["answer"], text)
        self.assertEqual(orchestrator.evidence_limits(updated), [])

    def test_moderator_that_opens_nothing_does_not_end_the_debate(self):
        self.plan([])
        run = self.new_run(max_turns=2)
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual((len(run.master_replies), run.calls_used), (4, 9))
        self.assertNotIn("SUBAGENT RESULTS:", run.final_replies[0].call.prompt)

    def test_says_after_each_reply_what_the_board_did(self):
        self.plan(["A", "B is FALSE", "C"], [])
        run = self.new_run(max_turns=2, max_arguments=4)
        run.run()
        self.assertEqual([run.board_note(turn) for turn in range(1, 5)], [
            "**Subagents:** the moderator gets the arguments of both opening replies together. See "
            "reply 2.",
            "**Subagents:** 3 argument(s) sent. Results: 2 strong argument, 1 weak argument.",
            "**Subagents:** nothing sent. Subagents already received every argument in this reply.",
            "**Subagents:** The masters reached their turn limit. The closing review found no new checks to run."])
        text = (run.folder / "master.md").read_text()
        self.assertIn(run.board_note(2) + "\n\n- **001, strong argument · 2 replies:** A\n", text)
        self.assertLess(text.index(run.board_note(2)), text.index("## Reply 3 of 4"))

    def test_one_turn_each(self):
        run = self.new_run(max_turns=1)
        self.plan([])
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(run.calls_used, 6)
        self.assertIn("This is your last reply", run.master_replies[0].call.prompt)

    # --- What each call receives ---

    def test_follow_up_research_is_for_debaters_only(self):
        self.plan(["MOVES", "UNCERTAIN"])
        run = self.new_run(max_turns=2)
        run.run()
        self.assertTrue(run.finished, run.error)
        threads = self.prompts("debating ONE argument")
        self.assertEqual(len(threads), 6)  # four replies and two matching unclear openings
        for prompt in threads + [r.call.prompt for r in run.master_replies]:
            self.assertIn(debate.INVESTIGATION_PROMPT, prompt)
        for reply in [*run.moderator_replies, run.closing_review, *run.final_replies]:
            self.assertNotIn(debate.INVESTIGATION_PROMPT, reply.call.prompt)
        self.assertIn("Split independently testable premises", run.moderator_replies[0].call.prompt)
        self.assertIn("For unclear results", run.closing_review.call.prompt)

    def test_threads_never_see_who_made_the_argument_or_why(self):
        self.plan([{"argument": "MOVES", "raised_by": "Claude", "source": "missing"}])
        run = self.new_run(max_turns=2)
        run.run()
        prompts = self.prompts("debating ONE argument")
        self.assertEqual(len(prompts), 4)
        prompts[:2] = sorted(prompts[:2], reverse=True)  # the openings start together: Codex, Claude
        for prompt in prompts:
            self.assertIn("ARGUMENT:\nMOVES\n\nCONTEXT:\nSome context", prompt)
            self.assertNotIn("NEW EVIDENCE", prompt)
            for secret in ("SECRET-IF-WRONG", "raised", "missing\"", "claude argument", "MASTER AGENT",
                           "SUBAGENT RESULTS", "INSTRUCTIONS FROM THE USER"):
                self.assertNotIn(secret, prompt)
        self.assertEqual(run.arguments[0]["history"][0]["speaker"], "Codex")  # Claude made it
        self.assertEqual([p.startswith("You are Codex") for p in prompts], [True, False] * 2)
        self.assertEqual(["This is your first reply" in p for p in prompts], [True, True, False, False])
        self.assertEqual(["THREAD SO FAR" in p for p in prompts], [False, False, True, True])
        self.assertNotIn("codex full", prompts[1])
        self.assertEqual(["conclusion is wrong. Then say whether that case succeeds." in p for p in prompts],
                         [False, False, True, True])
        self.assertTrue(all("This may be your last reply" in p for p in prompts))
        self.assertIn("[Reply 1 of 4 by Codex, verdict: weak_argument]\ncodex full", prompts[2])
        self.assertIn("[Reply 2 of 4 by Claude, verdict: strong_argument]\nclaude full", prompts[2])

    def test_claim_details_go_wherever_the_argument_goes(self):
        self.plan([{"argument": "MOVES", "claim_details": "Only above 10 trees"}, "B"],
                  [{"argument": "Again", "reopens": "001", "new_evidence": "a new filing",
                    "claim_details": "Only above 20 trees"}])
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIsNone(run.error)
        prompts = self.prompts("ARGUMENT:\nMOVES\n\nCLAIM DETAILS (part of the argument):\n"
                               "Only above 10 trees\n\nCONTEXT:")
        self.assertEqual(len(prompts), 4)  # both debaters, in every reply
        for prompt in self.prompts("ARGUMENT:\nB\n"):
            self.assertNotIn("CLAIM DETAILS", prompt)
        board = "Argument: MOVES\nClaim details: Only above 10 trees\n"
        for reply in (run.master_replies[2], run.moderator_replies[1], run.final_replies[0]):
            self.assertIn(board, reply.call.prompt)
        self.assertIn("- claude argument 0 claude nuance 0\n", run.master_replies[3].call.prompt)
        self.assertIn("**Claim details:** Only above 20 trees", run.to_markdown())
        path = run.folder / "arguments.json"
        board = json.loads(path.read_text())
        for argument in board["arguments"]:
            del argument["claim_details"]  # as in a run saved before this was added
        path.write_text(json.dumps(board))
        self.assertEqual([c["claim_details"] for c in Run.load(run.folder).arguments], [""] * 3)

    def test_verdict_labels_without_history_omit_the_count(self):
        for status in ("open", "running", "not_debated", "moderate_argument"):
            self.assertEqual(orchestrator.verdict_label({"status": status}), status.replace("_", " "))

    def test_every_reply_in_a_thread_has_a_verdict(self):
        self.plan([{"argument": "MOVES", "raised_by": "Claude"}])
        run = self.new_run(max_turns=2)
        run.run()
        argument = run.arguments[0]
        self.assertEqual(orchestrator.verdict_path(argument),
                         "Codex weak → Claude strong → Codex strong → Claude strong")
        self.assertEqual(argument["status"], "strong_argument")  # only the last ones count
        thread = (run.folder / "arguments/001/debate.md").read_text()
        self.assertEqual(re.findall(r"\*\*Verdict: (\w+)", thread),
                         ["weak_argument"] + ["strong_argument"] * 3)
        self.assertIn("Verdict after each reply: Codex weak → Claude strong → Codex strong", run.to_markdown())
        self.assertEqual(Run.load(run.folder).arguments, run.arguments)

    def test_a_thread_ends_when_both_debaters_agree(self):
        self.plan(["A", "MOVES", "SPLIT"])
        run = self.new_run(max_turns=2, thread_turns=4)
        run.run()
        self.assertIsNone(run.error)
        self.assertEqual([len(c["history"]) for c in run.arguments], [2, 4, 8])
        self.assertEqual(self.statuses(run), ["strong_argument", "strong_argument", "disputed"])
        self.assertEqual(run.calls_used, 4 + 2 + 2 + 4 + 8 + 1 + 1 + 2)
        notes = [debate.SAME_VERDICT_NOTE in (run.folder / c["folder"] / "debate.md").read_text()
                 for c in run.arguments]
        self.assertEqual(notes, [True, True, False])
        self.assertIn("suggested by claude", run.moderator_replies[1].call.prompt)  # not lost
        split = " ".join(" ".join(self.prompts("ARGUMENT:\nSPLIT\n")).split())
        self.assertEqual(split.count("after 8 replies at the latest"), 8)

    def test_disputes_are_summarized_together_for_readers_only(self):
        self.plan(["SPLIT A", "Undisputed", {"argument": "SPLIT B", "context": "none"}])
        run = self.new_run(max_turns=2, moderator="Codex")
        run.run()
        self.assertIsNone(run.error)
        self.assertEqual(len(run.dispute_replies), 1)
        reply = run.dispute_replies[0]
        self.assertEqual(reply.speaker, "Codex")
        self.assertIn("claude full", reply.call.prompt)
        self.assertIn("codex full", reply.call.prompt)
        self.assertNotIn("Undisputed", reply.call.prompt)
        self.assertEqual(run.arguments[2]["context"], "")
        self.assertIsNone(run.arguments[1]["dispute"])
        self.assertNotIn("Different prices", run._board_text())
        self.assertTrue(all(not orchestrator.verdict_path(c) for c in run.arguments))
        exported = run.to_markdown()
        for number in ("001", "003"):
            self.assertIn(f"Different prices for {number}", exported)
        self.assertNotIn("What they agree on", exported)
        self.assertNotIn("Verdict after each reply", exported)
        self.assertIn("| Drone | $5 |", exported)
        self.assertIn("Get comparable quotes.", exported)
        loaded = Run.load(run.folder)
        self.assertEqual(loaded.to_markdown(), exported)
        self.assertEqual(loaded.dispute_replies, run.dispute_replies)
        self.assertEqual(len(run.usages), run.calls_used)

    def test_dispute_summaries_never_displace_threads_or_final_answers(self):
        self.plan(["SPLIT A"], ["SPLIT B"])
        run = self.new_run(max_turns=2, max_calls=16)
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(run.calls_used, 16)
        self.assertTrue(run.review_skipped)
        self.assertIn("call limit prevented a closing review", run.final_replies[0].summary)
        self.assertEqual(self.statuses(run), ["disputed", "disputed"])
        self.assertFalse(run.dispute_replies)

    def test_failed_dispute_summary_preserves_verdicts(self):
        self.plan(["SPLIT"])
        (self.folder / "fail").write_text("Summarize each disputed argument")
        run = self.new_run(max_turns=1)
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(self.statuses(run), ["disputed"])
        self.assertEqual(len(run.verdicts(run.arguments[0])), 2)
        self.assertFalse(run.dispute_replies)

    def test_suggestions_are_kept_when_a_thread_ends_after_the_openings(self):
        self.plan(["A"], [])
        run = self.new_run(max_turns=2)
        run.run()
        self.assertEqual(len(run.arguments[0]["history"]), 2)
        for name in ("claude", "codex"):
            self.assertIn(f"suggested by {name}", run.moderator_replies[1].call.prompt)

    def test_moderator_gets_arguments_but_not_the_full_answers(self):
        self.plan(["A"], [])
        run = self.new_run(arguments_per_master=2, max_turns=2)
        run.run()
        first, second = [r.call.prompt for r in run.moderator_replies]
        self.assertNotIn("Significant disagreements:", first)  # they had not seen each other
        self.assertIn("- [D1] The other model says: their view Claude says: claude view\n"
                      "  Evidence: both sides", second)
        self.assertNotIn("codex argument", second)  # it saw those in the first round
        self.assertIn("REPLY 3, BY Claude", second)
        self.assertNotIn("REPLY 1", second)
        self.assertIn("claude argument 1", first)
        self.assertNotIn("claude argument 2", first)  # over the limit per master
        self.assertNotIn("claude full", first)
        self.assertNotIn("SUGGESTED BY EARLIER THREADS", first)
        self.assertIn("- [S1] suggested by claude\n  Evidence: thread evidence from claude", second)
        self.assertIn("- [A1] claude argument 0 (If wrong: SECRET-IF-WRONG)\n  Claim details: claude nuance 0\n"
                      "  Evidence: 5 {x}", first)
        self.assertIn("Missing argument:\n- [M1] nobody said this", first)
        self.assertIn("[001] strong_argument", second)
        self.assertNotIn(str(run.folder), second)

    def test_threads_get_the_evidence_word_for_word(self):
        # Of both masters: A1 to A5 are Claude's arguments, A6 to A10 are Codex's.
        long = {"context": "MOVES"}  # so that every thread has four replies
        self.plan([{**long, "argument": "A", "evidence_from": ["A2", "A6", "A2", "M1", "none"]}],
                  [{**long, "argument": "B"}, {**long, "argument": "C", "evidence_from": ["S1"]},
                   {**long, "argument": "A again", "reopens": "001", "new_evidence": "a new filing",
                    "evidence_from": ["A1", "S1"]},
                   {**long, "argument": "D", "evidence_from": ["D1", "A1"]}])
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIsNone(run.error)
        claude = ["5 {x} * 2 = 10\n\nhttps://example.com/claude/" + str(i) for i in range(2)]
        codex = "5 {x} * 2 = 10\n\nhttps://example.com/codex/0"
        expected = {"A": f"{claude[1]}\n\n{codex}", "B": "",
                    "C": "thread evidence from claude",
                    "A again": f"{claude[1]}\n\n{codex}\n\n{claude[0]}\n\nthread evidence from claude",
                    "D": f"both sides\n\n{claude[0]}"}
        self.assertEqual({c["argument"]: c["evidence"] for c in run.arguments}, expected)
        for argument, evidence in expected.items():
            prompts = self.prompts(f"ARGUMENT:\n{argument}\n\n")
            self.assertEqual(len(prompts), 4)  # both debaters, in every reply
            for prompt in prompts:
                self.assertEqual("EVIDENCE SO FAR" in prompt, bool(evidence))
                self.assertIn(evidence and f"\n{evidence}\n\n", prompt)
                self.assertNotIn("SECRET-IF-WRONG", prompt)
        self.assertEqual(Run.load(run.folder).arguments, run.arguments)

    def test_a_run_saved_without_evidence_can_be_continued(self):
        self.plan([{"argument": "A", "evidence_from": ["A1", "S1"]}])
        (self.folder / "fail").write_text("You are the moderator")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIn("something broke", run.error)
        state = json.loads((run.folder / "state.json").read_text())
        data = state["master_replies"][0]["data"]
        del data["missing_evidence"]
        for argument in data["arguments"]:
            del argument["evidence"]
        (run.folder / "state.json").write_text(json.dumps(state))
        board = json.loads((run.folder / "arguments.json").read_text())
        board["suggestions"] = ["an old suggestion"]
        (run.folder / "arguments.json").write_text(json.dumps(board))
        (self.folder / "fail").unlink()
        run = Run.load(run.folder)
        run.run()
        self.assertTrue(run.finished)
        self.assertIn("- [S1] an old suggestion", run.moderator_replies[0].call.prompt)
        self.assertEqual((self.statuses(run), run.arguments[0]["evidence"]), (["strong_argument"], ""))

    def test_only_masters_get_the_users_instructions(self):
        self.plan(["MOVES"])
        self.new_run(max_turns=2, instructions="Be nice.").run()
        self.assertEqual(len(self.prompts("Be nice.")), 4)
        self.assertEqual(len(self.prompts("TIME TARGET")), 4 + 2 + 4 + 1 + 2)

    def test_who_opens_a_thread(self):
        settings = RunSettings("Q?")
        self.assertEqual([opener_for({"id": number, "raised_by": by}, settings) for number, by in [
            ("001", "Claude"), ("001", "Codex"), ("001", "both"), ("002", "both")]],
            ["Codex", "Claude", "Claude", "Codex"])

    def test_fill_leaves_out_empty_blocks_and_keeps_braces(self):
        self.assertEqual(fill("A:\n{a}\n\nB:\n{b}\n\nC", a="{x}", b=" "), "A:\n{x}\n\nC")

    # --- Rules enforced by code ---

    def test_reopening(self):
        self.plan(["A"], [{"argument": "MOVES", "source": "reopened", "reopens": "001",
                           "new_evidence": "a new filing"}])
        (self.folder / "reopen.json").write_text(json.dumps(
            [{"argument_id": "none", "new_evidence": "none"}]))
        run = self.new_run()
        run.run()
        self.assertEqual(self.statuses(run), ["superseded", "strong_argument"])
        self.assertEqual((run.arguments[1]["id"], run.arguments[1]["reopens"]), ("002", "001"))
        self.assertTrue((run.folder / "arguments/001/debate.md").exists())
        self.assertEqual(len(self.prompts("LAST DEBATED:\na new filing")), 4)

    def test_code_refuses_bad_reopening(self):
        run = self.new_run()
        for status in ("strong_argument", "not_debated", "open"):
            run._add(argument=status)
            run.arguments[-1]["status"] = status
        self.assertEqual([bool(run._reopen_problem(*r)) for r in [
            ("001", "a new filing"), ("001", "none"), ("002", "none"), ("003", "x"), ("009", "x")]],
            [False, True, False, True, True])  # 002 was never debated, so it needs no evidence
        self.assertEqual(run._reopenable(), ["001", "002"])

    def test_no_evidence_means_no_reopening(self):
        self.plan(["A"], [{"argument": "A", "reopens": "001", "new_evidence": ""}])
        run = self.new_run()
        run.run()
        self.assertEqual(self.statuses(run), ["strong_argument"])
        self.assertIn("no new evidence", str(run.skipped))

    def test_limits_keep_the_moderators_order(self):
        self.plan(list("ABCDE"), list("FGHIJ"))
        run = self.new_run(arguments_per_master=1, max_arguments=4)
        run.run()
        self.assertEqual([c["argument"] for c in run.arguments], list("ABCDE"))
        # The total is reached right after the two openings, so the moderator is not asked again.
        self.assertEqual(self.statuses(run), ["strong_argument"] * 4 + ["not_debated"])
        self.assertEqual({c["note"] for c in run.arguments[4:]}, {orchestrator.LIMIT_REACHED})

    def test_every_argument_is_debated_before_the_next_reply(self):
        self.plan(list("ABCDE"), list("FGH"))  # both more than arguments_per_master
        run = self.new_run(max_turns=2, arguments_per_master=1)
        run.run()
        self.assertEqual(self.statuses(run), ["strong_argument"] * 8)
        self.assertEqual([r.call.prompt.count("] strong_argument\n") for r in run.master_replies[2:]], [5, 8])
        self.assertIn("5 argument(s) sent. Results: 5 strong", run.board_note(2))

    def test_arguments_that_waited_in_an_older_run_are_debated_when_it_continues(self):
        self.plan(["A"])
        (self.folder / "fail").write_text("Reply 1 of 4")  # so that it stops after the first round
        run = self.new_run(max_turns=2, max_arguments=3)
        run.run()
        self.assertEqual((len(run.master_replies), self.statuses(run)), (2, ["strong_argument"]))
        (self.folder / "fail").unlink()
        path = run.folder / "arguments.json"
        board = json.loads(path.read_text())
        board["arguments"] += [{"id": number, "argument": name, "reply": 2, "status": "waiting",
                                "reopens": reopens}
                               for number, name, reopens in (("002", "A again", "001"), ("003", "B", ""),
                                                             ("004", "C", ""))]
        path.write_text(json.dumps(board))
        run = Run.load(run.folder)
        self.assertEqual(self.statuses(run), ["superseded", "open", "open", "not_debated"])  # 3 in total
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(run.master_replies[2].call.prompt.count("] strong_argument\n"), 2)

    # --- The moderator may merge, but not reject ---

    def test_what_the_moderator_leaves_out_is_opened_anyway(self):
        self.open_what_is_left_out()
        self.plan([{"argument": "Neutral", "covers": ["A2"]}])
        run = self.new_run(max_turns=1, arguments_per_master=3)
        run.run()
        self.assertEqual([(c["argument"], c["source"], c["raised_by"]) for c in run.arguments], [
            ("Neutral", "argument", "both"), ("claude argument 0", "argument", "Claude"),
            ("claude argument 2", "argument", "Claude"), ("nobody said this", "missing", "both"),
            *[(f"codex argument {i}", "argument", "Codex") for i in range(3)],
            ("nobody said this", "missing", "both")])
        self.assertEqual(self.statuses(run), ["strong_argument"] * 8)
        self.assertEqual(run.arguments[4]["context"], "codex context")  # from the reply it came from
        self.assertEqual(run.arguments[1]["context"], "claude context")
        self.assertEqual([c["claim_details"] for c in run.arguments[:4]],  # "none" means empty
                         ["", "claude nuance 0", "claude nuance 2", ""])
        self.assertIn("https://example.com/claude/0", run.arguments[1]["evidence"])
        self.assertIn("https://example.com/claude/1", run.arguments[0]["evidence"])  # what it covers
        self.assertEqual(self.prompts("SECRET-IF-WRONG"), [run.moderator_replies[0].call.prompt,
                                                           run.closing_review.call.prompt])
        self.assertEqual(run.skipped, [])

    def test_a_disagreement_that_is_left_out_is_opened_without_names(self):
        self.open_what_is_left_out()
        self.plan([{"argument": "All", "covers": ["A1", "A2", "M1", "M2"]}],
                  [{"argument": "Rest", "covers": ["A1", "M1"]}])
        run = self.new_run(max_turns=2, arguments_per_master=1)
        run.run()
        added = [c for c in run.arguments if c["source"] == "disagreement"]
        self.assertEqual([(c["argument"], c["evidence"], c["reply"]) for c in added],
                         [("claude view", "both sides", 3)])

    def test_merging_is_allowed_and_shown(self):
        self.open_what_is_left_out()
        self.plan([{"argument": "Both", "covers": ["A1", "A2", "M1", "M2", "A1"]}],
                  [{"argument": "New", "covers": ["M1"]}])
        run = self.new_run(max_turns=2, arguments_per_master=1)
        (self.folder / "agree").touch()
        with mock.patch.object(Run, "_ask_moderator", autospec=True, side_effect=self.same_as_001):
            run.run()
        self.assertEqual([c["argument"] for c in run.arguments], ["Both", "New"])
        self.assertEqual(run.arguments[0]["evidence"].count("https://"), 2)  # of both masters
        self.assertEqual([(s["reply"], s["argument"], s["reason"]) for s in run.skipped
                          if s["reason"] != orchestrator.NOT_CHOSEN], [
            (2, "codex argument 0", "Merged into 001"), (1, "nobody said this", "Merged into 001"),
            (2, "nobody said this", "Merged into 001"),
            (3, "claude argument 0", "Same point as 001. the same")])

    def same_as_001(self, run, turn, ask=Run._ask_moderator):
        """In the second round, the moderator says that A1 is on the board already."""
        if turn == 3:
            (self.folder / "same.json").write_text(json.dumps(
                [{"item": "A1", "same_as": "001", "reason": "the same"}]))
        return ask(run, turn)

    def test_the_moderator_cannot_use_already_on_board_to_reject(self):
        self.open_what_is_left_out()
        run = self.new_run(arguments_per_master=2, max_turns=2)
        self.plan([])
        run.run()
        opened = len(run.arguments)
        for same_as in ("none", orchestrator.REMOVED_ONE, "999"):
            same = [{"item": "A1", "same_as": same_as, "reason": "it is weak"}]
            run._add_to_board({"open": [], "already_on_board": same}, 1, 5)
            self.assertIn("claude argument 0", [c["argument"] for c in run.arguments[opened:]], same_as)
            opened = len(run.arguments)
        schema = json.dumps(orchestrator.moderator_schema(["Claude", "Codex"], [], ["A1"], ["001"]))
        self.assertNotIn("skipped", schema)
        self.assertNotIn("Open an argument only if", run.moderator_replies[0].call.prompt)

    def test_a_bad_reopening_does_not_lose_the_claim(self):
        self.open_what_is_left_out()
        self.plan([{"argument": "Again", "covers": ["A1", "M1"], "reopens": "none", "source": "reopened"}])
        run = self.new_run(max_turns=1, arguments_per_master=1)
        run.run()
        self.assertEqual([c["argument"] for c in run.arguments], [
            "claude argument 0", "nobody said this", "codex argument 0", "nobody said this"])

    def test_a_reopen_request_with_new_evidence_is_always_followed(self):
        self.open_what_is_left_out()
        self.plan([{"argument": "A", "covers": ["A1", "A2", "M1", "M2"]}])
        (self.folder / "agree").touch()
        run = self.new_run(max_turns=1, arguments_per_master=1)
        run.run()
        run.master_replies[0].data["reopen"] = [{"argument_id": "001", "new_evidence": "a new filing"}]
        run._add_to_board({"open": [], "already_on_board": []}, 1, 5)
        again = run.arguments[-1]
        self.assertEqual((again["argument"], again["reopens"], again["new_evidence"], again["status"]),
                         ("A", "001", "a new filing", "open"))
        self.assertEqual(run.arguments[0]["status"], "superseded")

    def test_a_reopened_argument_without_room_keeps_its_result(self):
        self.plan(["A"])
        run = self.new_run(max_turns=1)
        run.run()
        again = {"argument": "A", "claim_details": "", "context": "", "covers": [], "evidence_from": [],
                 "raised_by": "both", "source": "reopened", "reopens": "001", "new_evidence": "a new filing"}
        run._add_to_board({"open": [again], "already_on_board": []}, 1, 0)
        self.assertEqual(self.statuses(run), ["strong_argument", "not_debated"])
        self.assertEqual(run.arguments[1]["note"], orchestrator.LIMIT_REACHED)

    def test_suggestions_of_threads_stay_optional(self):
        self.plan(["A"], [{"argument": "Chosen", "covers": ["S1"], "source": "suggestion"},
                          {"argument": "No room", "covers": ["S2"], "source": "suggestion"}, "B"])
        run = self.new_run(max_turns=2, arguments_per_master=2)
        run.run()
        self.assertEqual([c["argument"] for c in run.arguments], ["A", "B", "Chosen"])  # masters first
        self.assertIn({"reply": 3, "argument": "suggested by codex", "reason": orchestrator.NOT_CHOSEN,
                       "evidence": "thread evidence from codex"},
                      run.skipped)

    def test_call_limit_leaves_enough_for_the_rest(self):
        self.plan([f"SPLIT {name}" for name in "ABCDE"], list("FGHIJ"))  # threads that use every reply
        run = self.new_run(max_calls=21)
        run.run()
        self.assertTrue(run.finished)
        self.assertLessEqual(run.calls_used, 21)
        # 21 calls - 12 for everything else = 2 threads of 4. Without room, the moderator is not asked.
        self.assertEqual(self.statuses(run), ["disputed"] * 2 + ["not_debated"] * 3)
        self.assertEqual(len(run.master_replies), 6)  # it goes on without the board
        self.assertIn("the limit on arguments or calls", run.board_note(3))
        with self.assertRaises(DebateError):
            self.new_run(max_calls=11)

    def test_longest_run(self):
        settings = RunSettings("Q?")
        self.assertEqual((settings.max_turns, settings.thread_turns), (5, 4))
        self.assertEqual(settings.longest_run, 181)  # room for every argument and one summary
        self.assertLessEqual(settings.longest_run, settings.max_calls)
        self.assertEqual(RunSettings("Q?", max_calls=99).longest_run, 99)
        self.assertEqual(RunSettings("Q?", max_turns=1).longest_run, 5 + 20 * 8 + 1 + 2)
        # With six concurrent threads, 20 arguments take four rounds of seven steps.
        self.assertEqual(settings.parallel_threads, 6)
        self.assertEqual(settings.longest_minutes, 10 + 19 * 3 + 4 * 7 * 3 + 9)

    def test_argument_numbers(self):
        self.assertEqual([argument_number(t) for t in ("1", "#001", "argument 12", "none", "")],
                         ["001", "001", "012", "", ""])

    # --- When something goes wrong ---

    def test_one_failed_thread_does_not_stop_the_run(self):
        self.plan(["A", "BAD"])
        (self.folder / "fail").write_text("ARGUMENT:\nBAD")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(self.statuses(run), ["strong_argument", "not_debated"])
        self.assertIn("something broke", run.arguments[1]["note"])
        self.assertIn("The thread failed", run.final_replies[0].call.prompt)
        self.assertEqual(run.calls_used, 4 + 2 + 2 + 2 + 1 + 2)  # both failed openings count

    def test_usage_limit_pauses_and_continue_finishes(self):
        self.plan(["A", "BAD", "C"])
        (self.folder / "limit").write_text("ARGUMENT:\nBAD")
        run = self.new_run(max_turns=2, parallel_threads=1)
        run.run()
        self.assertIn("usage limit", run.error)
        self.assertEqual(run.status, "error")
        self.assertEqual(self.statuses(run), ["strong_argument", "open", "open"])
        self.assertEqual(len(run.master_replies), 2)

        (self.folder / "limit").unlink()
        before = len(self.prompts("ARGUMENT:\nA\n"))
        run = Run.load(run.folder)  # as after a restart
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(self.statuses(run), ["strong_argument"] * 3)
        self.assertEqual(len(self.prompts("ARGUMENT:\nA\n")), before)  # not checked again
        self.assertEqual(len(run.moderator_replies), 2)  # not asked twice after a reply

    def test_every_thread_failing_pauses_once(self):
        self.plan(["A", "B"])
        (self.folder / "fail").write_text("debating ONE argument")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIn("Every argument thread failed", run.error)
        self.assertEqual(self.statuses(run), ["open", "open"])
        run.run()  # it fails again, so accept it instead of pausing forever
        self.assertIsNone(run.error)
        self.assertTrue(run.finished)
        self.assertEqual(self.statuses(run), ["not_debated"] * 2)

    def test_stop_kills_every_cli_and_continue_finishes(self):
        self.plan(list("ABCDE"))
        (self.folder / "hang").write_text("debating ONE argument")
        run = self.new_run(max_turns=2, parallel_threads=3)  # three active, two queued
        run.start()
        wait_until(lambda: self.statuses(run).count("running") == len(run.threads) == 3
                   and all(len(t._processes) == 2 for t in list(run.threads.values())))
        processes = [p for t in run.threads.values() for p in t._processes]
        run.stop()
        wait_until(lambda: not run.running)
        self.assertTrue(all(p.poll() is not None for p in processes))
        self.assertIsNone(run.error)
        self.assertEqual((run.status, self.statuses(run)), ("stopped", ["open"] * 5))
        wait_until(lambda: threading.active_count() < 5)  # no thread is left behind
        (self.folder / "hang").unlink()
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(self.statuses(run), ["strong_argument"] * 5)

    def test_master_error_keeps_everything(self):
        self.plan(["A"])
        (self.folder / "fail").write_text(
            "You are Codex. You and Claude, another AI model, are working out")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIn("something broke", run.error)
        self.assertEqual(len(run.master_replies), 1)
        (self.folder / "fail").unlink()
        run.run()
        self.assertTrue(run.finished)
        self.assertEqual(len(run.master_replies), 4)

    def test_errors_that_pause(self):
        for text in ("You've hit your limit · resets 3pm", "You’ve hit your usage limit.",
                     "Not logged in · Please run /login", "Fable 5 requires usage credits"):
            self.assertIsInstance(cli_error(text), PauseRun)
        self.assertNotIsInstance(cli_error("stream disconnected"), PauseRun)
        with self.assertRaises(PauseRun):  # Claude can report an error and still exit normally
            parse_reply("Claude", json.dumps({"is_error": True, "result": "Not logged in"}),
                        FINAL_SCHEMA)

    # --- Costs ---

    def test_costs_cover_every_call_and_survive_a_restart(self):
        self.plan(["MOVES", "B"])
        run = self.new_run(max_turns=2, models={"Codex": "good"})
        run.run()
        self.assertEqual(len(run.usages), run.calls_used)
        final = (run.folder / "final.md").read_text()
        for step in ("Reply 1 of 4", "Moderator, after replies 1 and 2", "Argument 001", "Argument 002",
                     "Reply 4 of 4", "Final answer"):
            self.assertIn(f"| {step} | ", final)
        self.assertIn("| Argument 001 | Codex | good | 800 | 1,200 | 86 | $1.40 |", final)  # 2 calls
        self.assertIn("<summary>Estimated API cost: $", final)
        self.assertNotIn("Estimated API cost", (run.folder / "arguments/001/debate.md").read_text())
        loaded = Run.load(run.folder)
        self.assertEqual(loaded.usages, run.usages)
        self.assertEqual(loaded.final_replies[1].usage, run.final_replies[1].usage)

    def test_finished_replies_of_a_failed_thread_are_counted(self):
        self.plan(["MOVES"])
        (self.folder / "fail").write_text("[Reply 1 of 4 by")
        run = self.new_run(max_turns=2)
        run.run()
        self.assertIn("Every argument thread failed", run.error)
        # Both openings worked. The first reply that quotes them did not.
        self.assertEqual([u.step for u in run.usages].count("Argument 001"), 2)

    def test_a_run_saved_without_costs_can_be_opened(self):
        self.plan([])
        run = self.new_run()
        run.run()
        path = run.folder / "state.json"
        state = json.loads(path.read_text())
        del state["usages"], state["final_replies"][0]["usage"]
        path.write_text(json.dumps(state))
        loaded = Run.load(run.folder)
        self.assertEqual((loaded.usages, loaded.final_replies[0].usage), ([], None))

    # --- Approving arguments ---

    def test_user_can_edit_the_new_arguments(self):
        self.plan(["A", "B"], ["C"])
        run = self.new_run(max_turns=2, auto_approve=False)
        run.run()
        self.assertEqual((run.status, run.awaiting_approval), ("waiting for approval", True))
        self.assertFalse(self.prompts("debating ONE argument"))
        run = Run.load(run.folder)
        run.approve([{"id": "001", "argument": "A edited", "claim_details": "only in Ontario",
                      "context": "", "evidence": "my notes"},
                     {"id": None, "argument": "mine", "context": None},
                     {"id": None, "argument": " "}])
        run.run()  # it asks only once
        self.assertTrue(run.finished)
        self.assertEqual([(c["id"], c["argument"], c["source"], c["reply"]) for c in run.arguments],
                         [("001", "A edited", "argument", 2), ("002", "mine", "user", 2),
                          ("003", "C", "argument", 3)])
        self.assertEqual([c["evidence"] for c in run.arguments], ["my notes", "", ""])
        self.assertEqual([c["claim_details"] for c in run.arguments], ["only in Ontario", "", ""])
        self.assertIn("REMOVED BY THE USER (do not open these):\n- B",
                      run.moderator_replies[1].call.prompt)

    def test_arguments_can_be_edited_in_the_file(self):
        self.plan(["A"])
        run = self.new_run(max_turns=2, auto_approve=False)
        run.run()
        path = run.folder / "arguments.json"
        board = json.loads(path.read_text())
        board["arguments"].append({"argument": "typed by hand", "context": "x"})
        path.write_text(json.dumps(board))
        run = Run.load(run.folder)
        run.approve()
        run.run()
        self.assertEqual(self.statuses(run), ["strong_argument", "strong_argument"])
        self.assertTrue((run.folder / "arguments/002/debate.md").exists())

    # --- Schemas ---

    def test_final_answer_is_put_together_by_code(self):
        self.plan(["A is FALSE"])
        run = self.new_run(max_turns=2)
        run.run()
        summary = run.final_replies[0].summary
        self.assertIn("### Answer\n\nclaude says yes.\n\n**Confidence: medium**", summary)
        self.assertIn("| 001 | a \\| b | weak argument | it decides |", summary)
        self.assertIn("|  | new | not debated | unclear |", summary)
        self.assertIn("### Disagreements\n\nNone.", summary)
        self.assertIn("| Claude | no | yes | 001 |", summary)
        self.assertEqual(run.final_replies[0].rating, "position changed modestly")
        self.assertIn("### Answer", (run.folder / "final.md").read_text())
        self.assertEqual(Run.load(run.folder).final_replies[0].summary, summary)

    def test_a_reply_with_the_wrong_format_is_an_error(self):
        schema = orchestrator.THREAD_SCHEMA
        reply = {"summary": "s", "full_response": "f", "status": "supported", "source_checks": [],
                 "suggested_argument": "none", "suggested_evidence": "none"}
        with self.assertRaises(DebateError):
            parse_reply("Codex", codex_output(reply), schema)
        reply["status"] = "moderate_argument"
        self.assertEqual(parse_reply("Codex", codex_output(reply), schema), reply)

    # --- Other pairs of AIs ---

    def test_an_ai_can_debate_itself(self):
        self.plan([{"argument": "A", "raised_by": "Cursor 2"}])
        speakers = ["Cursor 1", "Cursor 2"]
        run = self.new_run(max_turns=2, speakers=speakers, models={"Cursor 1": "a", "Cursor 2": "b"})
        run.run()
        self.assertIsNone(run.error)
        self.assertEqual([(r.speaker, r.call.model) for r in run.master_replies],
                         [("Cursor 1", "a"), ("Cursor 2", "b")] * 2)
        self.assertEqual([r.speaker for r in run.final_replies], speakers)
        self.assertEqual(run.arguments[0]["history"][0]["speaker"], "Cursor 1")  # Cursor 2 made it
        self.assertTrue(self.prompts("You are Cursor 1. You and Cursor 2, another AI model, are debating ONE"))
        self.assertTrue((run.folder / "arguments/001/cursor_2.md").exists())
        self.assertIn("each with one Cursor 1 and one Cursor 2", run.master_replies[0].call.prompt)
        run = Run.load(run.folder)
        self.assertEqual([v[:2] for v in run.verdicts(run.arguments[0])],
                         [(name, "strong_argument") for name in speakers])

    # --- The app ---

    def start_app(self, **toggles):
        app = AppTest.from_file("app.py", default_timeout=15).run()
        app.toggle[0].set_value(True).run()
        self.assertFalse(app.exception)
        app.text_area[0].set_value("Tabs or spaces?")
        app.number_input[0].set_value(2)  # turns for each AI
        next(n for n in app.number_input if n.label.startswith("Thread turns")).set_value(2)
        for label, value in toggles.items():
            next(t for t in app.toggle if t.label.startswith(label)).set_value(value)
        self.button(app, "Start").click().run()
        return app

    def button(self, app, label):
        return next(b for b in app.button if b.label.startswith(label))

    def wait_for(self, app, status):
        def reached():
            files = list(self.folder.glob("debates/*/state.json"))
            return files and json.loads(files[0].read_text())["status"] == status
        wait_until(reached)
        time.sleep(0.2)
        app.run()
        self.assertFalse(app.exception)

    def test_app_shows_the_argument_board(self):
        self.plan([{"argument": "It costs $5 to $10", "raised_by": "Codex", "evidence_from": ["A1"],
                    "context": "MOVES", "claim_details": "Costs $5 per tree"}, "B is FALSE"])
        app = self.start_app()
        self.wait_for(app, "finished")
        self.assertEqual(app.sidebar.toggle[0].label, "Subagents")
        self.assertEqual([t.label for t in app.tabs],
                         ["Master agent", "Subagents", "Final answer"])
        self.assertEqual(app.text_area[0].value, "Tabs or spaces?")
        self.assertTrue(app.sidebar.toggle[0].value)
        self.assertEqual([len(tab.chat_message) for tab in app.tabs], [4, 0, 2])
        self.assertEqual([m.value for m in app.tabs[2].markdown if m.value.startswith("####")],
                         ["#### Final answer: Claude", "#### Final answer: Codex"])
        self.assertNotIn("Who writes the final answer", [r.label for r in app.radio])
        notes = [m.value for m in app.tabs[0].markdown if m.value.startswith("**Subagents:**")]
        self.assertEqual(len(notes), 4)  # one after each reply
        self.assertIn("2 argument(s) sent. Results: 1 strong argument, 1 weak argument.", notes[1])
        labels = [e.label for e in app.tabs[1].expander]
        self.assertEqual([e.label for e in app.tabs[0].expander if "badge" in e.label], labels)
        self.assertEqual(labels, [r":green-badge[strong argument · 4 replies] **001** It costs \$5 to \$10",
                                  ":red-badge[weak argument · 2 replies] **002** B is FALSE"])
        self.assertEqual(set(app.tabs[1].dataframe[0].value["Why not"]), {orchestrator.NOT_CHOSEN})
        self.assertIn("**Verdict after each reply:** Claude strong → Codex weak → Claude strong → "
                      "Codex strong", [m.value for m in app.tabs[1].markdown])
        self.assertIn(r"Costs \$5 per tree", [m.value for m in app.tabs[1].markdown])
        self.assertNotIn("https://example.com/claude/0", "".join(m.value for m in app.tabs[1].markdown))
        app.tabs[1].expander[0].toggle[0].set_value(True).run()
        self.assertEqual(["https://example.com/claude/0" in "".join(m.value for m in e.markdown)
                          for e in app.tabs[1].expander], [True, False])
        app.tabs[1].expander[0].toggle[1].set_value(True).run()
        self.assertFalse(app.exception)
        shown = "\n".join(m.value for m in app.tabs[1].markdown)
        self.assertIn("#### Reply 4 of 4", shown)
        self.assertNotIn("<details>", shown)
        self.button(app, "Save .md").click().run()
        self.assertIn("# Subagents", next(self.folder.glob("*.md")).read_text())
        app.text_area[-1].set_value("Keep this run")
        self.button(app, "Save session").click().run()
        self.assertEqual(json.loads(next(self.folder.glob("debates/*/state.json")).read_text())["comment"],
                         "Keep this run")
        st.cache_resource.clear()
        app = AppTest.from_file("app.py", default_timeout=15).run()
        self.assertIn("Keep this run", app.selectbox[-1].value)
        self.button(app, "Load session").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_area[0].value, "Tabs or spaces?")
        self.assertIn("Keep this run", [i.value for i in app.info])

    def test_app_leads_with_dispute_and_collapses_long_details(self):
        self.plan([{"argument": "SPLIT", "claim_details": "Older claim " * 24, "context": "Background"}])
        app = self.start_app()
        self.wait_for(app, "finished")
        self.assertIn("disputed · 4 replies", app.tabs[1].expander[0].label)
        for tab in app.tabs[:2]:
            shown = "\n".join(m.value for m in tab.markdown)
            self.assertLess(shown.index("Different prices for 001"), shown.index("**Claude — Strong**"))
            self.assertIn(r"| Drone | \$5 |", shown)
            self.assertIn("**Codex — Moderate**", shown)
            for hidden in ("Verdict after each reply", "Older claim", "Background"):
                self.assertNotIn(hidden, shown)
        app.tabs[1].toggle[0].set_value(True).run()
        shown = "\n".join(m.value for m in app.tabs[1].markdown)
        self.assertIn("Older claim", shown)
        self.assertIn("Background", shown)

    def test_app_shows_every_call_in_progress(self):
        self.plan(["A"])
        (self.folder / "hang").write_text("This is your opening answer")
        app = self.start_app()
        wait_until(lambda: len(list((self.folder / "prompts").glob("*"))) == 2)
        app.run()
        self.assertFalse(app.exception)
        status = app.info[0].value
        self.assertIn("The masters are writing their opening answers", status)
        for speaker in ("Claude", "Codex"):
            self.assertIn(f"\n- {speaker} · ", status)
        self.button(app, "Stop").click().run()
        self.wait_for(app, "stopped")

    def test_app_waits_for_approval(self):
        self.plan(["A"])
        app = self.start_app(Automatically=False)
        self.wait_for(app, "waiting for approval")
        self.assertEqual(list(app.data_editor[0].value["argument"]), ["A"])
        self.assertIn("evidence", app.data_editor[0].value)
        self.button(app, "Approve").click().run()
        self.wait_for(app, "finished")
        self.assertEqual(len(app.tabs[2].chat_message), 2)

    def test_app_can_continue_after_an_error(self):
        self.plan(["A"])
        (self.folder / "limit").write_text("debating ONE argument")
        app = self.start_app()
        self.wait_for(app, "error")
        self.assertIn("usage limit", "".join(c.value for c in app.code))
        (self.folder / "limit").unlink()
        self.button(app, "Continue").click().run()
        self.wait_for(app, "finished")

    def test_two_runs_in_the_same_second_get_their_own_folders(self):
        with mock.patch.object(orchestrator, "file_name", return_value="same"):
            self.assertNotEqual(self.new_run().folder, self.new_run().folder)

    def test_cannot_load_a_folder_that_is_not_a_run(self):
        with self.assertRaises(DebateError):
            Run.load(self.folder)

    def test_export_has_everything_except_the_threads(self):
        self.plan(["A"])
        run = self.new_run(max_turns=2)
        run.run()
        text = run.to_markdown()
        for heading in ("# Final answer", "# Subagents", "## 001: strong argument · 2 replies", "## Merged or not opened",
                        "# Master agent"):
            self.assertTrue(re.search(f"^{heading}", text, re.M), heading)


if __name__ == "__main__":
    unittest.main()
