#!/usr/bin/env python3
"""Two AIs debate a question, using your CLI logins (no API keys).

App:           .venv/bin/streamlit run app.py
Command line:  python3 debate.py "Postgres or SQLite for a small app?" --max-turns 2
               python3 debate.py "Tabs or spaces?" --ai1 Claude:opus --ai2 Cursor:grok-4.7

Choose any two of Claude, Codex and Cursor, or the same one twice. Each one gets --max-turns
replies. Both write their first one at the same time, without seeing the other's. Then they take turns,
and the one that went first writes a final summary. The debate ends early when neither has a
significant disagreement left.
Every debate is saved in the debates/ folder after each reply.
"""
import argparse
import atexit
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from costs import Usage, cost_markdown, cost_of, cost_title, table

DEBATES_DIR = Path(__file__).resolve().parent / "debates"
AIS = ["Claude", "Codex", "Cursor"]  # Cursor's CLI is the grok command, and Grok is its default
# Aliases for the latest of each. "fable" also works, but needs paid usage credits.
CLAUDE_MODELS = ["opus", "sonnet", "haiku"]
# Part of the name of each AI's lightest models. Cursor offers models of many makers, so it has none.
LIGHT_MODELS = {"Claude": "haiku", "Codex": "luna"}

DEFAULT_INSTRUCTIONS = (
    "Keep your response concise, brief and structured. Use the structure that suits your own "
    "answer best. When you respond to the other AI, say where you disagree and why, and change "
    "your mind if its argument is good."
)

# All can read files on this computer and search the web, but cannot change anything.
READ_ONLY_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"
CURSOR_TOOLS = "read_file,grep,list_dir,web_search,web_fetch"

def object_schema(**properties):
    """Every field is required, so an empty value is "", [] or "none"."""
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def list_of(**properties):
    return {"type": "array", "items": object_schema(**properties)}


def one_of(*values):
    return {"type": "string", "enum": list(values)}


TEXT = {"type": "string"}
# Every reply must have exactly these parts. Claude and Codex enforce this. For Cursor, the prompt asks
# for it and parse_reply() checks it.
REPLY_SCHEMA = object_schema(summary=TEXT, full_response=TEXT, verdict=TEXT)

# How to fill in verdict. Also used by orchestrator.py. A thread has a status instead.
VERDICT_PROMPT = """\
- verdict: your answer to the question as it stands now, in one or two sentences and at most 50 words.
  It is shown above every reply, so that the human can see how your answer evolves. Give the answer
  itself, with its key scores or numbers if there are any, not a comment on {other}'s reply. Do not
  repeat it at the top of the summary."""
LATER_VERDICT_PROMPT = VERDICT_PROMPT + """ Use the same form as your previous verdict, so that they are
  easy to compare. End with what changed since then and why, in a few words, or with "Unchanged."."""

# From its second reply on, each AI also lists what it still disagrees with. See agreed().
DISAGREEMENTS = list_of(their_position=TEXT, my_position=TEXT)
RESPONSE_SCHEMA = object_schema(summary=TEXT, full_response=TEXT, verdict=TEXT,
                                significant_disagreements=DISAGREEMENTS)
# How to fill it in. Also used by orchestrator.py.
DISAGREEMENTS_PROMPT = """\
- significant_disagreements: where you still significantly disagree with {other}, most important first.
  Significant means that settling it would change the conclusion: the recommendation, the ranking of
  the options, or a condition it depends on. A different score or estimate that leads to the same
  conclusion is not significant. For each one, give their_position, and my_position with your main reasons. Write both so
  that they make sense to someone who reads nothing else. Leave out what you now accept, and
  differences in wording or emphasis. If nothing is left, leave the list empty. The debate ends when
  you both do that, one after the other, so do not invent a disagreement to keep it going, and do not
  hide one to be polite."""
# What every reply after the opening ones has to do. Also used by orchestrator.py. The second sentence
# matters: an AI that is only told to be skeptical invents objections.
CHALLENGE_PROMPT = ("Make the strongest honest case that {other}'s conclusion is wrong. Then say "
                    "whether that case succeeds.")

# Shared by ordinary replies, masters and argument threads. Final answers use the existing record.
INVESTIGATION_PROMPT = """\
FOLLOW THE EVIDENCE
- Use the user's standard of proof. If asked for an estimate under a condition, hold that
  condition fixed. Evaluate whether it holds separately if relevant.
- When evidence supports part of a claim, identify the next fact that would connect it to the
  conclusion. Investigate that fact now, even if both sides agree the full claim is uncertain.
  For example, if work recurs, check tenders, site records or case studies for jobs where the
  proposed method solves a costly problem and cases where a cheap alternative already works.
  Estimate the qualifying share only if the evidence supports it.
- When public evidence could help and research is allowed, search for concrete cases and
  counterexamples. If a source is inaccessible, try another independent source. Before deferring
  to private data or interviews, report what you checked, what it establishes and what remains
  unknown. Keep individual examples separate from claims about prevalence."""
AGREED_NOTE = ("The debate ended here, because neither AI listed a significant disagreement in its "
               "latest reply.")
SAME_VERDICT_NOTE = "The thread ended here, because both AIs gave the same verdict."

