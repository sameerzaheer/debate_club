"""Streamlit app for debate.py and orchestrator.py. Run with: .venv/bin/streamlit run app.py"""
import re
import shlex
from dataclasses import replace
from datetime import datetime

import streamlit as st

from costs import NOTE, cost_table, cost_title
from debate import (AGREED_NOTE, AIS, RATINGS, Debate, DebateError, Settings, agreed, ai_of,
                    effort_for, format_time, lightest_model, list_sessions, load_session,
                    models_for, name_speakers, save_comment, time_prompt)
from orchestrator import Run, RunSettings, checks_text, dispute_markdown, verdict_label, verdict_path

AVATARS = ["🟠", "🔵"]  # for the first and the second AI
RATING_COLORS = dict(zip(RATINGS, ["gray", "orange", "green"]))
STATUS_COLORS = {"strong_argument": "green", "moderate_argument": "orange", "weak_argument": "red",
                 "unclear": "gray", "disputed": "violet", "running": "blue"}
BOARD_HELP = ("Subagents debate individual arguments in separate threads. Each verdict shows how many "
              "replies the thread took, counting both opening replies. This uses more calls and time.")

# What each profile fills in. You can still change every setting after picking one.
DEFAULT, LOW_EFFORT = "Default", "Low effort"
PROFILES = {
    DEFAULT: {"first_minutes": RunSettings.first_minutes, "later_minutes": RunSettings.later_minutes,
              "arguments_per_master": RunSettings.arguments_per_master,
              "parallel_threads": RunSettings.parallel_threads},
    LOW_EFFORT: {"first_minutes": 2, "later_minutes": 2, "arguments_per_master": 2,
                 "parallel_threads": RunSettings.parallel_threads}}
PROFILE_CAPTIONS = [f"{p['first_minutes']} min for first replies, {p['later_minutes']} min for the rest, "
                    f"{p['arguments_per_master']} arguments per reply, {models} models"
                    for p, models in zip(PROFILES.values(), ("best", "lightest"))]


@st.cache_resource
def shared():
    """Holds the current debate outside the browser session, so a page refresh does not lose it. profile is
    the one it was started with."""
    return {"debate": None, "profile": DEFAULT, "markdown": None, "comment": ""}


@st.cache_data(ttl=600)
def cached_models(ai):
    return models_for(ai)


def escape_markdown(text):
    # Streamlit reads "$5 to $10" as a formula and "~5 to ~10" as strikethrough. Escape both.
    text = re.sub(r"(?<!\\)\$", r"\\$", text)
    return re.sub(r"(?<![\\~])~(?!~)", r"\\~", text)


def show_markdown(text):
    st.markdown(escape_markdown(text))


def avatar(settings, speaker):
    return AVATARS[settings.speakers.index(speaker)]


def ai_picker(number, initial, profile, keep_model, disabled):
    """Choose one of the two AIs and its model. keep_model: start with the model in initial, instead of the
    one that the profile picks."""
    speaker = initial.speakers[number - 1]
    ai = st.selectbox(f"AI {number}", AIS, AIS.index(ai_of(speaker)), disabled=disabled,
                      help="Both can be the same. Cursor runs Grok, unless you pick another model.")
    try:
        options = cached_models(ai)
    except DebateError as e:
        st.error(str(e))
        options = []
    selected = initial.models.get(speaker) if keep_model and ai == ai_of(speaker) else None
    if not selected and profile == LOW_EFFORT:
        selected = lightest_model(ai, options)
    if selected and selected not in options:
        options = options + [selected]  # typed in by hand earlier
    model = st.selectbox(f"AI {number} model", options, options.index(selected) if selected else 0,
                         accept_new_options=True, disabled=disabled,
                         help="Pick one, or type any model name the CLI accepts.")
    return ai, model


def speaker_picker(label, speakers, selected, disabled):
    return st.radio(label, speakers, speakers.index(selected) if selected in speakers else 0,
                    horizontal=True, disabled=disabled)


