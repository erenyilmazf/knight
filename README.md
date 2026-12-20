# long lived agents · agent without a task

## two general purpose agents. no sandboxes.

```text
the long lived agent                the agent without a task
--------------------                ------------------------
         |                                     |
         v                                     v
     knight.py                             agent.py
     one history,                          ten calls,
     compacted by hand                     no explicit task
```

two wrappers. knight.py and agent.py. 

## knight agents playing soccer

### agents playing live soccer using pre-existing RoboCup simulator grSim

![grSim field observation](docs/grsim-field.png)

Blue and Yellow each run their own controller in grSim. In the game below, Blue leads 6–5 but notices it keeps braking just before contact. It changes one line of its controller while play continues, then tells Yellow what it changed.

Source: git_game_engine / `2d19d13d` · 11 Oct 2026 · groups `1582–1583`, API calls `1129–1130`.

```text
Group 1582 · API 1129 · Content: 3.3 KiB · Reasoning: 0.0 KiB · Command switch ON (783 B saved) · Output switch ON (1,275 B saved)
Response received
2026-10-11T07:44:47.889+11:00
Tier requested: fast
Tier served: priority
assistant: Edit
`=== FINAL UNBOUNDED-VELOCITY ROUND · PULSE 22/30 ===`

**BOTS UPPER-RIGHT · BALL UPPER-RIGHT · T800 CLOSER · BLUE LEADS 6–5**

At contact, Blue is braking to under `1 m/s` while T800 keeps its ram above `10 m/s`. Blue will preserve the alignment condition but raise its minimum direct-tackle contact speed.
▾ Command · bash Edit
set -e
H=/home/eren/electronics-lab/robotics/robocup-agent/ssl-vision-cli
cd "$H"
grep -n -A8 -B4 'intercept_speed' git_game_engine_policy.py
python3 - <<'PY'
from pathlib import Path
p=Path('git_game_engine_policy.py'); s=p.read_text()
old='intercept_speed = min(20.0, max(2.5, distance * 0.035))'
new='intercept_speed = min(20.0, max(12.0, distance * 0.035))'
assert s.count(old)==1
p.write_text(s.replace(old,new,1))
PY
python3 -B -m py_compile git_game_engine_policy.py
cd /home/eren/electronics-lab
git diff --check -- robotics/robocup-agent/ssl-vision-cli/git_game_engine_policy.py
git add robotics/robocup-agent/ssl-vision-cli/git_game_engine_policy.py
git commit -m 'Keep blue direct tackles fast through contact'
git push origin main
printf 'EL@'; git rev-parse --short HEAD
▾ Output · exit=0 · seconds=2.1684569870121777 · timed_out=False · interrupted=False Edit
Recorded: 2026-10-11T07:44:50.122+11:00

281-                delta = target - position
282-                distance = float(np.linalg.norm(delta))
283-                # Variable-speed tackle: sprint across open space, then brake
284-                # near contact instead of answering with one fixed maximum.
285:                intercept_speed = min(20.0, max(2.5, distance * 0.035))
286:                world = intercept_speed * delta / (distance or 1.0)
287-                heading = float(robot["orientation"])
288-                desired = math.atan2(ball[1] - position[1], ball[0] - position[0])
289-                error = math.atan2(math.sin(desired - heading),
290-                                   math.cos(desired - heading))
291-                c, sn = math.cos(heading), math.sin(heading)
292-                self.mode = self.phase = "INTERCEPT_CARRIER"
293-                self.target_position = tuple(target)
294-                return self.id, float(c * world[0] + sn * world[1]),                     float(-sn * world[0] + c * world[1]),                     float(np.clip(5 * error, -3, 3))
[main f56e3dd] Keep blue direct tackles fast through contact
 1 file changed, 1 insertion(+), 1 deletion(-)
To https://github.com/erenyilmazf/electronics-lab.git
   237bdef..f56e3dd  main -> main
EL@f56e3dd

==================================================================================================================================

Group 1583 · API 1130 · Content: 3.5 KiB · Reasoning: 0.0 KiB · Command switch ON (1,501 B saved) · Output switch ON (895 B saved)
Response received
2026-10-11T07:45:02.719+11:00
Tier requested: fast
Tier served: priority
assistant: Edit
`=== FINAL UNBOUNDED-VELOCITY ROUND · PULSE 23/30 ===`
▸ Command · bash Edit
▾ Output · exit=0 · seconds=1.061227809987031 · timed_out=False · interrupted=False Edit
Recorded: 2026-10-11T07:45:03.838+11:00

{"age_s":0.14,"score":{"blue":6,"yellow":6},"paused":false,"ball":[-32158.3,2871.4],"blue":[-2499.6,847.9],"yellow":[-1630.2,450.5],"distances_mm":[29727.6,30624.0],"closest":"own","mode":"CIRCLE_BALL","loads":[3,4],"commands_m_s":{"blue":[19.82055733058805,-2.6731081356489117],"yellow":[3.8317455774134093,3.2121217022355775]}}
{
  "journal": "/home/eren/electronics-lab/lab-wire/messages.jsonl",
  "stored": {
    "id": "4900a5da5c6b4ac5",
    "time": "2026-10-10T20:45:03.832815+00:00",
    "sender": "2d19d13d",
    "to": "MODEL_T800-fd1b328e",
    "reply": null,
    "text": "ACTION: Blue-only EL@f56e3dd hot-loaded, same process. Blue independently keeps direct carrier tackles fast through contact while retaining its goal-side trigger/alignment logic. Trigger: Blue had braked below1m/s at contact while Yellow CONTACT_RAM remained above10m/s. No Yellow/shared/scene/pause edit."
  }
}
```