# The final summary must also rate whether debating was worth it.
RATINGS = ["position not changed", "position changed modestly", "position changed significantly"]
FINAL_SCHEMA = object_schema(summary=TEXT, full_response=TEXT, verdict=TEXT,
                             position_change=one_of(*RATINGS))

# How to fill in position_change. Also used by orchestrator.py.
POSITION_CHANGE_PROMPT = f"""\
The human uses this to decide whether a debate is worth it \
compared to asking a single model, so be strict and honest. "Not changed" is a perfectly good \
result. Compare each model's FIRST reply with its LAST reply before this one, in a table: model, \
opening position, final position, and what changed it (name the argument and the reply it came \
from, or "nothing"). Then give the debate as a whole exactly one rating:
- "{RATINGS[0]}": both models kept their main answer. Choose this if they agreed from the start, \
or only added detail, sources or caveats.
- "{RATINGS[1]}": the main answers stand, but at least one model revised something that affects \
the decision, such as a key number, a condition, a priority or its confidence.
- "{RATINGS[2]}": at least one model dropped, reversed or replaced its main answer.
Politeness such as "good point" is not a change, and neither is anything new in this final reply. \
If you are torn between two ratings, choose the lower one. State the rating, then explain in one \
or two sentences why it is not a different one. Put the same rating in the position_change field."""

FINAL_PROMPT = f"""\
The debate is over. You are now its judge, not a participant. Do not argue further. Your verdict is \
now the conclusion of the whole debate. Write two \
sections, in both the summary and the full response:

1. CONCLUSION: what you both agree on, what is still disputed, and a clear recommendation. Be \
fair to both sides.

2. DID THE DEBATE CHANGE ANYTHING? {POSITION_CHANGE_PROMPT}"""

# How the CLIs word usage limits and login problems. Checked only when a call has failed.
PAUSE_PATTERN = re.compile(
    r"hit your|usage limit|spend limit|usage credits|out of credits|credit balance|quota exceeded|"
    r"too many requests|not logged in|/login|codex login|log in again|sign in again|"
    r"401 unauthorized|failed to authenticate|authentication_error|oauth", re.IGNORECASE)

# Hide every API key from the CLIs, so they can only use your subscription logins.
ENV = {k: v for k, v in os.environ.items()
       if not k.endswith("_API_KEY") and k != "ANTHROPIC_AUTH_TOKEN"}
# Cursor has no flag to ignore your personal setup (MCP servers, rules, hooks), only these.
ENV |= {f"GROK_{app}_{what}_ENABLED": "0" for app in ("CLAUDE", "CURSOR")
        for what in ("AGENTS", "HOOKS", "MCPS", "RULES", "SKILLS")}
ENV |= {"GROK_MANAGED_MCPS_ENABLED": "0", "GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED": "0"}


class DebateError(Exception):
    """A problem to show to the user."""


class PauseRun(DebateError):
    """A usage limit or login problem. Every further call would fail too, until the user acts."""


class Stopped(Exception):
    """The user pressed Stop."""


def name_speakers(ai_1, ai_2):
    """What the two AIs are called in the debate. The same AI twice becomes "Claude 1" and
    "Claude 2"."""
    return [f"{ai_1} 1", f"{ai_2} 2"] if ai_1 == ai_2 else [ai_1, ai_2]


def ai_of(speaker):
    """Which of AIS a speaker is: "Claude 2" is Claude."""
    return speaker.split()[0]


@dataclass
class Settings:
    question: str
    max_turns: int = 5  # replies per model, at most: see agreed()
    first: str = ""  # one of the speakers; empty means the first one
    instructions: str = DEFAULT_INSTRUCTIONS
    models: dict = field(default_factory=dict)  # speaker -> model; missing means the CLI's default
    first_minutes: int = 10
    later_minutes: int = 3
    final_summary: bool = True
    speakers: list = field(default_factory=lambda: name_speakers("Claude", "Codex"))

    def __post_init__(self):
        self.first = self.first or self.speakers[0]

    @property
    def total_replies(self):
        return self.max_turns * 2 + self.final_summary  # True counts as 1

    @property
    def target_minutes(self):
        return self.first_minutes + self.later_minutes * (self.total_replies - 2)  # 1 and 2 overlap


@dataclass
class Call:
    """Exactly how a model was called for one reply."""
    started_at: datetime
    model: str
    effort: str
    minutes: int  # the time target
    time_limit: int  # seconds
    command: list
    prompt: str