def is_argument_board(settings):
    # Not isinstance: when a source file changes, Streamlit reloads the classes, and the debate on
    # screen would no longer match them.
    return hasattr(settings, "thread_turns")


def turns_input(initial, disabled):
    return st.number_input("Turns for each AI (maximum)", 1, 20, initial.max_turns, disabled=disabled,
                           help="Each AI writes its first reply without seeing the other one's, so "
                                "with 1 they never respond to each other. The debate ends earlier "
                                "when both AIs, one after the other, have no significant "
                                "disagreement left.")


def debate_inputs(initial, speakers, disabled):
    """The settings that only a debate has."""
    return {
        "max_turns": turns_input(initial, disabled),
        "first": speaker_picker("Who goes first", speakers, initial.first, disabled)}


def argument_board_inputs(initial, speakers, disabled):
    """Settings for subagent threads."""
    def number(label, name, low, high, help=None):
        return st.number_input(label, low, high, getattr(initial, name), help=help,
                               disabled=disabled)

    # If the AIs were changed, use the same place as before: the first or second one.
    moderator = speakers[initial.speakers.index(initial.moderator)]
    values = {
        "max_turns": turns_input(initial, disabled),
        "auto_approve": st.toggle("Automatically approve arguments", initial.auto_approve,
                                  help="Turn this off to edit, remove or add arguments before "
                                       "they are debated, once both AIs have given their first reply.",
                                  disabled=disabled),
        "moderator": speaker_picker("Moderator", speakers, moderator, disabled)}
    with st.expander("Limits"):
        values |= {
            "thread_turns": number("Thread turns for each AI (maximum)", "thread_turns", 1, 10,
                                   help="A thread ends right away if the first verdicts of both "
                                        "AIs are the same. Otherwise it ends from reply 4 on, "
                                        "as soon as their latest verdicts match."),
            "parallel_threads": number("Threads at the same time", "parallel_threads", 1, 10),
            "arguments_per_master": number("Arguments per reply (maximum)", "arguments_per_master", 1, 20,
                                           help="How many arguments an AI may list in a reply. "
                                                "Disagreements and missing arguments come on top. "
                                                "All of them are debated before the next reply, until "
                                                "a total limit is reached."),
            "max_arguments": number("Total arguments", "max_arguments", 1, 100),
            "thread_words": number("Words per thread reply", "thread_words", 50, 2000),
            "max_calls": number("Total CLI calls", "max_calls", 3, 1000,
                                help="The moderator can use one spare call per round to summarize "
                                     "all disputed arguments, with a one-minute target.")}
    return values


