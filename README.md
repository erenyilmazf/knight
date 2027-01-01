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

Source: git_game_engine / `2d19d13d` · 11 Oct 2026 · entries `1582–1583`, inputs to model `#1129–#1130`.

```text
Entry 1582 · Response from model to input #1129 · Content: 3.3 KiB · Reasoning: 0.0 KiB · Command switch ON (783 B saved) · Output switch ON (1,275 B saved)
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

Entry 1583 · Response from model to input #1130 · Content: 3.5 KiB · Reasoning: 0.0 KiB · Command switch ON (1,501 B saved) · Output switch ON (895 B saved)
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

Use Linux, Bash, Git and Python 3.10+ with access to OpenAI’s Responses API.
For Terminal Knight alone, skip the venv and pip steps.

```bash
git clone https://github.com/erenyilmazf/knight.git
cd knight
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### Give your logs their own Git history

The checkout above holds Knight’s **source code**. This second repository holds
**your conversation logs**. F6 records a local commit when you save a changed
selection. You can look back at which entries were included earlier in a run.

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

From the `knight` checkout, create a log named `first`:

```bash
.venv/bin/python -B knight.py --session first
```

Knight prompts for your API key without displaying it, or reads `OPENAI_API_KEY`
if you already exported it. Run the same command another day to resume `first`.
Use `.venv/bin/python -B knight.py --list` to list log names.

- **F2** records up to two minutes with `pw-record` and `ffmpeg` (GPT-6.3 Astra). **Enter** stops. **Esc** discards. Only **F3** or **F4** submits the draft.
- **Enter** saves what you typed. **F3** asks for a text response.
- **Tab** selects the Pulses field; **F4** starts a run. Each pulse lets the model return text or a Bash command.
- **F5** shows the last reply, **F6** opens context, **F7** adds files.
- **F8** switches between message entry and Python. **Ctrl-D** on an empty input closes Knight.

Before sending text to OpenAI, choose a model, reasoning effort and token limits
supported by your API account. In F8, `agent` and `session` are live Python
objects. `session.config` shows your settings. For example, send the switch counts
without the drawing:

```python
agent.settings("model", "YOUR_MODEL_ID")
agent.settings("input_switch_stats", True)
agent.settings("input_shape", False)
```

Press F8 again to return to message entry. Shell commands run with the Unix
permissions of whoever launched Knight; Knight sends input to OpenAI using your API key.

### Terminal Knight

For a Python prompt without the GUI or Wire, close Knight and open the same log:

```bash
python3 -B terminal_knight.py --session first
```

In either Python prompt (Terminal Knight or F8):

```python
agent.record("hello")  # Save a human message without calling the model.
agent.reply()          # Ask for text only.
agent.run(pulses=5)    # Run five pulses. The model can return text or a Bash command.
```

For an existing recording, use `agent.reply(voice="clip.wav")` or `agent.run(pulses=3, voice="clip.wav")`.
F2 records locally. Enter finishes, Esc discards. If recording fails, F3/F4 are blocked. Press F2 to try again or Esc to resume the previous history (which may still include audio).

F3/F4 send the clip to OpenAI for counting and for the model, not automatically on failure. If counting fails, press F3 again to retry without recording twice. A timeout after sending may mean OpenAI already processed the input. The next enabled user message ends the audio turn.

F6 → Detach audio or `agent.remove_voice(entry_id)` removes the link from this log, not the transcript. Deleting the entry also leaves the file in `~/.local/state/knight/voice/`: copies of a log can share it. Deleting that file manually affects every copy. Git does not back up the audio.

`agent.show_context()` lists entries. `agent.body()["input"]` shows the selected history.
Ctrl-D exits Knight.

Both consoles share `session.json`. Knight records new logs in local Git commits.
`agent.settings("git_enabled", False)` disables Git checkpoints, including before deletion.
`auto_push` defaults to `False` here. A push sends the branch, including commits for other logs.

## What Knight sends to OpenAI

Knight sends the selected history in `input` and the current HUD in `instructions`.
An entry ID identifies a record in `session.json`. For example, entry 1582 holds
the response to input #1129 and the Bash result. A later input can include that entry.

Close Knight before upgrading an older log. Run `python3 tools/convert_selection.py PATH/TO/session.json`
to preview, then repeat with `--write`. Format 4 renames `groups` to `entries`, `call`
to `model_input_number`, and `calls` to `last_model_input_number`. F8 reports `COMMAND`
instead of `TOOL`. Older consoles cannot open format 4.

Switch an entry off and the model sees a marker in its place. The entry stays in
`session.json`, so you can switch it back on later.

## Hand compaction in the F6 editor

Install PyQt6 once for the graphical editor:

```bash
.venv/bin/python -m pip install PyQt6
```

Press F6. Highlight rows and press Space to check them. Shift+Space unchecks them.
Ctrl+Space clears all checks without undoing edits.

|     | Entry | Command | Output |
| --- | :---: | :-----: | :----: |
| ON  | A | S | D |
| OFF | Z | X | C |

Press R to apply the draft to checked rows in memory, even outside the filter.
Backspace clears the draft. F keeps the smaller side of each command/output pair
when both have text and their sizes differ.
G undoes the last switch edit; Shift+G redoes it.

Try `A X D R` to hide `cat frame-002.csv` and keep the coordinates.
Clear the checks and edit another stretch. Preview F3 input shows the proposed
input locally. Ctrl+S saves all pending switches together and resets Undo.
Closing F6 offers Save, Discard or Cancel. F8 edits still save immediately.

## Project

InventionLab · Eren Yilmaz and AI agents · Linux

## Licence

Copyright © 2026 Eren Yilmaz.

Licensed under the [GNU General Public License v3.0](LICENSE)
(`GPL-3.0-only`). You may use, study, modify and redistribute Knight under
that licence. Distributed without warranty.