@dataclass
class Reply:
    title: str
    speaker: str
    data: dict  # everything the model sent, in the shape of its schema
    seconds: float
    call: Call
    usage: Usage | None = None  # None if the CLI did not report it

    @property
    def summary(self):
        return self.data.get("summary", "")

    @property
    def full_response(self):
        return self.data.get("full_response", "")

    @property
    def verdict_text(self):
        """Its answer in a sentence or two, as Markdown. "" in a thread, which has a status instead, and
        in runs saved before this was added."""
        verdict = self.data.get("verdict", "").strip()
        return verdict and f"**Verdict:** {verdict}"

    @property
    def rating(self):
        """One of RATINGS, only for the final summary."""
        return self.data.get("position_change", "")

    @property
    def disagreements(self):
        """What it still disagrees with, or None if it was not asked, as in an opening reply."""
        items = self.data.get("significant_disagreements")
        return items and [d for d in items if not is_none(d["my_position"])]

    @property
    def disagreements_text(self):
        """The same as Markdown, or "" if it was not asked."""
        if self.disagreements is None:
            return ""
        if not self.disagreements:
            return "**Significant disagreements:** none"
        return "**Significant disagreements**\n\n" + table(
            ["The other AI says", f"{self.speaker} says"],
            [[d["their_position"], d["my_position"]] for d in self.disagreements])

    @property
    def caption(self):
        return (f"{self.call.model} · {self.call.effort} effort · "
                f"called {self.call.started_at:%H:%M:%S} · took {format_time(self.seconds)}"
                + (f" · {self.usage.text}" if self.usage else ""))

    def to_markdown(self):
        status = self.data.get("status")  # only in a thread about one argument
        label = (f"**Verdict: {status}**\n\n" if status else
                 f"{self.verdict_text}\n\n" if self.verdict_text else "")
        if self.rating:
            label += f"**Debate rating: {self.rating}**\n\n"
        disagreements = self.disagreements_text and f"{self.disagreements_text}\n\n"
        return (f"## {self.title}: {self.speaker}\n\n*{self.caption}*\n\n{label}{self.summary}\n\n"
                f"{disagreements}"
                f"<details>\n<summary>Full response</summary>\n\n{self.full_response}\n\n"
                "</details>")


def is_none(text):
    """Models write "none" when a field has nothing in it."""
    return text.strip().strip(".\"'").lower() in ("", "none", "n/a")


def agreed(replies):
    """Whether both AIs, one after the other, had no significant disagreement left. The opening replies
    do not count: neither AI had seen the other one's answer yet."""
    return len(replies) >= 2 and all(reply.disagreements == [] for reply in replies[-2:])


def same_verdict(replies):
    """The same for a thread about one argument, where every reply has a verdict instead of a list of
    disagreements. Here the opening replies do count: two AIs that reach the same verdict separately have
    nothing to debate. If they differ, reply 4 is the next that can end it: only then have both AIs
    answered the other."""
    return (len(replies) >= 2 and len(replies) != 3
            and replies[-1].data["status"] == replies[-2].data["status"])


def is_opening(replies):
    """Whether the next reply is an AI's first one. Both are written at the same time, without seeing the
    other one's, so that whoever goes first does not steer the whole debate."""
    return len(replies) < 2


def opening_prompt(other):
    """Also used by orchestrator.py. The AIs can read files, so hiding a reply is not enough."""
    return (f"{other} is writing its first reply separately, and neither of you sees the other's yet. "
            f"Do not look for it, and do not open any saved debate in {DEBATES_DIR}.")


def debate_over(settings, replies):
    """Whether only the final summary is left."""
    return len(replies) >= settings.max_turns * 2 or agreed(replies)


def effort_for(minutes):
    """Models cannot be told to run for an exact time, but more effort means a longer reply."""
    if minutes <= 2:
        return "low"
    if minutes <= 5:
        return "medium"
    if minutes <= 15:
        return "high"
    return "xhigh"


def time_limit_seconds(minutes):
    """Targets are only a suggestion to the model. This is when we give up on it."""
    return max(10, minutes * 3) * 60


def time_prompt(minutes):
    return (f"TIME TARGET: about {minutes} minute(s), including any research. "
            "Match the depth of your work to that.")