def ask_settings(initial, disabled):
    """Draw the inputs, filled in from initial. Returns the settings, or None if Start was not pressed,
    and the profile."""
    with st.sidebar:
        st.header("Settings")
        started_with = shared().get("profile", DEFAULT)
        profile = st.radio("Profile", list(PROFILES), list(PROFILES).index(started_with),
                           captions=PROFILE_CAPTIONS, disabled=disabled,
                           help="Fills in the settings below. You can still change them.")
        switched = profile != started_with  # if not, keep the settings of the debate on screen
        board = st.toggle("Subagents", is_argument_board(initial), help=BOARD_HELP,
                          disabled=disabled)
        kind = RunSettings if board else Settings
        if is_argument_board(initial) != board:  # keep what both kinds have in common
            initial = kind(initial.question, instructions=initial.instructions,
                           models=initial.models, first_minutes=initial.first_minutes,
                           later_minutes=initial.later_minutes, speakers=initial.speakers)
            if board:
                initial.arguments_per_master = PROFILES[profile]["arguments_per_master"]
        if switched:
            initial = replace(initial, **{name: value for name, value in PROFILES[profile].items()
                                          if hasattr(initial, name)})

        ai_1, model_1 = ai_picker(1, initial, profile, not switched, disabled)
        ai_2, model_2 = ai_picker(2, initial, profile, not switched, disabled)
        speakers = name_speakers(ai_1, ai_2)

        st.subheader("Turns")
        inputs = debate_inputs if kind is Settings else argument_board_inputs
        values = inputs(initial, speakers, disabled)

        st.subheader("Time targets")
        time_help = ("A suggestion, not a guarantee. It sets the model's effort level and is "
                     "mentioned in the prompt. A reply is only cut off at 3x the target "
                     "(at least 10 minutes).")
        first_minutes = st.number_input("First reply of each AI (minutes)", 1, 60,
                                        initial.first_minutes, help=time_help, disabled=disabled)
        later_minutes = st.number_input("Each later reply (minutes)" if kind is Settings else
                                        "Later replies and argument preparation (minutes)", 1, 60,
                                        initial.later_minutes, help=time_help, disabled=disabled)
        st.caption(f"Effort: **{effort_for(first_minutes)}** first, "
                   f"then **{effort_for(later_minutes)}**")
        show_previous_sessions(disabled)

    question = st.text_area("Initial question", initial.question, height=200, disabled=disabled,
                            placeholder="What should they debate?")
    with st.expander("Additional instructions, sent every turn" if kind is Settings else
                     "Additional instructions, for the masters only"):
        instructions = st.text_area("Additional instructions", initial.instructions, height=130,
                                    label_visibility="collapsed", disabled=disabled)

    settings = kind(question.strip(), instructions=instructions,
                    models=dict(zip(speakers, (model_1, model_2))), speakers=speakers,
                    first_minutes=first_minutes, later_minutes=later_minutes, **values)
    pressed = st.button("Start debate", type="primary", disabled=disabled)
    if kind is Settings:
        st.caption(f"At most {settings.max_turns * 2} replies and a final summary, "
                   f"roughly {settings.target_minutes} minutes at your time targets.")
    else:
        st.caption(f"At most {settings.longest_run} calls and roughly {settings.longest_minutes} "
                   "minutes at your time targets.")
    if pressed and not settings.question:
        st.warning("Enter a question first.")
        return None, profile
    return settings if pressed else None, profile


@st.fragment(run_every=1)
def show_progress(debate, replies_shown):
    """Refreshes itself every second. Redraws the whole page only when something changed."""
    if not debate.running or len(debate.replies) != replies_shown:
        st.rerun()
    show_status(debate, f"**{debate.next_title}**\n\n- " + "\n- ".join(describe_calls(debate)))


def describe_calls(job):
    """One text for each call in progress. There are two during the opening replies."""
    calls = dict(job.active)  # the background thread may change it while we draw
    return [f"{speaker} · {describe_call(call)}" for speaker, call in calls.items()] or ["starting"]


def describe_call(call):
    seconds = (datetime.now() - call.started_at).total_seconds()
    return (f"{call.model}, {call.effort} effort · called {call.started_at:%H:%M:%S} · "
            f"{format_time(seconds)} (target {call.minutes}:00)")


def show_status(job, text):
    """What is happening now, next to a Stop button."""
    status, button = st.columns([5, 1])  # aligned at the top, so Stop does not move around
    status.info(text)
    if button.button("Stop", disabled=job.stopped, width="stretch"):
        job.stop()


def show_stopped(job, next_step):
    if job.error:
        st.error("The debate stopped because of an error. Replies so far are kept.")
        st.code(job.error, language=None)
    else:
        st.warning("Stopped. Replies so far are kept.")
    if st.button(f"Continue from {next_step}"):
        job.start()
        st.rerun()


def session_label(session):
    question = " ".join(session.question.split())[:50] or session.name
    comment = f" · {session.comment}" if session.comment else ""
    return f"{session.when:%Y-%m-%d %H:%M:%S} · {question}{comment}"


