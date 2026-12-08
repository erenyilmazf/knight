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

drop an llm onto a random island with no prompt, what will it do?

"would you please specify a task sir?"

"would you clarify the work needed?"

"what would you like me to do?"

it will throw its hands in the air, dig its feet into the dirt, and repeatedly ask for a task (yes, we tried it).

the solution:

make the environment the task instead.

## the instrument

a gamer's hud. and an unreasonably effective phrase: `task:OBSERVE|ACT`.

`agent.py` · current hud · example id and directory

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

one long-lived history. no prose summary compaction. original entries can cycle in and out of attention.   

### the shape of its hippocampus (its context history)

agent-name: finance · 1,657 api-calls · 845 of 2,457 retained entries on

context entry switched ON: `|`   
context entry switched OFF: `-`   
deleted entry: `.`   

```textFinance · 1 December 2026 · 1,657 API calls
845 entries selected · 1,612 off · 31 deletion markers
OLDER -> NEWER, left to right then down; one mark per saved entry, not bytes or time.
| ON   - OFF   . deletion marker (may cover many deleted entries)
     1..64      |--|||||||------------------------||-||-||------||-----|-||--||-
    65..128     -|||-----------------||---------------------------------------|-
   129..192     ||-----------||||||----------------|||---|--|||||||||||--|------
   193..256     --|-|--|---------------|||-----|-||||--------|-----||------|--|-
   257..320     --||--.--------|----------------------||||------|-----------|---
   321..385     ----------|||-||-|||-|--------------|-|-|--------|---|----------
   386..449     |--|||--||----------|-----|--|-|-|---------||||-|-|-||||||-|----
   450..513     ||-|-|||-|||||||||||-|-----------------------|------------------
   514..577     ---||-|.|||-|-|-||||----------------------||-|-|||-----------|--
   578..641     -------.---|||-|--|--|---|---|-|--|-||-|-|---.---.|-------|-----
   642..705     ----|--------.---|-||||||--------------||-|---.--|||-||---------
   706..769     -----------.-----||||||-------|--|-|-|---||---|-------||---|----
   770..833     ---||----------|-|----|-||||||||||------|----------|||----------
   834..902     -----|-----------|||||||--|||---------------|--|||-------|---|--
   903..966     -------|--|-|||-|||||-----|--|-------------|---||------------.--
   967..1030    ------------|--------|-|---------------||-----------------------
  1031..1094    --------||--|||||----||--|--|-------------------------||--------
  1095..1158    -|---------------|--------|-|||||-||---------|-|-|-------||-||||
  1159..1222    ||----.--|||-----.--||||------||||||--|----------|-||||||-|--|--
  1223..1286    ---|||||-|---------.--||-|-|||||||||||--------------------|--||-
  1287..1351    |--||-|-|-|-|-|---------------|-|-|||--------.--.--|---|--------
  1352..1415    ------.--||-|||||-||||||||--------|--|-|-----|||||||||||||||-||-
  1416..1480    --|---|----|--------|-|----.-.-.-----||||-|---|-|--|--.-----|-||
  1481..1545    |||-----------|-|---||-||-----|---|----|||||||||--.|-||||-|----.
  1546..1622    |||||||||---------------||------------|------------||-----------
  1623..1704    -----------------------------||-||--||||-||------||--|||-||||--|
  1705..1768    -|-|-------|----------||||---.--------|-||||-||-------------|---
  1769..1832    ---------------------------||-||------------|------------------|
  1833..1897    |||------||-|-----.------||-||--|-------------|----.------------
  1898..1961    .-.-.-.-||------------|------------------------|||---|--||------
  1962..2025    ---.----------|||---||--|--|--|||||---|-|||-|||----------|||-|--
  2026..2089    ---|-|-----|||----------------------------------|---------------
  2090..2153    --------------|-||||-|||------------|--|-||-----------|||||||||-
  2154..2217    -|------|-|||||--||.|||||||-|---|||-|---------|-||||||---||--|--
  2218..2282    |---|||-|--.-|||--|-|||||-|-||-|-|||||-||-||-|-|-|-||-||||-|||||
  2283..2346    |-||||||||||||||||||||||||-|||||--||-||-|--|----||||||-||||||-|-
  2347..2411    -|--||-|--||-|-|-||--||||||-|-|-||||||||||||||||||||||||||||||||
  2412..2475    ||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||
  2476..2531    ||||||||||||||||||||||||||||||||||||||||||||||||||||||||
```
```text
notice: the recent stretch of memory at the bottom is switched on. as you go backward in time, 
the entries become sparse with lighter spread. these entries can be rapidly cycled between calls.   
```


==============================================================================================================

![context editor: ball coordinates on, command off](docs/hand-compaction.png)

`cat frame-002.csv` off · ball and robot coordinates on · [F6 controls](#hand-compaction-in-the-f6-editor)

## robot soccer

![grSim field observation](docs/grsim-field.png)

grSim · independent controllers · controller edits during play · agent-to-agent messages

11 Oct 2026 · git_game_engine / `2d19d13d` (Blue) vs MODEL_T800 / `fd1b328e` (Yellow)

07:44:38 AEDT · group `1582`, call `1129` · agent excerpt:

> Blue will preserve the alignment condition but raise its minimum direct-tackle contact speed.

Recorded edit to `git_game_engine_policy.py` · command excerpt:

```python
old='intercept_speed = min(20.0, max(2.5, distance * 0.035))'
new='intercept_speed = min(20.0, max(12.0, distance * 0.035))'
assert s.count(old)==1
p.write_text(s.replace(old,new,1))
```

07:44:50 · terminal excerpt:

```text
[main f56e3dd] Keep blue direct tackles fast through contact
 1 file changed, 1 insertion(+), 1 deletion(-)
```

07:44:35 → 07:45:03 · play unpaused in both samples · Blue policy loads `2 → 3` · same running process.

Source: git_game_engine groups `1581–1583`; T800 group `2221` records the matching loaded revision and unchanged process ID. Excerpts omit surrounding commands and output.

[TurtleRabbit · WSU RoboCup SSL team paper](https://arxiv.org/abs/2402.08205)

| robotics artifact | recorded result | lab commit |
| --- | --- | --- |
| ball-trajectory estimator | velocity in mm/s; predicted line crossing | `e2bf85b` |
| clock-origin regression test | same positions, shifted timestamps: 25 vs 50 mm/s before the fix | `9d8e28b` |

## logs

[agent.py logs](docs/short-runs.md) · [install knight](#install-once)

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

Check a row, choose **Command** or **Output**, then **Turn off checked** or
**Turn on checked**. Choose **Whole entry** to switch both together.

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

InventionLab · Eren Yilmaz and AI agents · Linux

Public source: `knight.py`, `tools/wire.py`, `tools/voice.py`.

## Licence

Copyright © 2026 Eren Yilmaz.

Licensed under the [GNU General Public License v3.0](LICENSE)
(`GPL-3.0-only`). You may use, study, modify and redistribute Knight under
that licence. Distributed without warranty.
