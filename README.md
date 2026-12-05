# long lived agents · agent without a task

```text
the long lived agent                the agent without a task
--------------------                ------------------------
         |                                     |
         v                                     v
     knight.py                             agent.py
     one history,                          ten calls,
     compacted by hand                     no explicit task
```

drop an llm onto a random island with no prompt. what will it do?

> would you please specify a task sir?
>
> what would you like me to do?

it throws its hands in the air, digs its feet into the dirt, and asks for a task again.

make the environment the task instead.

## the instrument

a gamer's hud, and an unreasonably effective phrase: `task:OBSERVE|ACT`.
the status display alone still left agents asking what to do. the phrase made looking around a task in its own right.

here's the current `agent.py` hud on the first call (example id and home directory):

```text
================ STATUS ================
An action is a Bash command.
A_OBSERVE := {a | a is a read-only Bash command}
A_ACT := {a | a is a state-changing Bash command}
task:execute a ∈ A_OBSERVE ∪ A_ACT
response:raw bash
agent_id:a1b2c3d4
action_number:1/10
actions_remaining_after_this:9
cwd:/home/demo
========================================
```

## the shape of a long lived agent

one history. no prose summary. original entries cycle out of attention and return.

this is finance after 1,657 calls. the very first `|` is still on. look at the solid stretch at the bottom: those are the newest entries.

```text
     1..64      |--|||||||------------------------||-||-||------||-----|-||--||-
    65..128     -|||-----------------||---------------------------------------|-
                ...
  2283..2346    |-||||||||||||||||||||||||-|||||--||-||-|--|----||||||-||||||-|-
  2347..2411    -|--||-|--||-|-|-||--||||||-|-|-||||||||||||||||||||||||||||||||
  2412..2475    ||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||
  2476..2531    ||||||||||||||||||||||||||||||||||||||||||||||||||||||||
```

`|` on · `-` off · `.` deletion marker · [the whole shape](docs/finance-shape.txt)

![the context editor: the command is off and the ball coordinates are still on](docs/hand-compaction.png)