def show_previous_sessions(disabled):
    """List saved sessions, with comments, and load the one you pick."""
    st.subheader("Previous sessions")
    sessions = list_sessions()
    if not sessions:
        st.caption("No saved sessions yet.")
        return
    labels = [session_label(session) for session in sessions]
    choice = st.selectbox("Saved session", labels, label_visibility="collapsed",
                          disabled=disabled, help="Comments you saved with a session are shown here.")
    session = sessions[labels.index(choice)]
    if session.comment:
        st.caption(session.comment)
    else:
        st.caption("No comment")
    if not session.can_load:
        st.caption("This older session can be viewed as Markdown. It cannot be continued.")
    if st.button("Load session", disabled=disabled, width="stretch"):
        try:
            if session.can_load:
                shared()["debate"] = load_session(session)
                shared()["markdown"] = None
                shared()["comment"] = shared()["debate"].comment
            else:
                shared()["debate"] = None
                shared()["markdown"] = session.path.read_text(encoding="utf-8")
                shared()["comment"] = session.comment
                shared()["markdown_path"] = session.path
        except (DebateError, OSError) as e:
            st.error(str(e))
            return
        st.rerun()


def show_save_buttons(job):
    comment = st.text_area("Comment", job.comment, height=80,
                           help="Shown when you look through previous sessions to load one.")
    with st.container(horizontal=True):
        save_session = st.button("Save session")
        save = st.button("Save .md to app folder")
        st.download_button("Download .md", job.to_markdown(), f"{job.name}.md",
                           "text/markdown", on_click="ignore")
    if save_session:
        job.comment = comment.strip()
        job.save_session()
        st.rerun()
    if save:
        job.comment = comment.strip()
        job.save_session()
        st.success(f"Saved to `{job.save_copy()}`")


def show_markdown_session():
    """An older debate that has Markdown only."""
    st.divider()
    comment = shared().get("comment", "")
    if comment:
        st.info(comment)
    show_markdown(shared()["markdown"])
    path = shared().get("markdown_path")
    if path:
        note = st.text_area("Comment", comment, height=80,
                            help="Shown when you look through previous sessions to load one.")
        if st.button("Save session"):
            save_comment(path, note.strip())
            shared()["comment"] = note.strip()
            st.rerun()


def show_call(reply):
    """One small line about the call, with everything else behind a click."""
    call = reply.call
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(escape_markdown(reply.caption), width="content")
        with st.popover("Call details", type="tertiary"):
            st.markdown(f"""
| What | Controlled by | Value |
|---|---|---|
| Thinking | Model setting | `{call.effort}` effort, from the {call.minutes}-minute target |
| Time | Prompt | "{time_prompt(call.minutes)}" |
| Length | Prompt | Your additional instructions. There is no word limit. |
| Cut-off | This app | Stopped if not done after {call.time_limit // 60} minutes |

Called {call.started_at:%Y-%m-%d %H:%M:%S}, took {format_time(reply.seconds)}.
""")
            st.caption("Command")
            st.code(shlex.join(call.command), language=None, wrap_lines=True)
            st.caption("Full prompt")
            st.code(call.prompt, language=None, wrap_lines=True, height=300)


def show_reply(reply, settings):
    with st.chat_message(reply.speaker, avatar=avatar(settings, reply.speaker)):
        st.markdown(f"#### {reply.title}: {reply.speaker}")
        show_call(reply)
        if reply.verdict_text:
            show_markdown(reply.verdict_text)
        if reply.rating:
            st.badge(reply.rating.capitalize(), color=RATING_COLORS[reply.rating])
        show_markdown(reply.summary)
        if reply.disagreements_text:
            show_markdown(reply.disagreements_text)
        with st.expander("Full response"):
            show_markdown(reply.full_response)


def show_costs(job):
    """What the calls would have cost with API keys, collapsed."""
    usages = getattr(job, "usages", [])  # missing if it started before this was added
    if usages and not job.running:
        with st.expander(escape_markdown(cost_title(usages))):
            show_markdown(cost_table(usages))
            st.caption(NOTE)