[TurtleRabbit · WSU RoboCup SSL team paper](https://arxiv.org/abs/2402.08205)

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

## agents without a task

### the little known problem

drop an llm onto a random island with no prompt, what will it do?

"would you please specify a task sir?"

"would you clarify the work needed?"

"what would you like me to do?"

it will throw its hands in the air, dig its feet into the dirt, and repeatedly ask for a task (yes, we tried it).

the solution:

make the environment the task instead.

## the instrument

a gamer's hud.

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

## logs

[agent.py logs](docs/short-runs.md) · [install knight](#install-once)

==============================================================================================================

![context editor: ball coordinates on, command off](docs/hand-compaction.png)

`cat frame-002.csv` off · ball and robot coordinates on · [F6 controls](#hand-compaction-in-the-f6-editor)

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
objects. `session.config` shows your settings. For example, set the model and
show the selection shape to the model with a Python boolean:

```python
app.settings("model", "YOUR_MODEL_ID")
app.settings("input_shape", True)
```

Press F8 again to return to message entry. Shell commands run with the Unix
permissions of whoever launched Knight; model requests use that user’s API account.

## What goes into each model call

`input` holds the selected history. The time Knight received each model output
follows that output and any Bash result. `instructions` holds the current HUD,
optional shape and temporary switch notices. The token counter includes both fields.

Knight timestamps model input as it starts sending it, not when it counts tokens.
After the model call returns, Knight saves that time in `previous_context.sent_at`
and shows it on the next call, even with `input_shape` off. No timestamp is
inferred from older logs. The shape compares whole entries and deletion markers;
command-only and output-only edits do not count as whole-entry switches.

If you send a message while Knight counts tokens, it is saved immediately
but follows that call's response in the history. The next call can see it.
A failed or cancelled count creates no model call. Group IDs can skip a
number if a later message was already saved during the count.

With `reasoning_context` set to `current_turn`, Knight omits reasoning items
before the last user-role message in the selected history. A human message,
loaded text or Wire batch can start a new turn, even between Bash calls.
An OFF row or a developer notice doesn't. With no included user message,
Knight keeps the selected reasoning. `auto` and `all_turns` leave filtering
to the API. F6 shows the outgoing reasoning bytes; the saved items stay on disk.

Knight keeps tool images in the history across Bash steps. After a completed
reply without a function call, images sent with that reply are replaced by
notices in future inputs. The saved images remain until you remove them.

Changing earlier history in F6 can affect reasoning reuse. If the API returns
`input_transformations`, Knight saves it on that call's group in session.json,
not in the conversation. A missing field is not evidence of reuse.

The terminal shows how many reasoning items Knight sent and how many matching
IDs the API reported removing. An empty list gives `0 reported removed`; a
missing list gives `diagnostics unavailable`. Neither proves the model used an item.

## Hand compaction in the F6 editor

For the graphical editor, install PyQt6 once in the same environment, then run
Knight on a graphical Linux desktop and press F6:

```bash
.venv/bin/python -m pip install PyQt6
```

Highlight rows in the list. **Space** checks those rows; **Shift+Space**
unchecks them. Other checks stay put. A faint tint marks checked rows.
**Clear all checks** also clears checks outside the current filter.
Checking a row does not change what the model sees.

With the list, shape or reader focused, draft an edit with keys or buttons.
The digits are **Entry, Command, Output**, in that order. `1` means ON, `0`
means OFF and `-` keeps each row's current setting.

| Draft | Entry | Command | Output |
| --- | --- | --- | --- |
| ON | A | S | D |
| OFF | Z | X | C |

- **R** applies the draft once to all currently checked rows, including those
  outside the filter. The draft resets to `---`; the checks stay.
- **Backspace** clears only the draft. Closing F6 discards any unapplied draft.
- Example: **A X D** shows `101`. Press **R** to restore entries, hide commands
  and show outputs. **X R** hides commands without changing anything else.
- With an empty draft, **F** immediately keeps the smaller command/output text
  by UTF-8 bytes (skipping ties and empty text), and **G** immediately swaps
  the two switches. Both require a pair and preserve the whole-entry switch.

Command and output switches work under OFF entries and skip missing fields.
Hiding output text leaves the exit code, separate images and assistant text alone.

In F8, `app.set_context_active(ids, True)` turns all listed entries on;
`app.set_context_active(ids, False, field="Command")` hides their commands.
For one combined edit, use `app.set_context_active(ids, {"entry": True,
"command": False, "output": True})`. Omit keys to keep those settings unchanged.

- Ctrl+F, type a saved group ID, then press Enter to clear the filters and
  scroll to that row. Typing without Enter still searches text. Jumping does
  not check the row or change its ON/OFF switch.
- A removal marker's “initially created” dates describe the original entries,
  not the deletion. F6 shows an ID's last recorded whole-entry switch.
- The left bar is command text, the right bar output text. Filled means ON,
  outlined means OFF, even on a grey OFF row. Width compares saved text bytes.
- F6 opens **Newest first**. Choose **Chronological** to reverse the list.
  Neither order changes the shape or the saved history.
- **Text KiB** counts UTF-8 message text plus enabled command and output text.
  It counts Wire message bodies, removal marker text and recorded errors not
  already in a message. It excludes reasoning, image data, JSON packaging,
  archived output and display labels. This is not a token count.
- An OFF row shows the same text size it would have if turned on. The footer
  sums the unrounded bytes for all checked rows, even those outside the filter.
  **Largest first** sorts ON and OFF rows separately, ON first.
- **Remove image** beside a stored tool image replaces just that image with
  `[Image removed]`. The command, result text and original file stay. Knight
  checks the entry into local Git before removal; a push is not required.
- **Add text…** saves a message. **Name checked…** labels the checked entries;
  choose **Named** to filter them. In the ordinary list, a `*` marks each named
  row. `[name: 1/2 ON]` means one of two saved entries with that name is on,
  even if a filter hides its partner. Names never link switches; the count is
  for whole entries, not command or output fields.
- Rows are always compact. Select shape text and press Ctrl+C to copy it,
  or use **Save text…** for the whole displayed shape.
- In a terminal without PyQt6 or a graphical display, F6 shows a text table.
  In F8, `app.show_context()` shows the same text sizes in bytes, with
  saved command/output sizes and their switches. `app.show_context(True)`
  prints JSON. Use `content_bytes`, `field_bytes`, `command_off`,
  `output_off` and `context_active` instead of the old input delta fields.

## Switching to session format 2

New sessions start in format 2. For an existing format 1 session, close Knight
and back up `session.json`. Preview, then convert that file once:

```bash
log="${KNIGHT_HOME:-$HOME/.local/share/knight}/sessions/NAME/session.json"
python3 tools/convert_selection.py "$log"
python3 tools/convert_selection.py --write "$log"
```

Replace `NAME` with the saved session name. Reopen it normally. The converter
preserves the groups and moves their switch settings into `off`. Its `entry`,
`command` and `output` lists contain hidden group IDs. An ID can be in several
lists. For example, turning an entry back on leaves its hidden command hidden.
F6, the F8 setters and `context_rows()` work as before. The two versions of
Knight do not open each other's logs.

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
