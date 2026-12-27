"""Tests with fake claude, codex and grok commands, so they cost nothing.

Run with: .venv/bin/python -m unittest
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import streamlit as st
from streamlit.testing.v1 import AppTest

import costs
import debate
from costs import Usage, cost_table, cost_title, format_cost
from debate import (FINAL_SCHEMA, REPLY_SCHEMA, Debate, DebateError, PauseRun, Settings, build_prompt,
                    check_logins, cursor_models, effort_for, find_json, lightest_model, list_sessions,
                    name_speakers, parse_reply, read_usage)

# Prints a reply the way each real CLI does, with its token counts. Shared by both fakes.
PRINT_REPLY = '''
def tokens(new, written, cached, output):
    return {"inputTokens": new, "cacheCreationInputTokens": written, "cacheReadInputTokens": cached,
            "outputTokens": output}

if name == "claude":
    print(json.dumps({"is_error": False, "structured_output": reply, "total_cost_usd": 0.5, "modelUsage": {
        "claude-big": tokens(10, 20, 30, 40), "claude-small": tokens(1, 2, 3, 4)}}))
elif name == "grok":
    print(json.dumps({"is_error": False, "result": "I read {two} pages.\\n```json\\n" + json.dumps(reply)
                      + "\\n```", "modelUsage": {"grok-9": tokens(1000, 0, 2000, 100)}}, indent=2))
else:
    assert "--json" in sys.argv
    for event in ({"type": "thread.started"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "Looking..."}},
                  {"type": "item.completed", "item": {"type": "web_search", "query": "q"}},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(reply)}},
                  {"type": "turn.completed", "usage": {
                      "input_tokens": 1000, "cached_input_tokens": 600, "cache_write_input_tokens": 100,
                      "output_tokens": 43, "reasoning_output_tokens": 9}}):
        print(json.dumps(event))
'''
# With a file called together, a call with its text in the prompt waits until both AIs are being asked. It
# fails if the other one never comes, so this shows that they run at the same time.
MEET = '''
if os.path.exists(folder + "/together") and open(folder + "/together").read() in prompt:
    open(folder + "/here-" + name, "w").close()
    deadline = time.time() + 10
    while sum(f.startswith("here-") for f in os.listdir(folder)) < 2:
        if time.time() > deadline:
            sys.exit("the other AI was not asked at the same time")
        time.sleep(0.02)
'''
# Dollars per million tokens, high enough to see the cost of a few.
PRICES = {"good": {"input": 1000, "cache_write": 1250, "cache_read": 100, "output": 5000},
          "grok-9": {"input": 200, "output": 600}}

FAKE_CLI = '''#!/usr/bin/env python3
import json, os, sys, time
name, folder = os.path.basename(sys.argv[0]), os.path.dirname(sys.argv[0])
if sys.argv[1:] == ["login", "status"]:
    sys.exit(print("Logged in using ChatGPT"))
if sys.argv[1:] == ["whoami", "--format", "json"]:
    sys.exit(print(json.dumps({"status": "authenticated"}, indent=2)))
if sys.argv[1:] == ["models"]:
    sys.exit(print("Default model: grok-9\\n\\nAvailable models:\\n  - default\\n  - other\\n  * grok-9 (default)"))
if sys.argv[1:] == ["debug", "models"]:
    sys.exit(print(json.dumps({"models": [{"slug": "good", "visibility": "list"},
                                          {"slug": "new-luna", "visibility": "list"},
                                          {"slug": "old-luna", "visibility": "list"},
                                          {"slug": "secret", "visibility": "hide"}]})))
prompt = sys.stdin.read()
''' + MEET + '''
if os.path.exists(folder + "/hang"):
    time.sleep(60)
if os.path.exists(folder + "/fail") and open(folder + "/fail").read() in ("", name):
    print(json.dumps({"result": "out of credits"}))
    sys.exit(1)
reply = {"summary": name + " summary costs $5 to ~$10", "full_response": name + " full",
         "verdict": name + " says 7/10 for $5"}
if "position_change" in prompt:
    reply["position_change"] = "position changed modestly"
elif "significant_disagreements" in prompt:
    agree = os.path.exists(folder + "/agree") and open(folder + "/agree").read() in ("", name)
    reply["significant_disagreements"] = [] if agree else [
        {"their_position": "it | costs $5", "my_position": name + " says $9"}]
''' + PRINT_REPLY


def wait_until(condition):
    deadline = time.time() + 15
    while not condition():
        if time.time() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.05)


class FakeCliTest(unittest.TestCase):
    """Puts fake claude, codex and grok commands on the PATH, and saves debates in a temporary folder."""
    fake_cli = FAKE_CLI

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name in ("claude", "codex", "grok"):
            (self.folder / name).write_text(self.fake_cli)
            (self.folder / name).chmod(0o755)
        for patch in (mock.patch.dict(debate.ENV, PATH=f"{folder.name}:{os.environ['PATH']}"),
                      mock.patch.object(debate, "DEBATES_DIR", self.folder / "debates"),
                      mock.patch.multiple(costs, _prices={}, _loaded_at=None,
                                          download_prices=mock.Mock(return_value=PRICES))):
            patch.start()
            self.addCleanup(patch.stop)
        st.cache_resource.clear()  # the app keeps its debate there, also between tests


class DebateTest(FakeCliTest):
    def test_turn_order_and_final_summary(self):
        d = Debate(Settings("Q?", max_turns=2, first="Codex"))
        d.run()
        self.assertIsNone(d.error)
        self.assertEqual([r.speaker for r in d.replies],
                         ["Codex", "Claude", "Codex", "Claude", "Codex"])
        self.assertEqual(d.replies[-1].title, "Final summary")
        self.assertIn("claude full", d.path.read_text())
        self.assertEqual([r.rating for r in d.replies], [""] * 4 + ["position changed modestly"])
        self.assertIn("**Debate rating: position changed modestly**", d.path.read_text())

    def test_models_see_full_responses_and_instructions(self):
        settings = Settings("Q?", max_turns=2, instructions="Be nice.")
        d = Debate(settings)
        d.run()
        prompts = [build_prompt(settings, d.replies[:turn]) for turn in range(5)]
        self.assertEqual([debate.INVESTIGATION_PROMPT in p for p in prompts], [True] * 4 + [False])
        for prompt in prompts:
            self.assertIn("Be nice.", prompt)
            self.assertNotIn("claude summary", prompt)
        for prompt in prompts[2:]:
            for number, speaker, name in ((1, "Claude", "claude"), (2, "Codex", "codex")):
                self.assertIn(f"[Reply {number} of 4 by {speaker}]\n**Verdict:** {name} says 7/10 for $5"
                              f"\n\n{name} full", prompt)
        for text in ("test the assumptions in", "conclusion is wrong. Then say whether that case succeeds."):
            self.assertEqual([text in p for p in prompts],  # not the openings or the final summary
                             [False, False, True, True, False])
        self.assertIn("Make the strongest honest case that Codex's conclusion is wrong.", prompts[2])
        self.assertEqual(["The debate is over" in p for p in prompts], [False] * 4 + [True])

    def test_every_reply_starts_with_a_verdict(self):
        d = Debate(Settings("Q?", max_turns=2))
        d.run()
        for part in d.path.read_text().split("\n## ")[1:]:
            title, caption, verdict = part.split("\n\n")[:3]
            self.assertRegex(verdict, r"^\*\*Verdict:\*\* (claude|codex) says 7/10", title)
        self.assertEqual(["- verdict: your answer" in r.call.prompt for r in d.replies], [True] * 5)
        self.assertEqual(["your previous verdict" in r.call.prompt for r in d.replies],
                         [False, False, True, True, False])  # only if there is one to compare with
        for schema in (REPLY_SCHEMA, debate.RESPONSE_SCHEMA, FINAL_SCHEMA):
            self.assertIn("verdict", schema["required"])
        with self.assertRaises(DebateError):  # so a reply without one is refused
            parse_reply("Claude", json.dumps({"structured_output": {
                "summary": "s", "full_response": "f"}}), REPLY_SCHEMA)

    def test_opening_replies_do_not_see_each_other(self):
        d = Debate(Settings("Q?", max_turns=2))
        d.run()
        first, second = [r.call.prompt for r in d.replies[:2]]
        self.assertNotIn("DEBATE SO FAR", first + second)
        self.assertNotIn("claude full", second)
        self.assertIn(f"do not open any saved debate in {debate.DEBATES_DIR}", second)
        # The same prompt, apart from the names.
        self.assertEqual(first, second.replace("Codex", "X").replace("Claude", "Codex")
                         .replace("X", "Claude"))

    def test_opening_replies_are_written_at_the_same_time(self):
        (self.folder / "together").write_text("This is your opening answer")
        d = Debate(Settings("Q?", max_turns=1, first="Codex"))
        d.run()
        self.assertIsNone(d.error)
        self.assertEqual([(r.speaker, r.title) for r in d.replies], [  # in order, whoever is faster
            ("Codex", "Reply 1 of 2"), ("Claude", "Reply 2 of 2"), ("Codex", "Final summary")])
        self.assertEqual([u.step for u in d.usages], ["Reply 1 of 2", "Reply 2 of 2", "Final summary"])
        self.assertEqual((d.calls, d.active, d._processes), (3, {}, []))
        self.assertFalse(list(d.path.parent.glob(".*")))  # no temporary files left behind

    def test_when_one_opening_fails_the_other_one_is_kept(self):
        for failing, kept, title in (("claude", 0, "Reply 1 of 2"), ("codex", 1, "Reply 2 of 2")):
            (self.folder / "fail").write_text(failing)
            d = Debate(Settings("Q?", max_turns=1))
            d.run()
            self.assertIn("out of credits", d.error)
            self.assertEqual((len(d.replies), bool(d.early_reply)), (kept, not kept))
            self.assertEqual((d.next_title, d.calls), (title, 2))
            (self.folder / "fail").unlink()
            seen = []
            d.run(on_reply=lambda reply: seen.append(reply.speaker))
            self.assertTrue(d.finished)
            self.assertEqual([r.speaker for r in d.replies], ["Claude", "Codex", "Claude"])
            self.assertEqual(seen, ["Claude", "Codex", "Claude"][kept:])
            self.assertEqual(d.calls, 4)  # the finished opening was not asked again

    def test_default_instructions_do_not_ask_to_copy_the_other_ai(self):
        self.assertNotIn("previous", debate.DEFAULT_INSTRUCTIONS)  # there is none in an opening reply

    def test_ends_when_neither_ai_disagrees(self):
        (self.folder / "agree").touch()
        d = Debate(Settings("Q?", max_turns=5, first="Codex"))
        d.run()
        self.assertIsNone(d.error)
        # Not before both have replied to each other: the openings were written separately.
        self.assertEqual([(r.speaker, r.title) for r in d.replies], [
            ("Codex", "Reply 1 of 10"), ("Claude", "Reply 2 of 10"), ("Codex", "Reply 3 of 10"),
            ("Claude", "Reply 4 of 10"), ("Codex", "Final summary")])
        self.assertEqual([r.disagreements for r in d.replies], [None, None, [], [], None])
        self.assertEqual(d.path.read_text().count(debate.AGREED_NOTE), 1)
        self.assertTrue(d.finished)

    def test_continues_while_one_ai_still_disagrees(self):
        (self.folder / "agree").write_text("claude")
        d = Debate(Settings("Q?", max_turns=2))
        d.run()
        self.assertEqual(len(d.replies), 5)
        self.assertNotIn(debate.AGREED_NOTE, d.path.read_text())

    def test_a_thread_is_over_when_the_first_or_later_verdicts_match(self):
        for verdicts, over in (("", False), ("w", False), ("ww", True), ("ws", False), ("wss", False),
                               ("wsss", True), ("wsmm", True), ("wsws", False), ("wswss", True)):
            replies = [mock.Mock(data={"status": verdict}) for verdict in verdicts]
            self.assertEqual(debate.same_verdict(replies), over, verdicts)

    def test_disagreements_are_shown_to_you_and_to_the_other_ai(self):
        d = Debate(Settings("Q?", max_turns=2))
        d.run()
        self.assertEqual(["- significant_disagreements:" in r.call.prompt for r in d.replies],
                         [False, False, True, True, False])
        row = r"| it \| costs $5 | claude says $9 |"
        self.assertIn(row, d.replies[3].call.prompt)
        self.assertIn(row, d.path.read_text())
        self.assertEqual(debate.agreed([mock.Mock(disagreements=[])] * 2), True)
        d.replies[2].data["significant_disagreements"] = [
            {"their_position": "none", "my_position": "None."}]
        self.assertEqual(d.replies[2].disagreements, [])  # some models write "none" in the list

    def test_records_how_each_model_was_called(self):
        d = Debate(Settings("Q?", max_turns=1, models={"Codex": "good"}, first_minutes=20))
        d.run()
        first, second, last = [r.call for r in d.replies]
        self.assertEqual([(c.model, c.effort, c.time_limit) for c in (first, second, last)], [
            ("default model", "xhigh", 3600), ("good", "xhigh", 3600), ("default model", "medium", 600)])
        self.assertIn("xhigh", first.command)
        self.assertIn("model_reasoning_effort=xhigh", second.command)
        for call, minutes in ((first, 20), (second, 20), (last, 3)):  # the same for both openings
            self.assertIn(f"about {minutes} minute(s)", call.prompt)
        self.assertEqual(d.settings.target_minutes, 23)  # the openings overlap
        self.assertIn(d.replies[0].caption, d.path.read_text())

    def test_error_keeps_replies_and_can_continue(self):
        d = Debate(Settings("Q?", max_turns=1))
        d.run(on_reply=lambda reply: len(d.replies) == 2 and (self.folder / "fail").touch())
        self.assertIn("out of credits", d.error)
        self.assertEqual(len(d.replies), 2)
        (self.folder / "fail").unlink()
        d.run()
        self.assertTrue(d.finished)

    def test_stop_kills_the_cli_and_can_continue(self):
        (self.folder / "hang").touch()
        d = Debate(Settings("Q?", max_turns=1))
        d.start()
        wait_until(lambda: len(d._processes) == 2)
        self.assertEqual((d.next_title, set(d.active)), ("Replies 1 and 2 of 2", {"Claude", "Codex"}))
        processes = list(d._processes)
        d.stop()
        wait_until(lambda: not d.running)
        self.assertTrue(all(p.poll() is not None for p in processes))
        self.assertIsNone(d.error)
        (self.folder / "hang").unlink()
        d.run()
        self.assertTrue(d.finished)

    def test_codex_errors_are_shown_without_its_log(self):
        log = "web search: oauth\nERROR: Try again at 3:50 PM.\nERROR: Try again at 3:50 PM.\ntokens"
        self.assertEqual(debate.error_text("", log), "ERROR: Try again at 3:50 PM.")
        self.assertEqual(debate.error_text("", "plain problem\n"), "plain problem")

    def test_codex_reports_errors_as_events(self):
        limit = "You’ve hit your usage limit. Try again at 3:50 PM."  # as codex 0.180 prints it
        events = [{"type": "turn.started"}, {"type": "error", "message": limit},
                  {"type": "turn.failed", "error": {"message": limit}}]
        text = debate.error_text("\n".join(map(json.dumps, events)), "Warning: not the reason")
        self.assertEqual(text, limit)
        self.assertIsInstance(debate.cli_error(text), PauseRun)

    # --- Costs ---

    def test_each_reply_and_the_whole_debate_have_a_cost(self):
        d = Debate(Settings("Q?", max_turns=1, models={"Codex": "good"}))
        d.run()
        claude, codex = d.usages[:2]
        self.assertEqual(claude, Usage("Reply 1 of 2", "Claude", "claude-big, claude-small", 33, 33,
                                       44, 0.5))
        self.assertEqual((codex.new_input, codex.cached_input, codex.output), (400, 600, 43))
        self.assertAlmostEqual(codex.cost, 0.3 + 0.125 + 0.06 + 0.215)
        self.assertEqual(d.replies[1].usage, codex)
        self.assertIn("1,043 tokens · API cost $0.70", d.replies[1].caption)
        text = d.path.read_text()
        self.assertIn("<summary>Estimated API cost: $1.70 · 1,263 tokens</summary>", text)
        self.assertIn("| Reply 2 of 2 | Codex | good | 400 | 600 | 43 | $0.70 |", text)
        self.assertIn("| **All steps** | **Claude** |  | 66 | 66 | 88 | $1.00 |", text)
        self.assertIn("| **Total** |  |  | 466 | 666 | 131 | $1.70 |", text)
        costs.download_prices.assert_called_once()

    def test_cursor_cost_uses_the_model_it_reports(self):
        d = Debate(Settings("Q?", max_turns=1, speakers=["Cursor", "Claude"]))
        d.run()
        self.assertEqual(d.usages[0].model, "grok-9")
        # No price for cached input, so it counts as normal input.
        self.assertAlmostEqual(d.usages[0].cost, 0.2 + 0.4 + 0.06)

    def test_unknown_prices_do_not_break_a_debate(self):
        costs.download_prices.side_effect = OSError("offline")
        d = Debate(Settings("Q?", max_turns=1, models={"Codex": "good"}))
        d.run()
        self.assertTrue(d.finished)
        self.assertIsNone(d.usages[1].cost)
        self.assertIn("API cost unknown", d.replies[1].caption)
        self.assertEqual(cost_title(d.usages), "Estimated API cost: at least $1.00 · 1,263 tokens")
        self.assertIn("| Codex | good | 400 | 600 | 43 | unknown |", cost_table(d.usages))

    def test_a_reply_without_token_counts_still_counts(self):
        reply = {"summary": "s", "full_response": "f", "verdict": "v"}
        for speaker, stdout in (("Claude", json.dumps({"structured_output": reply})),
                                ("Codex", json.dumps({"type": "item.completed", "item": {
                                    "type": "agent_message", "text": json.dumps(reply)}}))):
            self.assertIsNone(read_usage("Step", speaker, "m", stdout))
            self.assertEqual(parse_reply(speaker, stdout, REPLY_SCHEMA), reply)

    def test_a_reply_in_the_wrong_format_is_still_paid_for(self):
        d = Debate(Settings("Q?", max_turns=1))
        with mock.patch.object(debate, "parse_reply", side_effect=DebateError("bad format")):
            d.run()
        self.assertEqual((d.error, len(d.replies), len(d.usages)), ("bad format", 0, 2))  # both openings

    def test_small_costs_are_not_shown_as_zero(self):
        self.assertEqual([format_cost(c) for c in (None, 0, 0.004, 0.01, 1234.5)],
                         ["unknown", "$0.00", "under $0.01", "$0.01", "$1,234.50"])

    def test_longer_targets_mean_more_effort(self):
        self.assertEqual([effort_for(m) for m in (1, 5, 10, 30)],
                         ["low", "medium", "high", "xhigh"])

    def test_any_two_ais_can_debate(self):
        for ai_1, ai_2 in (("Cursor", "Claude"), ("Codex", "Cursor")):
            d = Debate(Settings("Q?", max_turns=1, speakers=name_speakers(ai_1, ai_2)))
            d.run()
            self.assertIsNone(d.error)
            self.assertEqual([r.speaker for r in d.replies], [ai_1, ai_2, ai_1])
            self.assertEqual(d.replies[-1].rating, "position changed modestly")

    def test_an_ai_can_debate_itself(self):
        for ai in ("Claude", "Codex", "Cursor"):
            speakers = name_speakers(ai, ai)
            d = Debate(Settings("Q?", max_turns=1, speakers=speakers,
                                models={speakers[0]: "big", speakers[1]: "small"}))
            d.run()
            self.assertIsNone(d.error)
            self.assertEqual([r.speaker for r in d.replies], [f"{ai} 1", f"{ai} 2", f"{ai} 1"])
            self.assertEqual([r.call.model for r in d.replies], ["big", "small", "big"])
            self.assertIn(f"You are {ai} 2, debating a question with {ai} 1", d.replies[1].call.prompt)

    def test_only_cursor_gets_the_format_in_the_prompt(self):
        d = Debate(Settings("Q?", max_turns=1, speakers=["Cursor", "Claude"]))
        d.run()
        self.assertEqual(["JSON Schema" in r.call.prompt for r in d.replies], [True, False, True])

    def test_finds_the_reply_inside_other_text(self):
        good = {"summary": "a {b}", "full_response": "line\n2", "verdict": "v"}
        text = json.dumps(good)
        for reply in (text, f"Done {{x}}.\n```json\n{text}\n```", text.replace("\\n", "\n"),
                      '{"summary": "draft"} ' + text):
            self.assertEqual(find_json(reply, REPLY_SCHEMA), good)
        self.assertIsNone(find_json("no json", REPLY_SCHEMA))
        self.assertIsNone(find_json(json.dumps({**good, "position_change": "a lot"}), FINAL_SCHEMA))

    def test_cursor_models_and_login(self):
        self.assertEqual(cursor_models(), ["grok-9", "other"])
        with mock.patch.object(debate, "run_quick") as run:
            run.return_value.stdout = '{"status": "unauthenticated"}'
            check_logins(["Claude 1", "Claude 2"])  # the others are not in this debate
            with self.assertRaises(PauseRun):
                check_logins(["Cursor", "Claude"])

    def test_app_can_pick_the_same_ai_twice(self):
        app = AppTest.from_file("app.py", default_timeout=15).run()
        app.selectbox[0].set_value("Cursor").run()
        self.assertEqual(app.selectbox[1].options, ["grok-9", "other"])
        app.selectbox[2].set_value("Cursor").run()
        app.selectbox[3].set_value("other")
        self.assertEqual(app.radio[1].options, ["Cursor 1", "Cursor 2"])
        app.number_input[0].set_value(1)
        app.text_area[0].set_value("Q?")
        next(b for b in app.button if b.label == "Start debate").click().run()
        wait_until(lambda: "Final summary" in "".join(
            f.read_text() for f in self.folder.glob("debates/*.md")))
        time.sleep(0.2)
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual([m.avatar for m in app.chat_message], ["🟠", "🔵", "🟠"])
        self.assertEqual([s.value for s in app.selectbox[:4]], ["Cursor", "grok-9", "Cursor", "other"])

    def test_app_shows_both_openings_in_progress(self):
        (self.folder / "hang").touch()
        app = AppTest.from_file("app.py", default_timeout=15).run()
        app.text_area[0].set_value("Q?")
        next(b for b in app.button if b.label == "Start debate").click().run()
        time.sleep(1)
        app.run()
        self.assertFalse(app.exception)
        self.assertIn("**Replies 1 and 2 of 10**", app.info[0].value)
        for speaker in ("Claude", "Codex"):
            self.assertIn(f"\n- {speaker} · ", app.info[0].value)
        next(b for b in app.button if b.label == "Stop").click().run()

    def test_lightest_model(self):
        self.assertEqual(lightest_model("Claude", debate.CLAUDE_MODELS), "haiku")
        self.assertEqual(lightest_model("Codex", ["best", "gpt-6-luna", "gpt-5.6-luna"]), "gpt-6-luna")
        self.assertEqual(lightest_model("Codex", ["best", "other"]), "best")
        self.assertEqual(lightest_model("Cursor", ["grok-9", "luna"]), "grok-9")
        self.assertIsNone(lightest_model("Codex", []))  # its list could not be read

    def shown(self, app):
        """The profile, the models, and the settings that a profile fills in."""
        self.assertFalse(app.exception)
        return (app.radio[0].value, [app.selectbox[1].value, app.selectbox[3].value],
                [n.value for n in app.number_input if "(minutes)" in n.label or "Arguments per" in n.label])

    def test_app_profiles(self):
        app = AppTest.from_file("app.py", default_timeout=15).run()
        self.assertEqual(self.shown(app), ("Default", ["opus", "good"], [10, 3]))
        app.text_area[0].set_value("Tabs or spaces?")
        app.number_input[0].set_value(1)  # turns, which no profile changes
        app.radio[0].set_value("Low effort").run()
        self.assertEqual(self.shown(app), ("Low effort", ["haiku", "new-luna"], [2, 2]))
        app.toggle[0].set_value(True).run()  # subagents
        self.assertEqual(self.shown(app), ("Low effort", ["haiku", "new-luna"], [2, 2, 2]))
        self.assertEqual(next(n.value for n in app.number_input if n.label == "Threads at the same time"), 6)
        app.radio[0].set_value("Default").run()
        self.assertEqual(self.shown(app), ("Default", ["opus", "good"], [5, 10, 3]))
        self.assertEqual(next(n.value for n in app.number_input if n.label == "Threads at the same time"), 6)
        app.radio[0].set_value("Low effort").run()
        app.toggle[0].set_value(False).run()
        app.selectbox[0].set_value("Codex").run()
        self.assertEqual(self.shown(app)[1], ["new-luna", "new-luna"])
        app.selectbox[0].set_value("Claude").run()
        self.assertEqual((app.text_area[0].value, app.number_input[0].value), ("Tabs or spaces?", 1))

        next(n for n in app.number_input if n.label.startswith("Each later")).set_value(4)  # your own change
        app.selectbox[1].set_value("sonnet")
        next(b for b in app.button if b.label == "Start debate").click().run()
        wait_until(lambda: "Final summary" in "".join(
            f.read_text() for f in self.folder.glob("debates/*.md")))
        time.sleep(0.2)
        for page in (app, AppTest.from_file("app.py", default_timeout=15)):  # also after a refresh
            page.run()
            self.assertEqual(self.shown(page), ("Low effort", ["sonnet", "new-luna"], [2, 4]))
        page.radio[0].set_value("Default").run()  # for the next debate
        self.assertEqual(self.shown(page), ("Default", ["opus", "good"], [10, 3]))

    def test_app_shows_the_debate(self):
        app = AppTest.from_file("app.py", default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.number_input[0].value, 5)
        self.assertEqual(app.radio[1].value, "Claude")
        self.assertEqual([s.value for s in app.selectbox[:4]], ["Claude", "opus", "Codex", "good"])

        next(b for b in app.button if b.label == "Start debate").click().run()
        self.assertEqual(app.warning[0].value, "Enter a question first.")

        app.number_input[0].set_value(2)
        app.text_area[0].set_value("Tabs or spaces?")
        next(b for b in app.button if b.label == "Start debate").click().run()
        wait_until(lambda: list(self.folder.glob("debates/*.md"))
                   and "Final summary" in next(self.folder.glob("debates/*.md")).read_text())
        time.sleep(0.2)
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_area[0].value, "Tabs or spaces?")  # inputs are not cleared
        self.assertEqual(app.number_input[0].value, 2)
        self.assertEqual(len(app.chat_message), 5)
        text = [m.value for m in app.markdown]
        self.assertIn(r"claude summary costs \$5 to \~\$10", text)
        self.assertIn("codex full", text)
        self.assertEqual(sum(t.startswith("**Verdict:** ") for t in text), 5)
        self.assertIn(r"**Verdict:** codex says 7/10 for \$5", text)
        self.assertIn("Subagents: off, so nothing was sent.", [c.value for c in app.caption])
        self.assertTrue(any(r"codex says \$9" in t for t in text))
        self.assertEqual(sum("Position changed modestly" in t for t in text), 1)
        table = next(e for e in app.expander if e.label.startswith("Estimated API cost"))
        self.assertEqual(table.label, r"Estimated API cost: \$2.90 · 2,416 tokens")
        self.assertFalse(table.proto.expanded)
        self.assertIn(r"| Reply 2 of 4 | Codex | good | 400 | 600 | 43 | \$0.70 |", table.markdown[0].value)
        next(b for b in app.button if b.label.startswith("Save .md")).click().run()
        saved = next(self.folder.glob("*.md"))
        self.assertIn("codex full", saved.read_text())
        self.assertIn(saved.name, app.success[0].value)
        self.assertTrue(any("QUESTION:\nTabs or spaces?" in c.value for c in app.code))

    def test_a_saved_debate_can_be_loaded_with_its_comment(self):
        debate = Debate(Settings("Tabs or spaces?", max_turns=1))
        debate.run()
        debate.comment = "Check the cost numbers"
        debate.save_session()
        loaded = Debate.load(debate.path)
        self.assertEqual(loaded.settings.question, "Tabs or spaces?")
        self.assertEqual([r.summary for r in loaded.replies], [r.summary for r in debate.replies])
        self.assertEqual(loaded.comment, "Check the cost numbers")
        self.assertTrue(loaded.finished)
        session = list_sessions()[0]
        self.assertEqual((session.question, session.comment, session.can_load),
                         ("Tabs or spaces?", "Check the cost numbers", True))

        st.cache_resource.clear()
        app = AppTest.from_file("app.py", default_timeout=15).run()
        self.assertIn("Check the cost numbers", app.selectbox[-1].value)
        self.assertIn("Check the cost numbers", [c.value for c in app.caption])
        next(b for b in app.button if b.label == "Load session").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_area[0].value, "Tabs or spaces?")
        self.assertEqual(len(app.chat_message), 3)
        self.assertIn("Check the cost numbers", [i.value for i in app.info])

        app.text_area[-1].set_value("Updated note")
        next(b for b in app.button if b.label == "Save session").click().run()
        self.assertEqual(json.loads(debate.path.with_suffix(".json").read_text())["comment"],
                         "Updated note")

    def test_an_older_markdown_debate_can_be_viewed(self):
        folder = self.folder / "debates"
        folder.mkdir()
        path = folder / "2026-12-26_120000_tabs-or-spaces.md"
        path.write_text("# Debate\n\nTabs or spaces?\n\n*Claude: opus*\n\n## Reply 1 of 2: Claude\n\nHello\n")
        session = list_sessions()[0]
        self.assertEqual((session.question, session.can_load), ("Tabs or spaces?", False))
        app = AppTest.from_file("app.py", default_timeout=15).run()
        next(b for b in app.button if b.label == "Load session").click().run()
        self.assertFalse(app.exception)
        self.assertIn("Hello", "\n".join(m.value for m in app.markdown))
        app.text_area[-1].set_value("Old run")
        next(b for b in app.button if b.label == "Save session").click().run()
        self.assertEqual(json.loads(path.with_suffix(".json").read_text())["comment"], "Old run")


if __name__ == "__main__":
    unittest.main()