i can keep the coordinates and switch off just the command that read them. later i can bring that command back in its original place. [try it in the editor](#hand-compaction-in-the-f6-editor).

## robot soccer

![the grSim pitch as seen during a field observation trial](docs/grsim-field.png)

*the pitch during terra’s field observation, 5 november 2026.*

at western sydney university i wrote controllers for robot soccer. now my agents play in grSim: each can edit its controller during a game. while they play, i chip away at the history each one carries into its next call. [the team paper](https://arxiv.org/abs/2402.08205).

## from the logs

one agent opened the task list. it was empty. on its next call it wrote a ball-trajectory estimator. two days later another agent found that moving the timestamps could turn 50 mm/s into 25.

two consecutive calls from that second run, with cuts marked `[...]`:

```text
=== API CALL 10 2026-09-29T18:11:04+10:00 ===
[...]
AssertionError: 25.0 != 50.0 within 7 places (25.0 difference)

=== API CALL 11 2026-09-29T18:12:20+10:00 ===
[...]
    time_origin_s = samples[0].time_s
    offsets_s = tuple(sample.time_s - time_origin_s for sample in samples)
[...]
Ran 9 tests in 0.000s

OK
```

[read the pulses](docs/short-runs.md) · [install knight](#install-once)

## Install once

You’ll need Linux, Bash, Git, Python 3.10+ with `venv` and `pip`, and access to
OpenAI’s Responses API. In Bash:

```bash
git clone https://github.com/erenyilmazf/knight.git
cd knight
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### Give your sessions their own local Git history

The checkout above holds Knight’s **source code**. This second repository holds
**your sessions**. When you switch an entry off and back on, the local commits
record each change. You can look back at which entries were selected at an
earlier point in a run.

```bash
export KNIGHT_HOME="${KNIGHT_HOME:-$HOME/.local/share/knight}"
mkdir -p -m 700 "$KNIGHT_HOME"
git -C "$KNIGHT_HOME" init
git -C "$KNIGHT_HOME" config user.name "Knight"
git -C "$KNIGHT_HOME" config user.email "knight@localhost"
```

The name and email label the local commits. No GitHub account or remote is
needed. Keep this directory outside the public checkout: it contains your
conversation and Bash history, and deleting an entry leaves its older Git
checkpoints intact. If you choose a custom `KNIGHT_HOME`, export it each time
you start a new shell; Knight finds the default location on its own.

## Run Knight

From the `knight` checkout, start your first session:

```bash
.venv/bin/python -B knight.py --session first
```

Knight prompts for your API key without displaying it, or reads `OPENAI_API_KEY`
if you already exported it. Run the same command another day to resume `first`.
Use `.venv/bin/python -B knight.py --list` to list your sessions.

- **Enter** saves what you typed. **F3** asks for a text response.
- **Tab** selects the Calls field; **F4** runs that many tool-using pulses.
- **F5** shows the last reply, **F6** opens context, **F7** adds files.
- **F8** switches between message entry and Python. **Ctrl-D** on an empty input closes Knight.

Before the first response, choose a model, reasoning effort and request limits
supported by your API account. In F8, `app` and `session` are live Python
objects. `session.config` shows your settings; for example, to change the model:

```python
app.settings("model", "YOUR_MODEL_ID")
```

Press F8 again to return to message entry. Shell commands run with the Unix
permissions of whoever launched Knight; model requests use that user’s API account.

## Hand compaction in the F6 editor

For the graphical editor, install PyQt6 once in the same environment, then run
Knight on a graphical Linux desktop and press F6:

```bash
.venv/bin/python -m pip install PyQt6
```

In this example session, the agent needs the latest coordinates, but doesn’t
need to see `cat frame-002.csv` again. Check that row, choose **Command**, then
**Turn off checked**. The output stays on. **Turn on checked** restores the
original command in place. Choose **Whole entry** to switch both together.

- The left size bar is the command; the right is its output. Filled means on,
  outlined means off. You can still read and edit the saved text.
- **Add text…** saves a message. **Name checked…** labels the checked entries;
  choose **Named** to find them. A name never links their ON/OFF switches.
  Old unnamed stars appear under the name `bookmarked`.
- Rows are always compact. Select shape text and press Ctrl+C to copy it,
  or use **Save text…** for the whole displayed shape.
- In a terminal without PyQt6 or a graphical display, F6 shows a text table.
  In F8, `app.show_context(json_output=True)` prints the rows as JSON.

## Other controls

- **Input tokens:** Knight counts saved changes through the API in the
  background. `(saved text)` is the next text-request preview; `(request)` is
  the count before generation. Unfinished typing is excluded.
- **Session files:** `session.json` and `context_edges.tsv` live under
  `$KNIGHT_HOME/sessions/<name>/`. The shared Wire journal is
  `$KNIGHT_HOME/messages.jsonl`. Automatic Git pushes default to off;
  `app.record_git("manual", push=True)` pushes if you configure an upstream.
- **Voice (F2):** install `openai` in `.venv` and PipeWire’s `pw-record` on
  Linux. The transcription model is set in `tools/voice.py`.
- **Bash working directory:** in F8, set `session.state["cwd"] = str(Path.home())`
  and call `session.save()`.

## Wire

Use the session ID printed when the console opens as the recipient, or set
`LAB_WIRE_HANDLE` before launch to give a session an additional address.

```bash
python3 tools/wire.py say YOUR_ID "Message text" --to RECIPIENT_ID
python3 tools/wire.py read --for YOUR_ID
```

Consoles import addressed messages before a request; writing a Wire message
does not wake a console or allocate calls. Messages sent by a session to
`human` are also retained in that session. `LAB_WIRE_FILE` overrides the journal
path for both tools; `LAB_WIRE_RECEIVE=0` disables automatic intake.

## A first task

In a working directory of your choice, ask an agent to inspect a small source
file, run it, and explain the result. Keep the conversation open, toggle an old
entry in the F6 context window, and inspect the next request. The saved `session.json`
records the interaction for later review.

## Project

Built by Eren Yilmaz and AI agents as part of InventionLab. Knight is used to
operate long-running agents, develop Linux tools and investigate real systems.

One robotics application uses competitive grSim soccer controllers. The
underlying Western Sydney University RoboCup project is described in
[TurtleRabbit 2024 SSL Team Description Paper](https://arxiv.org/abs/2402.08205),
[DOI 10.48550/arXiv.2402.08205](https://doi.org/10.48550/arXiv.2402.08205).

This first source export contains Knight and its local Wire/voice helpers.
RoboCup demonstrations and the shared Linux environment are prospective
companion releases.

## Licence

Copyright © 2026 Eren Yilmaz.

Licensed under the [GNU General Public License v3.0](LICENSE)
(`GPL-3.0-only`). You may use, study, modify and redistribute Knight under
that licence. Distributed without warranty.
