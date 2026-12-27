# Debate Club

Ask a question, and two AIs debate it in turns. At the end, one of them writes a final summary with
what they agree on, what is still disputed, and a recommendation.

Choose any two of **Claude**, **Codex** and **Cursor** (which runs Grok). You can also choose the same
one twice, and it debates itself.

The **Subagents** switch at the top of the sidebar chooses how thorough it is:

| Subagents | What happens | Good for |
|---|---|---|
| **Off** | Both AIs answer separately, then challenge each other, then one sums it up | Quick questions |
| **On** | After each reply, separate threads debate the arguments it depends on, and both AIs use the results from their second reply on | Bigger decisions that rest on several facts and judgements |

Under every reply you can see whether anything was sent to subagents. The next sections apply to both.
See [Subagents](#subagents) for what the switch adds.

It uses your Claude, ChatGPT and Cursor **subscription logins**, not API keys.

## Setup

You need [uv](https://docs.astral.sh/uv/) and the command-line tools of the AIs you
want to use, logged in:

| Tool | Log in with | Check with |
|---|---|---|
| Claude Code | `claude auth login` | `claude auth status` |
| Codex | `codex login` (choose ChatGPT) | `codex login status` |
| Cursor (the `grok` command) | `grok login` | `grok whoami` |

Then, in this folder:

```bash
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

## Run the app

```bash
.venv/bin/streamlit run app.py
```

It opens at http://localhost:8501, and only this computer can reach it.

## Settings

Pick a **profile** at the top of the sidebar. It fills in the settings below it, and you can still change
each one. Settings that are not in this table stay as they are.

| | Default | Low effort |
|---|---|---|
| Time target for first replies | 10 minutes | 2 minutes |
| Time target for everything else | 3 minutes | 2 minutes |
| Arguments per reply, so how many threads follow each one (Subagents only) | 5 | 2 |
| Threads at the same time (Subagents only) | 6 | 6 |
| Claude model | `opus` | `haiku` |
| Codex model | First in its list | The newest `luna` in its list |
| Cursor model | Its default | Its default |

| Setting | Default | What it does |
|---|---|---|
| AI 1, AI 2 | Claude, Codex | Who debates. The same one twice is called, for example, Claude 1 and Claude 2. |
| AI 1 model, AI 2 model | First in each list | Pick one, or type any model name the CLI accepts |
| Initial question | none | What to debate. The only required setting. |
| Turns for each AI (maximum) | 5 | 5 each means up to 10 replies, plus the final summary. It can end earlier, see below. |
| Who goes first | AI 1 | This one also writes the final summary |
| Additional instructions | Be concise, structured, say where you disagree and why | Sent with every turn |
| First reply of each AI (minutes) | 10 | Time target for both opening replies. Raise it for deep research. |
| Each later reply (minutes) | 3 | Time target for every other reply, including the final summary |

### Debating itself

| Pair | Good for | Watch out for |
|---|---|---|
| Two different AIs | Most questions. They have different blind spots. | |
| The same AI, two models | Comparing, say, Opus with Sonnet | They share many blind spots |
| The same AI and model | When you have only one subscription | They agree more easily, so agreement is weaker evidence |

### When a debate ends

From its second reply on, each AI lists where it still **significantly disagrees** with the other one.
You see this list under its summary. Significant means that settling it would change the conclusion: the
recommendation, the ranking, or a condition it depends on. A slightly different score does not count.

| What happens | Result |
|---|---|
| Both list nothing, one after the other | The main exchange ends |
| Only one of them lists nothing | It goes on |
| The maximum number of turns is reached | It ends, even if they still disagree |

With **Subagents** enabled, the moderator checks for unresolved issues before the final answers,
even when the two AIs agree. Without subagents, the final summary follows the exchange directly.

The two opening replies do not count, because neither AI had seen the other one's answer yet. So the
earliest a debate can end is after reply 4, also when both openings say the same. Two AIs can share a
blind spot, so each one has to challenge the other at least once.

### How time targets work

A model can't be told to run for an exact time, so a target is a **guide, not a guarantee**.
It is mentioned in the prompt, and it sets the model's effort level:

| Target | Effort |
|---|---|
| Up to 2 minutes | low |
| 3 to 5 minutes | medium |
| 6 to 15 minutes | high |
| Over 15 minutes | xhigh |

A reply is cut off at 3x its target, or at 10 minutes if that is longer.

## How a debate works

```
             1. Answer separately          2. Challenge each other

Question --> Reply 1: AI 1  --+
                              +--> Reply 3: AI 1 --> Reply 4: AI 2 --> ... --> Final summary
Question --> Reply 2: AI 2  --+                                                (by whoever went first)
```

| Reply | What the AI sees | Its job |
|---|---|---|
| 1 and 2 | Only the question | Give its own answer, so that whoever goes first does not steer the debate |
| 3 and later | The full response of every earlier reply | Challenge the other AI's conclusion |

Replies 1 and 2 are written **at the same time**, because neither needs the other. If one of them fails,
the other one is still finished and kept, and Continue asks only for the one that is missing.

With 1 turn for each AI, there are only the two separate answers, and they never respond to each other.

Every reply has three parts:

| Part | Who reads it |
|---|---|
| Verdict | You and the models. The AI's answer in one or two sentences, at the top of every reply. From its second reply on, it also says what changed since its last one. |
| Summary | You. Shown by default, and detailed enough to stand on its own. |
| Full response | The models. You can expand it under each summary. |

The small line above each summary shows the model, its effort level, when it was called, how long it
took, its tokens and its [API cost](#what-it-would-have-cost). Click **Call details** next to it for the exact command and prompt.

From reply 3 on, every reply has one main job: make the strongest honest case that the other AI's
conclusion is wrong, and then say whether that case succeeds. The second part matters, because an AI that
is only told to be skeptical invents objections. To build the case, it tests the assumptions in the other
AI's previous reply, and marks each one as validated, challenged or unverified, with evidence.

### Was the debate worth it?

The final summary compares each model's first reply with its last one, and rates the debate:

| Rating | Meaning |
|---|---|
| Position not changed | Both kept their main answer, or agreed from the start |
| Position changed modestly | The main answers stand, but a key number, condition or priority was revised |
| Position changed significantly | At least one model dropped, reversed or replaced its main answer |

When torn, it picks the lower rating. The judge is the model that went first, so it is also rating
itself. With Subagents enabled, both AIs give a rating. To list the ratings of all saved debates:

```bash
grep -r "Debate rating" debates
```

## What it would have cost

You pay for subscriptions, not for each call. The app still estimates what the same calls would have
cost with API keys:

| Where | What you see |
|---|---|
| Above each reply | Its tokens and API cost |
| Under the final summary or final answers | A table of every step, with a total for each AI. Click to open it. |
| Saved files | The same table, in the debate's `.md` file or in `final.md` |
| Command line | The total, at the end |

The numbers come from the command-line tools, not from the models. A model cannot see how many tokens
it used, so it would have to guess.

| AI | Tokens | Price |
|---|---|---|
| Claude | Reported by its CLI | Reported by its CLI |
| Codex, Cursor | Reported by their CLIs | List prices from [models.dev](https://models.dev), downloaded once a day |

It is an estimate:

- Calls that were stopped or crashed are not counted, because they report no tokens.
- For Codex and Cursor, web search fees and surcharges for very long prompts are not counted.
- "Unknown" means that the model has no public price, or that the prices could not be downloaded. A
  total with an unknown part says "at least".
- On the command line, Codex does not say which model it used unless you choose one, such as
  `--ai2 Codex:gpt-6.2-sol`. Without that, its cost is unknown.

## Subagents

```
Reply 1: AI 1 answers alone --+
                              +--> moderator --> threads --> results
Reply 2: AI 2 answers alone --+   (merges both)                |
                                                               v
      Final answers <-- ... <-- threads <-- moderator <-- Reply 3: AI 1 sees everything
```

| Who | Does what |
|---|---|
| **Masters** (AI 1 and AI 2) | Answer the question, and list the arguments their answer depends on, with the evidence for each |
| **Moderator** | Merges arguments that make the same point, rewrites each as its strongest realistic version in neutral words, and picks the evidence that goes with each. It [cannot reject one](#what-the-moderator-may-do). |
| **Threads** (AI 1 and AI 2 again) | Debate one argument. They are never told who made it or why it matters |
| **Masters** again | Each write their own final answer from the debate and subagent results |

Each master's first reply is written without seeing the other one's answer or subagent results. From reply 3 on,
a master sees every earlier reply and the results of all threads so far, and has to challenge the other
one's conclusion. Replies 1 and 2 are written at the same time, and the moderator waits for both. The AIs
answered separately, so they often need the same things checked, and those become one argument. Under each reply you see
how many arguments were sent and what came back. Click an argument for the verdicts and the full
thread.

The masters are asked to compare plausible outcomes before proposing a check. What would change
in the answer, a necessary condition, their confidence or the user's next step? They can propose
no arguments if none qualify. If only wording or ratings differ, they should use the facts they
agree on and move on. If evidence is unavailable, they should explain how that limits the answer.

When a source supports only part of a claim, the debaters are asked to investigate the next
fact that could change the answer. For example, an annual inspection schedule establishes how
often work recurs. Tenders and site reports may show which inspections require costly access.
Individual examples can establish that the problem exists while leaving its frequency uncertain.
If you ask for an estimate assuming a method is accepted, they evaluate acceptance separately.
This also applies when Subagents is off.

### Closing review

After agreement or the turn limit, the moderator checks the latest positions, shared assumptions,
subagent findings, outstanding questions and skipped suggestions. An issue gets a thread if it could
change the answer and further investigation could clarify it. For example, a debate about the cost
of permits might never establish whether the proposed job is eligible for a permit.

This review runs once. Both masters receive its results before writing their independent final
answers. The app reserves both final calls and flags checks it could not run. A stopped run keeps
the completed review and resumes unfinished threads.

The **Final answer** tab shows the final answers of both AIs, one below the other. Neither AI is shown
the other one's final answer, so it cannot simply repeat it. Each one also gives its own
[debate rating](#was-the-debate-worth-it), and the two can differ.

Each headline states one claim in plain English, ideally in 15 words or fewer.
**Claim details** gives the reason and any essential assumptions in up to 40 words.
Threads judge the two together. Open **Show details and evidence** for context, calculations,
sources and longer claims from older runs. **Show the full thread** opens the complete exchange.

When verdicts differ at the end, the moderator summarizes the disagreement, what both sides accept
and what would settle it. A small table can show how different assumptions affect the result.
These summaries appear in the Subagents tab and in Markdown exports. The masters still get each debater's
own verdict and explanation. Saved debates without a summary keep their original wording.

### Source checks

Masters and subagents record the status of each decisive input separately from the argument verdict.

| Input | Meaning |
|---|---|
| Verified | The model reports checking the exact fact against a primary source. The app requires a direct URL cited in the full reply and a description of the supporting passage. |
| Unverified | The model could not confirm the reported fact or omitted the required citation details. |
| Assumed | An estimate or scenario input. |
| Calculated | A result derived from other inputs. The inputs keep their own status. |

Open **Show details and evidence** to see a thread's checks. Later replies and both final writers
receive the checks alongside the argument summaries. The app carries unresolved assumptions from
the arguments the answer relies on into **Evidence limits**. It also corrects explicit labels such
as “sourced $1,916/ha” in master answers when the recorded input has an unambiguous different
status. This catches repeated wording, prices and percentages. It cannot reliably match paraphrases
or resolve conflicting records. The app checks citation format and presence. The models are
responsible for reading the source and judging whether it supports the statement.

### What the moderator may do

Judging an argument is the job of a thread, so the moderator has no way to reject one:

| It may | It may not |
|---|---|
| Merge arguments that make the same point or need the same investigation | Leave one out because it looks weak, unproven or unimportant |
| Reword them in neutral words as their strongest realistic version, and split one that makes several points | Drop a part of an argument it splits |
| Say that subagents already received a point, and where | Do that without naming the argument |
| Choose among the arguments that threads suggest, because no master made those | |

Code checks that every argument, disagreement, missing argument and valid reopen request of a master was
dealt with. Whatever the moderator left out is opened anyway, in the words of its author. Code cannot see
whether the moderator dropped *part* of an argument when it split or reworded it.

An AI may list up to "Arguments per reply" arguments. Disagreements and missing arguments come on top of
those. Everything is debated before the next reply, so a master never has to answer without the results.
Only the limits on total arguments and total CLI calls can leave an argument out. It is then marked "not
debated", with the reason. The table **Merged or not opened** shows what was merged into what.

### What a thread receives

| Part | Written by |
|---|---|
| Argument, one short sentence | The moderator, as its strongest realistic version in neutral words |
| Claim details, including the reason and key assumptions | The moderator, in neutral words |
| Context: definitions, facts and your limits | The moderator |
| Evidence, including calculations, source links and gaps | Whoever raised the argument. Code copies it word for word, so no link or number gets lost. |
| New evidence, only if the argument was reopened | The moderator. The earlier evidence is included as well. |
| The question, for scope only | You |

A thread is still not told who raised the argument, or how the answer would change if it is wrong, so
that this cannot sway its verdict. It is told that nobody has checked the evidence yet.

A thread works like the main debate: each debater gives its first verdict without seeing the other one's,
at the same time. If the two verdicts are the same, the thread is over. Otherwise they challenge each other
from then on. With 1 thread turn for each AI, there are only the two separate verdicts.

### Verdicts in a thread

Each debater gives a verdict and explains the deciding reason in up to 40 words. Each collapsed row
shows the result and how many replies it took, for example **moderate argument · 4 replies**.
Each model's opening counts as one reply. For a disputed argument, the count shows how many
replies the thread used before it ended. The Subagents tab and Markdown export show the full
verdict history only when a debater changed their own verdict.
The full thread always includes every verdict.

> **Verdict after each reply:** Codex weak → Claude strong → Codex moderate → Claude moderate

The first two are given separately, so if they match, that is not because one copied the other. The thread
then ends without further debate. This saves many calls, but nobody has challenged that verdict.

A thread ends as soon as there is nothing left to debate:

| After reply | Latest two verdicts | Result |
|---|---|---|
| 2 | The same | It ends, and that verdict is the argument's status |
| 2 | Different | It goes on, so that each debater can answer the other |
| 3 | Anything | It goes on, because the second debater has not answered the first one yet |
| 4 or later | The same | It ends, and that verdict is the argument's status |
| 4 or later | Different | It goes on, until they match or the maximum is reached. Then it is *disputed*. |

Only each debater's last verdict counts for the status below. If a verdict changes, the summary of that
reply says why.

### Argument statuses

| Status | Meaning |
|---|---|
| strong argument | Its facts are right, its conclusion follows, and it held up against the best objection |
| moderate argument | Evidence supports a narrower claim, which the debater must state, or there is substantial evidence on both sides |
| weak argument | A key fact is wrong, the conclusion does not follow, or an objection outweighs it |
| unclear | There is too little evidence to judge the claim either way. This includes a comparison with evidence for only one side. |
| disputed | The two debaters gave different verdicts |
| not debated | Its thread failed, or a total limit was reached. The note says which. |
| superseded | Reopened later as a new argument, because there was new evidence |

### Reply formats

Every call has an exact JSON schema, defined near the top of `orchestrator.py`. The prompt shows it,
and the code rejects a reply that does not fit.

| AI | Who enforces the format |
|---|---|
| Claude, Codex | Their CLI, and then the code |
| Cursor | Only the code. Its CLI allows schemas with an API key only, which this app never uses. |

Each final answer is also filled in field by field. Code then puts it together and looks up each
argument's status itself, so the table cannot show a wrong one. A schema fixes the *shape* of a reply.
The *content* can still differ between two runs of the same question.

### Subagent settings

| Setting | Default | What it does |
|---|---:|---|
| Turns for each AI (maximum) | 5 | 5 each means up to 10 replies, plus a final answer from each AI |
| Automatically approve arguments | On | Turn it off to edit, remove or add arguments once before they are debated, after both first replies |
| Moderator | AI 1 | Who chooses the arguments |
| Thread turns for each AI (maximum) | 4 | 4 each means up to 8 replies per argument. A thread [ends earlier](#verdicts-in-a-thread) when the verdicts match. |
| Threads at the same time | 6 | Each thread starts with 2 calls, so 6 threads can start up to 12 calls at once. |
| Arguments per reply (maximum) | 5 | How many an AI may list. Disagreements and missing arguments come on top. All of them are debated before the next reply. |
| Total arguments | 20 | Once this many have been debated, later ones are marked "not debated" |
| Words per thread reply | 250 | |
| Total CLI calls | 181 | Calls for the rest of the run are set aside before any thread starts |
| First reply of each AI (minutes) | 10 | Time target |
| Later replies and argument preparation (minutes) | 3 | Time target |

The default limit is 181 calls. The masters, argument preparation, closing review and final answers use up to 21,
and each of 20 arguments can use up to 8. The moderator can use one spare call per round to summarize
all its disputes, with a one-minute target. If the budget is tight, the debate takes priority.

### What it saves

Each run is a folder in `debates/`:

| Path | Contents |
|---|---|
| `final.md` | The final answers of both AIs, once both are done |
| `master.md` | The master agent |
| `arguments.json` | Subagent results and arguments that were merged or not opened |
| `arguments/001/` | One argument: the full thread, and each debater's verdict |
| `state.json` | Settings, progress and your comment, so the run can be continued |

### When something goes wrong

| Problem | What happens |
|---|---|
| One thread fails | Its argument is marked "not debated", with the reason. The run carries on. |
| Usage limit or login problem | The run pauses, and unfinished arguments stay open. Fix it, then press Continue. |
| A reply does not fit its schema | It counts as a failed call. |
| Every thread fails | The run pauses once. If they all fail again after Continue, it carries on without them. |
| Stop | Every running CLI is ended. Continue restarts unfinished threads and keeps finished ones. |

## Good to know

- **Stop and Continue:** Stop ends the current reply and keeps the finished ones. Continue picks
  up from there, also after an error.
- **Refreshing the page** does not interrupt a debate. Closing the server does.
- **One debate at a time:** every browser tab shows the same debate.
- **Saved debates:** each one is written to `debates/` after every reply. Open **Previous sessions**
  in the sidebar to view or load one. A stopped debate can be continued after loading.
- **Comments:** when you save a session, you can add a comment. It is shown in the session list
  and again when the session is loaded.
- **Save .md to app folder** still puts a Markdown copy next to `app.py`.
- **After restarting the server,** load the session from the sidebar, or continue a Subagents run
  from the command line.
- **What the models can do:** search the web and read files on this computer. They cannot change
  files.

## Command line

The same debate without the app:

```bash
python3 debate.py "Postgres or SQLite for a small app?" --max-turns 2
python3 debate.py "Postgres or SQLite for a small app?" --ai1 Claude:opus --ai2 Cursor:grok-4.7
python3 debate.py "Postgres or SQLite for a small app?" --ai1 Claude:opus --ai2 Claude:sonnet
```

It prints the summaries and saves the full responses in `debates/`. For all options, run
`python3 debate.py --help`.

To run a debate with subagents, use the following command.

```bash
python3 orchestrator.py "Is this a good business?" --max-turns 2
python3 orchestrator.py --continue debates/FOLDER
```

Ctrl-C stops a run, and `--continue` picks it up again. With `--review-arguments` it pauses after
choosing arguments for each AI's first reply, so you can edit them in `arguments.json`.

In both commands, `--ai1` and `--ai2` choose the AIs, with a model after the colon if you like.
`--first` (only for `debate.py`) and `--moderator` (only for `orchestrator.py`) take 1 or 2.

## Troubleshooting

| Problem | Fix |
|---|---|
| A Codex model is missing from the list | Update Codex. The list comes from `codex debug models` and refreshes within 10 minutes, or when you restart the app. |
| "Codex is not logged in with ChatGPT" | Run `codex login` and choose ChatGPT. The app refuses API-key logins so that you are not billed for them. |
| "Cursor is not logged in" | Run `grok login`. |
| "requires usage credits" | That model is not included in your plan. Pick another one. |
| "took longer than ... minutes" | Raise the time target, then start the debate again. Continue keeps the old target. |

## Files

| File | Purpose |
|---|---|
| `app.py` | The Streamlit page |
| `debate.py` | A debate between two AIs: prompts, running the CLIs, saving. Also a command line. |
| `orchestrator.py` | Runs the moderator, subagent threads and final answers. Includes a command line. |
| `costs.py` | What the calls would have cost with API keys: prices and the cost table |
| `test_debate.py`, `test_orchestrator.py` | Tests with fake CLIs, so they don't use your limits. Run `.venv/bin/python -m unittest`. |
| `.streamlit/config.toml` | Keeps the app reachable from this computer only |
# debate_club