def show_debate(debate):
    replies = list(debate.replies)  # the background thread may add one while we draw
    st.divider()
    for number, reply in enumerate(replies, 1):
        show_reply(reply, debate.settings)
        if not reply.rating:
            st.caption("Subagents: off, so nothing was sent.")
        if agreed(replies[:number]):
            st.info(AGREED_NOTE)

    if debate.running:
        show_progress(debate, len(replies))
    elif not debate.finished:
        show_stopped(debate, debate.next_title.lower())
    show_costs(debate)

    if debate.comment:
        st.info(debate.comment)
    if replies:
        show_save_buttons(debate)
        st.caption(f"Auto-saved after every reply to `{debate.path}`")


# --- Subagents ---

@st.fragment(run_every=1)
def show_run_progress(run, version_shown):
    """Refreshes itself every second. Redraws the whole page only when something changed."""
    if not run.running or run.version != version_shown:
        st.rerun()
    threads = dict(run.threads)  # the background thread may change it while we draw
    lines = [f"**{run.step or 'Starting'}** · {run.calls_used} of at most "
             f"{run.settings.max_calls} calls used"]
    if threads:
        lines += [f"- Argument {number}, {thread.next_title.lower()}: {text}"
                  for number, thread in sorted(threads.items()) if not thread.finished
                  for text in describe_calls(thread)]
    else:
        lines += [f"- {text}" for text in describe_calls(run)]
    show_status(run, "\n\n".join(lines[:1]) + "\n\n" + "\n".join(lines[1:]))


def show_approval(run):
    """Let the user change the new arguments before they are debated."""
    st.info("**Review the arguments before the threads start.** Double-click a cell to edit it. To "
            "delete an argument, click the box to the left of it and press Delete. To add one, click + "
            "above the table and fill in the new row. Debaters see only the argument, its claim "
            "details, context and evidence, and the question.")
    with st.form("approval"):
        rows = st.data_editor(
            [{name: argument.get(name, "") for name in ("id", "argument", "claim_details",
                                                         "context", "evidence")}
             for argument in run.open_arguments()]
            or [{"id": None, "argument": "", "claim_details": "", "context": "", "evidence": ""}],
            num_rows="dynamic", hide_index=True, width="stretch", row_height=90,
            column_config={"id": st.column_config.TextColumn("Number", disabled=True, width="small"),
                           "argument": st.column_config.TextColumn("Argument", width="large"),
                           "claim_details": st.column_config.TextColumn("Claim details", width="large"),
                           "context": st.column_config.TextColumn("Context", width="large"),
                           "evidence": st.column_config.TextColumn("Reasoning and evidence",
                                                                   width="large")})
        if st.form_submit_button("Approve and start the threads", type="primary"):
            run.approve(rows)
            run.start()
            st.rerun()


def show_argument(run, argument, place):
    """place: the tab, because the same argument can be on the page twice."""
    color = STATUS_COLORS.get(argument["status"], "gray")
    label = f":{color}-badge[{verdict_label(argument)}] **{argument['id']}** "
    with st.expander(label + escape_markdown(argument["argument"])):
        key = f"{run.name}-{place}-{argument['id']}"
        claim = argument.get("claim_details", "")
        long_claim = len(claim.split()) > 40  # older debates can have several paragraphs
        if claim and not long_claim:
            show_markdown(claim)
        if summary := dispute_markdown(argument):
            show_markdown(summary)
        for speaker, status, summary in run.verdicts(argument):
            rating = status.removesuffix("_argument").capitalize()
            show_markdown(f"{avatar(run.settings, speaker)} **{speaker} — {rating}**  \n{summary}")
        if path := verdict_path(argument):
            show_markdown(f"**Verdict after each reply:** {path}")
        if argument["note"]:
            show_markdown(f"**Note:** {argument['note']}")
        details = [f"After reply {argument['reply']}"]
        if argument["source"] != "closing review":
            details.append(f"raised by {argument['raised_by']}")
        details.append(argument["source"])
        if argument["reopens"]:
            details.append(f"reopens {argument['reopens']}")
        st.caption(" · ".join(details))
        background = [("Claim details", claim if long_claim else ""), ("Context", argument["context"]),
                      ("Source checks", checks_text(argument.get("source_checks", []))),
                      ("Evidence", argument.get("evidence")), ("New evidence", argument["new_evidence"])]
        if any(text for _, text in background) and st.toggle(
                "Show details and evidence", key=f"{key}-evidence"):
            with st.container(border=True):
                for title, text in background:
                    if text:
                        show_markdown(f"**{title}**\n\n{text}")
        thread = run.folder / argument["folder"] / "debate.md"
        if thread.exists() and st.toggle("Show the full thread", key=key):
            with st.container(border=True):
                show_thread(thread.read_text(encoding="utf-8"))