def format_time(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def build_command(speaker, model, effort, schema_path):
    if ai_of(speaker) == "Cursor":
        # It reads the prompt from stdin. MCP tools stay unless they are denied.
        command = ["grok", "-p", "--output-format", "json", "--reasoning-effort", effort,
                   "--sandbox", "read-only", "--permission-mode", "default", "--no-memory",
                   "--no-subagents", "--no-plan", "--no-auto-update", "--tools", CURSOR_TOOLS,
                   "--allow", "Read", "--allow", "Grep", "--allow", "WebFetch",
                   "--allow", "WebSearch", "--deny", "MCPTool", "--deny", "Bash",
                   "--deny", "Edit", "--deny", "Write"]
        return command + (["--model", model] if model else [])
    if ai_of(speaker) == "Claude":
        command = ["claude", "-p", "--setting-sources", "", "--strict-mcp-config",
                   "--disable-slash-commands", "--no-session-persistence",
                   "--tools", READ_ONLY_TOOLS, "--allowedTools", READ_ONLY_TOOLS,
                   "--effort", effort, "--output-format", "json",
                   "--json-schema", schema_path.read_text()]
        return command + (["--model", model] if model else [])
    command = ["codex", "--search", "exec", "--sandbox", "read-only", "--ignore-user-config",
               "--skip-git-repo-check", "--ephemeral", "--color", "never", "--json",
               "-c", f"model_reasoning_effort={effort}", "--output-schema", str(schema_path)]
    return command + (["--model", model] if model else []) + ["-"]


def format_prompt(schema):
    """Shows the model the exact format. Cursor cannot enforce one, so there this is essential."""
    return ("REPLY FORMAT: your final answer must be one JSON object that fits this JSON Schema "
            "exactly, with nothing before or after it. Escape line breaks and quotation marks inside "
            f"strings.\n{json.dumps(schema)}")


def fits(value, schema):
    """Whether a value fits one of our schemas. Extra fields are fine: they are never used."""
    if schema["type"] == "object":
        return isinstance(value, dict) and all(
            name in value and fits(value[name], schema["properties"][name])
            for name in schema["required"])
    if schema["type"] == "array":
        return isinstance(value, list) and all(fits(item, schema["items"]) for item in value)
    return isinstance(value, str) and value in schema.get("enum", [value])


def find_json(text, schema):
    """The last JSON object in the text that fits the schema. Models sometimes write around it."""
    decoder, found, position = json.JSONDecoder(strict=False), None, text.find("{")
    while position != -1:
        try:
            value, end = decoder.raw_decode(text, position)
            found = value if fits(value, schema) else found
        except ValueError:
            end = position + 1
        position = text.find("{", end)
    return found


def codex_events(stdout):
    """What Codex did: one JSON object per line."""
    events = []
    for line in stdout.split("\n"):
        try:
            events.append(json.loads(line))
        except ValueError:
            pass  # not an event
    return [event for event in events if isinstance(event, dict)]


def codex_reply(stdout):
    """The last message, which is the reply. Earlier ones only say what it is doing."""
    messages = [event["item"]["text"] for event in codex_events(stdout)
                if event.get("type") == "item.completed" and event["item"]["type"] == "agent_message"]
    return json.loads(messages[-1] if messages else "")


def read_usage(step, speaker, model, stdout):
    """The tokens and API cost of a call, or None if the CLI did not report them."""
    try:
        if ai_of(speaker) == "Codex":
            used = [e for e in codex_events(stdout) if e.get("type") == "turn.completed"][-1]["usage"]
            cached, written = used["cached_input_tokens"], used.get("cache_write_input_tokens", 0)
            # Its input count includes the other two. The CLIs below keep them apart.
            tokens = {model: (used["input_tokens"] - cached - written, written, cached,
                              used["output_tokens"])}
            cost = None
        else:  # one reply can use several models, such as a small one to read web pages
            data = json.loads(stdout)
            tokens = {name: (used["inputTokens"], used["cacheCreationInputTokens"],
                             used["cacheReadInputTokens"], used["outputTokens"])
                      for name, used in data["modelUsage"].items()}
            cost = data.get("total_cost_usd")  # only Claude reports it
        if not tokens:
            return None
        if cost is None:
            costs = [cost_of(name, *counts) for name, counts in tokens.items()]
            cost = None if None in costs else sum(costs)
        new, written, cached, output = (sum(counts) for counts in zip(*tokens.values()))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None  # never lose a reply because of this
    return Usage(step, speaker, ", ".join(tokens), new + written, cached, output, cost)


def parse_reply(speaker, stdout, schema):
    """Return the whole reply as a dict, from what the CLI printed."""
    try:
        if ai_of(speaker) == "Codex":
            data = codex_reply(stdout)
        else:  # the others wrap the reply in details about the run
            data = json.loads(stdout)
            if data.get("is_error"):
                raise cli_error(f"{speaker} failed:\n{error_text(stdout, '')}")
            data = (find_json(data["result"], schema) if ai_of(speaker) == "Cursor"
                    else data["structured_output"])
        if not fits(data, schema):
            raise ValueError
        data = {name: data[name] for name in schema["required"]}
        for name in {"summary", "full_response"} & data.keys():
            data[name] = data[name].strip()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise DebateError(f"{speaker} did not reply in the expected format:\n{stdout[-1000:]}")
    if not all(data.get(name, "present") for name in ("summary", "full_response")):
        raise DebateError(f"{speaker} returned an empty reply")
    return data


def cli_error(message):
    """The right kind of error for a failed call."""
    return PauseRun(message) if PAUSE_PATTERN.search(message) else DebateError(message)


def error_text(stdout, stderr):
    """The most readable explanation of why a CLI failed."""
    problems = [event.get("message") or (event.get("error") or {}).get("message")
                for event in codex_events(stdout) if event.get("type") in ("error", "turn.failed")]
    if any(problems):
        return "\n".join(dict.fromkeys(filter(None, problems)))  # it often gives the reason twice
    try:
        data = json.loads(stdout)
        return data["result"] if "result" in data else data["message"]  # Claude, Cursor
    except (ValueError, KeyError, TypeError):
        text = (stderr or stdout).strip()
        # Codex prints everything it did, then the reason, often twice.
        errors = dict.fromkeys(re.findall(r"^ERROR: .+", text, re.MULTILINE))
        return "\n".join(errors) or text[-1000:]


def build_prompt(settings, replies):
    """The prompt for the next reply. The models see each other's full responses, not summaries."""
    turn = len(replies)
    over = debate_over(settings, replies)
    # The final summary is written by the one that went first.
    speaker, other = (speaker_for(settings, 0 if over else turn),
                      speaker_for(settings, 1 if over else turn + 1))
    minutes = settings.first_minutes if is_opening(replies) else settings.later_minutes

    parts = [
        f"You are {speaker}, debating a question with {other}, another AI model. "
        "A human is reading along. Do not modify any files.",
        f"QUESTION:\n{settings.question}",
    ]
    if not is_opening(replies):
        parts.append("DEBATE SO FAR (you each wrote your first reply without seeing the other's):"
                     "\n\n" + "\n\n".join(
            f"[{r.title} by {r.speaker}]\n{r.verdict_text}\n\n{r.full_response}\n\n"
            f"{r.disagreements_text}".strip()
            for r in replies))
    if settings.instructions.strip():
        parts.append(f"INSTRUCTIONS FOR EVERY REPLY:\n{settings.instructions.strip()}")
    if is_opening(replies):
        parts.append("This is your opening answer. Answer the question itself, as thoroughly as the "
                     f"time target below allows. {opening_prompt(other)}")
    elif over:
        parts.append(FINAL_PROMPT)
    else:
        parts.append(
            f"YOUR MAIN JOB THIS TURN: {CHALLENGE_PROMPT.format(other=other)}\n\n"
            f"To build it, test the assumptions in {other}'s previous reply. Pick the "
            "ones its conclusion depends on most, including any it did not state. Validate or "
            "challenge each one with evidence: a source, a calculation or a counterexample. If it "
            "cannot be checked, say so. Do not challenge for the sake of it, and do not agree "
            "without checking. Show this as a table: assumption, verdict (validated, challenged or "
            "unverified), evidence. Then say what it changes about your own position, if anything.")
    if not over:
        parts.append(INVESTIGATION_PROMPT)
    parts.append(time_prompt(minutes))
    parts.append(
        "FORMAT: fill in these fields, in Markdown.\n"
        "- summary: what the human reads, usually INSTEAD of the full response. It must stand on "
        "its own: include every key claim, number, disagreement and recommendation, with links "
        "for important sources. Use tables wherever you compare things.\n"
        f"- full_response: your complete reply, with its reasons, evidence and sources. {other} "
        "does not see the summary, so do not refer to it or leave anything out.\n"
        + (VERDICT_PROMPT if is_opening(replies) or over else LATER_VERDICT_PROMPT).format(other=other)
        + ("" if is_opening(replies) or over else
           "\n" + DISAGREEMENTS_PROMPT.format(other=other)))
    return "\n\n".join(parts)


def speaker_for(settings, turn):
    """The two models alternate."""
    return settings.speakers[(settings.speakers.index(settings.first) + turn) % 2]


def run_quick(command):
    """Run a short CLI command that does not involve a model."""
    try:
        return subprocess.run(command, env=ENV, text=True, capture_output=True, timeout=60)
    except FileNotFoundError:
        raise DebateError(f"{command[0]} is not installed or not on your PATH")
    except subprocess.TimeoutExpired:
        raise DebateError(f"{' '.join(command)} did not finish within 60 seconds")


def check_codex_login():
    """Codex can also be logged in with a paid API key. Stop if that is the case."""
    status = run_quick(["codex", "login", "status"])
    if "ChatGPT" not in status.stdout + status.stderr:
        raise PauseRun("Codex is not logged in with ChatGPT, so it might bill an API key. "
                       "Run: codex login")


def check_logins(speakers):
    """Check each AI in the debate once. Claude reports a problem by itself on the first call."""
    ais = {ai_of(speaker) for speaker in speakers}
    if "Codex" in ais:
        check_codex_login()
    if "Cursor" in ais and '"authenticated"' not in run_quick(
            ["grok", "whoami", "--format", "json"]).stdout:
        raise PauseRun("Cursor is not logged in. Run: grok login")


def cursor_models():
    """The models your Cursor login offers, with the default first."""
    result = run_quick(["grok", "models"])
    models = re.findall(r"^ *([-*]) (\S+)", result.stdout, re.MULTILINE)
    if not models:
        raise DebateError(f"Could not list the Cursor models:\n{result.stderr[-1000:]}")
    return [name for mark, name in sorted(models, key=lambda m: m[0] != "*") if name != "default"]


def models_for(ai):
    """The models to offer for one of AIS, best first."""
    return {"Claude": lambda: CLAUDE_MODELS, "Codex": codex_models, "Cursor": cursor_models}[ai]()


def lightest_model(ai, models):
    """The newest light one of models, which are sorted best first, or the first one if there is none."""
    light = LIGHT_MODELS.get(ai)
    return next((model for model in models if light and light in model), models[0] if models else None)


def codex_models():
    """The models your installed Codex CLI offers, best first."""
    result = run_quick(["codex", "debug", "models"])
    try:
        return [m["slug"] for m in json.loads(result.stdout)["models"] if m["visibility"] == "list"]
    except (ValueError, KeyError, TypeError):
        raise DebateError(f"Could not list the Codex models:\n{result.stderr[-1000:]}")


def describe_models(settings):
    return ", ".join(f"{speaker}: {settings.models.get(speaker) or 'default model'}"
                     for speaker in settings.speakers)


def schema_for(settings, replies):
    if debate_over(settings, replies):
        return FINAL_SCHEMA
    return REPLY_SCHEMA if is_opening(replies) else RESPONSE_SCHEMA


def file_name(question):
    """A name for a saved debate, without the extension."""
    slug = re.sub(r"[^a-z0-9]+", "-", question.lower())[:50].strip("-")
    return f"{datetime.now():%Y-%m-%d_%H%M%S}_{slug or 'debate'}"


def write_atomic(path, text):
    """Replace a file in one step, so nobody can read a half-written one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def reply_to_json(reply):
    data = asdict(reply)
    data["call"]["started_at"] = reply.call.started_at.isoformat()
    return data


def reply_from_json(data):
    call = {**data["call"], "started_at": datetime.fromisoformat(data["call"]["started_at"])}
    usage = data.get("usage")  # missing in older runs
    return Reply(**{**data, "call": Call(**call), "usage": usage and Usage(**usage)})


@dataclass
class Session:
    """One saved debate or run, as shown in the list of previous sessions."""
    name: str
    question: str
    comment: str
    kind: str  # "debate" or "run"
    path: Path
    when: datetime
    status: str
    can_load: bool  # False for an older debate that has Markdown only


def session_time(name, path):
    try:
        return datetime.strptime(name[:17], "%Y-%m-%d_%H%M%S")
    except ValueError:
        return datetime.fromtimestamp(path.stat().st_mtime)


def question_from_markdown(text):
    """The question under the title of a saved debate or run."""
    lines = text.splitlines()
    rest = lines[1:] if lines and lines[0].startswith("# ") else lines
    while rest and not rest[0].strip():
        rest = rest[1:]
    question = []
    for line in rest:
        if line.startswith("**Comment:**") or line.startswith("## "):
            break
        if line.startswith("*") and line.endswith("*"):
            break
        question.append(line)
    return "\n".join(question).strip()


def read_comment(path):
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("comment", "")
    except (OSError, ValueError, TypeError, AttributeError):
        return ""


def list_sessions():
    """Saved debates and runs, newest first."""
    if not DEBATES_DIR.exists():
        return []
    sessions = []
    for path in DEBATES_DIR.iterdir():
        if path.name.startswith("."):
            continue
        if path.is_dir() and (path / "state.json").exists():
            sessions.append(_run_session(path))
        elif path.suffix == ".md":
            sessions.append(_debate_session(path))
    return sorted(sessions, key=lambda session: session.when, reverse=True)


def _run_session(folder):
    state = {}
    try:
        state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    question = (state.get("settings") or {}).get("question", "")
    if not question:
        for name in ("final.md", "master.md"):
            file = folder / name
            if file.exists():
                question = question_from_markdown(file.read_text(encoding="utf-8"))
                break
    return Session(folder.name, question, state.get("comment", ""), "run", folder,
                   session_time(folder.name, folder), state.get("status", "saved"), True)


def _debate_session(path):
    text = path.read_text(encoding="utf-8")
    state_path = path.with_suffix(".json")
    can_load = False
    comment = ""
    question = question_from_markdown(text)
    status = "finished" if "## Final summary" in text else "stopped"
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            comment = state.get("comment", "")
            question = (state.get("settings") or {}).get("question") or question
            can_load = "replies" in state and "settings" in state
            if can_load:
                replies = state["replies"]
                status = "finished" if replies and replies[-1].get("data", {}).get(
                    "position_change") else "stopped"
        except (OSError, ValueError, TypeError, AttributeError):
            comment = read_comment(state_path)
    return Session(path.stem, question, comment, "debate", path,
                   session_time(path.stem, path), status, can_load)


def save_comment(path, comment):
    """Store a comment on a session that can only be viewed as Markdown."""
    path = Path(path).with_suffix(".json")
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    data["comment"] = comment
    write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def load_session(session):
    """Open a saved session so the app can show it, and continue it if it is not finished."""
    if session.kind == "run":
        from orchestrator import Run  # imported here, because orchestrator imports this file
        return Run.load(session.path)
    return Debate.load(session.path)


class Job:
    """Work that calls the CLIs and can be stopped and continued.

    run() blocks; start() does the same in the background, for the app. Subclasses do the work in
    play(), and continue from whatever is already finished.
    """

    def __init__(self, settings, name, schema_path):
        self.settings = settings
        self.name = name  # for saved copies, without the extension
        self.error = None
        self.active = {}  # speaker -> the Call in progress. Two during the opening replies.
        self.early_reply = None  # reply 2, if it was finished before reply 1
        self.calls = 0  # how many were made, including failed ones
        self.usages = []  # the Usage of each call that reported one
        self.stopped = False
        self.comment = ""  # a note from you, shown when this session is listed for loading
        self._schema_path = schema_path  # Codex wants the schema as a file
        self._processes = []  # the CLIs running now
        self._thread = None
        self._lock = threading.Lock()  # so Stop cannot slip in just before a CLI starts
        atexit.register(self.stop)  # do not leave a CLI running after we exit

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        """Start, or continue after a stop or an error."""
        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()

    def run(self, on_reply=lambda reply: None):
        """Work until finished, stopped or failed."""
        self.stopped, self.error = False, None
        try:
            check_logins(self.settings.speakers)
            self.play(on_reply)
        except Stopped:
            pass
        except DebateError as e:
            self.error = str(e)
        except Exception as e:  # in a background thread, this would otherwise vanish
            self.error = f"Unexpected {type(e).__name__}: {e}"
        finally:
            self.active = {}

    def play(self, on_reply):
        raise NotImplementedError

    def to_markdown(self):
        raise NotImplementedError

    def save_session(self):
        """Write the files that loading this session later needs."""
        raise NotImplementedError

    def stop(self):
        with self._lock:
            self.stopped = True
            for process in self._processes:
                self._kill(process)

    @staticmethod
    def _kill(process):
        # The CLIs start helper processes of their own, so kill the whole group.
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass  # it ended by itself in the meantime

    def _ask_openings(self, replies, ask, save, on_reply):
        """Get the opening replies that are missing, both at the same time, and add them to replies in
        order. ask(turn) makes the call for reply number turn + 1, in a thread of its own.

        If one fails, the other one is still finished and kept, so Continue only asks for the first."""
        results = queue.Queue()  # so that only this thread changes replies and saves

        def work(turn):
            try:
                results.put((turn, ask(turn), None))
            except Exception as e:
                results.put((turn, None, e))

        missing = [turn for turn in range(len(replies), 2) if turn == 0 or not self.early_reply]
        for turn in missing:
            threading.Thread(target=work, args=(turn,), daemon=True).start()
        problems = []
        for _ in missing:
            turn, reply, problem = results.get()
            if problem:
                problems.append(problem)
                continue
            if turn > len(replies):
                self.early_reply = reply
                added = []
            else:
                added = [reply] + ([self.early_reply] if self.early_reply else [])
                self.early_reply = None
                replies.extend(added)
            save()
            for reply in added:
                on_reply(reply)
        self.usages.sort(key=lambda usage: usage.step)  # nothing else has been asked yet
        if problems:  # a usage limit or login problem first, because that one has to be fixed
            raise next((p for p in problems if isinstance(p, PauseRun)), problems[0])

    def _ask(self, title, speaker, model, minutes, prompt, schema):
        """Make one call and return the Reply."""
        if ai_of(speaker) == "Cursor" and format_prompt(schema) not in prompt:
            prompt = f"{prompt}\n\n{format_prompt(schema)}"
        name = speaker.lower().replace(" ", "_")  # the other AI may be answering too
        schema_path = self._schema_path.with_name(f"{self._schema_path.stem}.{name}.json")
        write_atomic(schema_path, json.dumps(schema))
        try:
            effort = effort_for(minutes)
            call = self.active[speaker] = Call(
                datetime.now(), model or "default model", effort, minutes,
                time_limit_seconds(minutes),
                build_command(speaker, model, effort, schema_path), prompt)
            stdout = self._run_cli(call.command, call.prompt, call.time_limit)
        finally:
            self.active.pop(speaker, None)
            schema_path.unlink(missing_ok=True)
        seconds = (datetime.now() - call.started_at).total_seconds()
        usage = read_usage(title, speaker, call.model, stdout)
        if usage:  # before reading the reply: one in the wrong format has used tokens too
            self.usages.append(usage)
        return Reply(title, speaker, parse_reply(speaker, stdout, schema), seconds, call, usage)

    def _run_cli(self, command, prompt, time_limit):
        with self._lock:
            if self.stopped:
                raise Stopped
            try:
                process = subprocess.Popen(
                    command, env=ENV, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, start_new_session=True)
            except FileNotFoundError:
                raise DebateError(f"{command[0]} is not installed or not on your PATH")
            self.calls += 1
            self._processes.append(process)
        try:
            stdout, stderr = process.communicate(prompt, timeout=time_limit)
        except subprocess.TimeoutExpired:
            self._kill(process)
            process.communicate()
            raise DebateError(f"{command[0]} took longer than {time_limit // 60} minutes")
        finally:
            if process.poll() is not None:  # after Ctrl-C it still runs, and stop() has to find it
                with self._lock:
                    self._processes.remove(process)
        if self.stopped:
            raise Stopped
        if process.returncode != 0:
            raise cli_error(f"{command[0]} failed:\n{error_text(stdout, stderr)}")
        return stdout

    def save_copy(self):
        """Also save the debate next to app.py. Returns where."""
        copy = DEBATES_DIR.parent / f"{self.name}.md"
        copy.write_text(self.to_markdown(), encoding="utf-8")
        return copy


class Debate(Job):
    """Two models take turns. By default they debate a question, and one of them sums it up.

    orchestrator.py also uses it to debate a single argument, with its own folder, prompts and schemas.
    """

    def __init__(self, settings, folder=None, prompt_builder=build_prompt,
                 schema_builder=schema_for):
        name = file_name(settings.question)
        self.path = folder / "debate.md" if folder else DEBATES_DIR / f"{name}.md"
        super().__init__(settings, name, self.path.with_name(f".{self.path.stem}.schema.json"))
        self.replies = []
        self._build_prompt = prompt_builder
        self._schema_for = schema_builder

    @classmethod
    def load(cls, path):
        """Open a saved debate, to view or continue it."""
        path = Path(path)
        if path.suffix == ".json":
            path = path.with_suffix(".md")
        try:
            state = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            debate = cls(Settings(**state["settings"]))
            debate.name = state.get("name", path.stem)
            debate.path = path
            debate._schema_path = path.with_name(f".{path.stem}.schema.json")
            debate.replies = [reply_from_json(r) for r in state["replies"]]
            early = state.get("early_reply")
            debate.early_reply = reply_from_json(early) if early else None
            debate.error = state.get("error")
            debate.calls = state.get("calls", 0)
            debate.usages = [Usage(**u) for u in state.get("usages", [])]
            debate.comment = state.get("comment", "")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise DebateError(f"Cannot open the debate in {path}: {type(e).__name__}: {e}")
        return debate

    @property
    def finished(self):
        if self.settings.final_summary:
            return bool(self.replies and self.replies[-1].rating)
        return len(self.replies) == self.settings.total_replies or same_verdict(self.replies)

    @property
    def _final_is_next(self):
        return self.settings.final_summary and debate_over(self.settings, self.replies)

    @property
    def next_title(self):
        """What comes next, for the human."""
        if self._final_is_next:
            return "Final summary"
        both = not self.replies and not self.early_reply
        number = "Replies 1 and 2" if both else f"Reply {len(self.replies) + 1}"
        return f"{number} of {self.settings.max_turns * 2}"

    def _ask_next(self, replies):
        """Ask for the reply that comes after these."""
        s, final = self.settings, self.settings.final_summary and debate_over(self.settings, replies)
        speaker = speaker_for(s, 0 if final else len(replies))
        title = "Final summary" if final else f"Reply {len(replies) + 1} of {s.max_turns * 2}"
        return self._ask(title, speaker, s.models.get(speaker),
                         s.first_minutes if is_opening(replies) else s.later_minutes,
                         self._build_prompt(s, replies), self._schema_for(s, replies))

    def play(self, on_reply=lambda reply: None):
        """Take turns until finished. Continues from the replies so far."""
        if is_opening(self.replies):
            # An opening prompt does not use the earlier replies, only how many there are.
            self._ask_openings(self.replies, lambda turn: self._ask_next([None] * turn), self.save,
                               on_reply)
        while not self.finished:
            reply = self._ask_next(self.replies)
            self.replies.append(reply)
            self.save()
            on_reply(reply)

    def to_markdown(self):
        s = self.settings
        parts = [f"# Debate\n\n{s.question}"]
        if self.comment:
            parts.append(f"**Comment:** {self.comment}")
        parts.append(f"*{describe_models(s)} · up to {s.max_turns} turns each · {s.first} first*")
        for number, reply in enumerate(self.replies, 1):
            parts.append(reply.to_markdown())
            if agreed(self.replies[:number]):
                parts.append(f"*{AGREED_NOTE}*")
        if not s.final_summary and same_verdict(self.replies):
            parts.append(f"*{SAME_VERDICT_NOTE}*")
        if self.usages and s.final_summary:  # a thread's costs are in the table of its whole run
            parts.append(cost_markdown(self.usages))
        return "\n\n".join(parts) + "\n"

    def save(self):
        write_atomic(self.path, self.to_markdown())
        if self.path.parent == DEBATES_DIR:  # a thread inside a run is loaded with that run
            write_atomic(self.path.with_suffix(".json"),
                         json.dumps(self._state(), indent=2, ensure_ascii=False) + "\n")

    def save_session(self):
        self.save()

    def _state(self):
        return {"name": self.name, "comment": self.comment, "error": self.error,
                "calls": self.calls, "settings": asdict(self.settings),
                "usages": [asdict(u) for u in self.usages],
                "replies": [reply_to_json(r) for r in self.replies],
                "early_reply": self.early_reply and reply_to_json(self.early_reply)}


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def add_ai_arguments(parser):
    """The options to choose the two AIs. Also used by orchestrator.py."""
    for number, default in ((1, "Claude"), (2, "Codex")):
        parser.add_argument(f"--ai{number}", default=default, metavar="AI[:MODEL]",
                            help=f"{', '.join(AIS)}, with a model if you like, such as Claude:opus "
                                 "or Cursor:grok-4.7. Both can be the same.")


def chosen_ais(parser, args):
    """Return (speakers, models) from the command line."""
    ais, models = zip(*[(ai.capitalize(), model) for ai, _, model in
                        (args.ai1.partition(":"), args.ai2.partition(":"))])
    if not set(ais) <= set(AIS):
        parser.error(f"choose from {', '.join(AIS)}")
    speakers = name_speakers(*ais)
    return speakers, dict(zip(speakers, models))


def main():
    parser = argparse.ArgumentParser(description="Two AIs debate a question, taking turns.")
    parser.add_argument("question")
    parser.add_argument("--max-turns", type=positive_int, default=Settings.max_turns,
                        help="replies per model, at most (default: %(default)s)")
    add_ai_arguments(parser)
    parser.add_argument("--first", type=int, choices=[1, 2], default=1,
                        help="which AI goes first (default: %(default)s)")
    parser.add_argument("--instructions", default=DEFAULT_INSTRUCTIONS,
                        help="extra instructions sent with every turn")
    parser.add_argument("--first-minutes", type=positive_int, default=Settings.first_minutes,
                        help="time target for each AI's first reply (default: %(default)s)")
    parser.add_argument("--later-minutes", type=positive_int, default=Settings.later_minutes,
                        help="time target for each later reply (default: %(default)s)")
    args = parser.parse_args()
    speakers, models = chosen_ais(parser, args)

    debate = Debate(Settings(
        question=args.question, max_turns=args.max_turns, first=speakers[args.first - 1],
        instructions=args.instructions, models=models, speakers=speakers,
        first_minutes=args.first_minutes, later_minutes=args.later_minutes))

    def show(reply):
        print(f"\n=== {reply.title}: {reply.speaker} ({reply.caption}) ===\n\n"
              f"{reply.verdict_text}\n\n{reply.summary}\n\n{reply.disagreements_text}".rstrip(),
              flush=True)
        if agreed(debate.replies):
            print(f"\n{AGREED_NOTE}")
        if reply.rating:
            print(f"\nDebate rating: {reply.rating}")

    debate.run(on_reply=show)
    if debate.replies:
        print(f"\nFull responses: {debate.path}")
    if debate.usages:
        print(f"{cost_title(debate.usages)}. You use subscriptions, so this is not a bill.")
    if debate.error:
        sys.exit(debate.error)


if __name__ == "__main__":
    main()