def show_thread(text):
    """Show a saved thread, without its title and the HTML that folds full responses."""
    for reply in re.split(r"\n## (?=Reply \d+ of )", text)[1:]:
        reply = re.sub(r"</?details>\n*", "", reply)
        show_markdown("#### " + re.sub(r"<summary>(.*?)</summary>", r"**\1**", reply))


def show_run(run):
    version = run.version  # read it first, so a change while we draw triggers another redraw
    st.divider()
    with st.container():  # always there, so the tabs below keep their place and their selection
        if run.running:
            show_run_progress(run, version)
        elif run.awaiting_approval:
            show_approval(run)
        elif not run.finished:
            show_stopped(run, "where it stopped")

    masters, board, final = st.tabs(["Master agent", "Subagents", "Final answer"])
    with masters:
        for turn, reply in enumerate(list(run.master_replies), 1):
            show_reply(reply, run.settings)
            with st.container(border=True):  # what happened before the next reply
                show_markdown(run.board_note(turn))
                for argument in run.sent_after(turn):
                    show_argument(run, argument, "debate")
        if not run.master_replies:
            st.caption("The masters' answers appear here.")
    with board:
        for argument in list(run.arguments):
            show_argument(run, argument, "board")
        if not run.arguments:
            st.caption("Arguments appear here once the moderator has chosen them.")
        calls = run.moderator_replies + getattr(run, "dispute_replies", [])
        if getattr(run, "closing_review", None):
            calls.append(run.closing_review)
        for reply in sorted(calls, key=lambda r: r.call.started_at):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{reply.title}**", width="content")
                show_call(reply)
        if run.skipped:
            st.subheader("Merged or not opened")
            st.dataframe([{"Reply": s["reply"], "Argument": s["argument"], "Why not": s["reason"]}
                          for s in run.skipped], hide_index=True, width="stretch", row_height=70,
                         column_config={"Reply": st.column_config.NumberColumn(width="small"),
                                        "Argument": st.column_config.TextColumn(width="large"),
                                        "Why not": st.column_config.TextColumn(width="large")})
    with final:
        # A run that started before both AIs wrote one has a single final_reply instead.
        answers = (list(run.final_replies) if hasattr(run, "final_replies") else
                   [run.final_reply] if run.final_reply else [])
        for reply in answers:
            show_reply(reply, run.settings)
        if not answers:
            st.caption("The final answers of both AIs appear here.")
        show_costs(run)

    if run.comment:
        st.info(run.comment)
    if run.master_replies:
        show_save_buttons(run)
        st.caption(f"Auto-saved after every step to `{run.folder}`")


st.set_page_config(page_title="Debate Club", page_icon="💬", layout="wide")
st.title("Debate Club")

current = shared()["debate"]
# Fill the inputs from the current debate, so starting or refreshing does not clear them.
new_settings, new_profile = ask_settings(current.settings if current else Settings(question=""),
                                         disabled=current is not None and current.running)
if new_settings:
    try:
        job = Run if is_argument_board(new_settings) else Debate
        current = shared()["debate"] = job(new_settings)
    except DebateError as e:  # the limits do not fit together
        st.warning(str(e))
        st.stop()
    shared()["profile"] = new_profile
    shared()["markdown"] = None
    current.start()
    st.rerun()  # redraw with the inputs disabled
if current and is_argument_board(current.settings):
    show_run(current)
elif current:
    show_debate(current)
elif shared().get("markdown"):
    show_markdown_session()
