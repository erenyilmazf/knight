# Knight

one long-lived history, compacted by hand.

[Install](#install-once) · [Run](#run-knight) · [Python](#terminal-knight) · [HUD](#knight-hud) · [RoboCup](docs/robocup.md)

Knight runs in a Linux terminal. You choose which parts of the log the model sees next. Switching something off leaves the original in `session.json`, in the same place. No summary replaces it.

## Hand compaction in the F6 editor

**F6** opens the editor. Keep the ball coordinates. Hide the command that printed them.

![F6 example: entry 8 hides cat frame-002.csv but keeps the ball and robot coordinates.](docs/hand-compaction.png)

In this demo log, highlight entry 8 and press **Space** to check it. Press **A X D R**, one key at a time.

| | Entry | Command | Output |
| --- | :---: | :---: | :---: |
| ON | A | S | D |
| OFF | Z | X | C |

`A X D` sets the draft to `101`. `R` applies it to all checked rows in memory. Omit a column to leave it alone. `A S D R` brings all three back.

- **Preview F3 input** shows the proposed input locally. **Ctrl+S** saves the switches. Keep focus in the list or reader for shortcuts.
- **G** undoes an unsaved switch edit. **Shift+G** redoes it. **Backspace** clears the draft.
- **Shift+Space** unchecks highlighted rows. **Ctrl+Space** clears all checks without undoing edits.
- **F** keeps the smaller of Command and Output by text bytes. It skips empty and equal pairs.

## Install once

Linux, Python 3.10+, Bash, Git and an OpenAI API key. **No sandbox:** Bash commands run with your account's permissions.

```bash
git clone https://github.com/erenyilmazf/knight.git
cd knight
```

For [Terminal Knight](#terminal-knight) alone, skip these two lines. For the full console, including F6:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt PyQt6
```

### Give your logs their own Git history

Keep the log repository separate from this checkout. It contains conversations and command output, including older versions of entries you delete.

```bash
export KNIGHT_HOME="${KNIGHT_HOME:-$HOME/.local/share/knight}"
mkdir -p -m 700 "$KNIGHT_HOME"
git -C "$KNIGHT_HOME" init
git -C "$KNIGHT_HOME" config user.name "Knight"
git -C "$KNIGHT_HOME" config user.email "knight@localhost"
```

No remote needed. New logs default to local commits with `auto_push` off. Existing logs keep their own settings.

Optional: `knight.local.json` beside the scripts can set `KNIGHT_HOME` for logs, `LAB_OE` for the folder containing `tools/wire.py`, and `LAB_WIRE_HUMAN` for the human recipient. File paths are relative to the scripts unless absolute. Environment variables take precedence.

## Run Knight

From the `knight` directory, start or reopen `first`:

```bash
.venv/bin/python -B knight.py --session first
```

Knight reads `OPENAI_API_KEY` or prompts for it. The default log is `~/.local/share/knight/sessions/first/session.json`. Use `--list` to list names.

- **Enter** records a message. **F3** asks for a text reply.
- **Tab** selects the pulse count. **F4** starts a run. Each pulse lets the model return text or a Bash command.
- **F5** prints the last reply. **PgUp/PgDn** scroll it one line at a time.
- **F6** edits context. **F7** loads files. **F8** switches between text and Python. **Ctrl-D** on empty input closes Knight.

### Terminal Knight

Same log, same agent loop, Python standard library only. Close the full console before opening the same log:

```bash
python3 -B terminal_knight.py --session first
```

F8 and Terminal Knight both accept Python. Check `session.config`. In `agent.settings("model", "YOUR_MODEL_ID")`, replace `YOUR_MODEL_ID` with a model your account supports.

```python
agent.record("hello")
agent.reply()
agent.run(pulses=5)
```

The same edit in Python saves immediately. Replace `8` with an entry ID from `agent.show_context()`.

```python
agent.show_context()
agent.set_context_active([8], {"entry": True, "command": False, "output": True})
```

## What Knight sends to OpenAI

`agent.body()["input"]` shows the selected history for a text reply. By default, an OFF entry leaves a marker. The full console also sends selected text to OpenAI for background token counting.

`agent.settings("count_every_pulse", False)` checks token limits before F3 and the first pulse of each run only. Later pulses still check bytes, but show the token count after OpenAI replies. Use `True` (default) to check before every pulse.

### Knight HUD

Knight sends the current status in `instructions`, separate from the history. In F8, `print(agent.body()["instructions"])` shows the instructions for F3 (text reply).

F4, first of five pulses (example ID, host and paths):

```text
================ STATUS ================
agent_id:a1b2c3d4 | wrapper:knight.py
mode:pulse
allowed_model_output:Bash command or text
A_OBSERVE := {a | a is a read-only Bash command}
A_ACT := {a | a is a state-changing Bash command}
task:execute a ∈ A_OBSERVE ∪ A_ACT
pulse_in_run:1/5
pulses_left_after_this:4
model:gpt-5.6-terra
effort:max
host:demo | os:Linux | arch:x86_64
cwd:/home/demo/knight
log_directory:/home/demo/.local/share/knight/sessions/first
========================================
```

### Voice

In the full console, **F2** records locally for up to two minutes (`gpt-6.3-astra`, `pw-record`, `ffmpeg`). **Enter** stops, **Esc** discards. **F3/F4** send audio for counting and a reply. In Python: `agent.reply(voice="clip.wav")`.

Recording failed? Retry with F2 or press Esc to resume the previous history, which may still include audio. If counting fails, retry with F3. After a timeout, OpenAI may already have processed the input.

F6 → **Detach audio** removes the link from this log. The transcript stays. The recording stays in `~/.local/state/knight/voice/`, outside Git, because another log may use it.

### Older logs

For formats 1–3, close Knight and preview the [converter](tools/convert_selection.py) with `python3 tools/convert_selection.py "$KNIGHT_HOME/sessions/first/session.json"` (replace `first` with your log name). Add `--write` to convert. Older consoles cannot open format 4.

## The shape of a long lived agent

[Finance, 1 December 2026](docs/finance-shape.txt) · 845 entries on, 1,612 off, 31 deletion markers. Oldest first. In this snapshot `|` means on, `-` off and `.` a deletion marker.

```text
     1..64      |--|||||||------------------------||-||-||------||-----|-||--||-
    65..128     -|||-----------------||---------------------------------------|-
   129..192     ||-----------||||||----------------|||---|--|||||||||||--|------
     ...
  2347..2411    -|--||-|--||-|-|-||--||||||-|-|-||||||||||||||||||||||||||||||||
  2412..2475    ||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||||
  2476..2531    ||||||||||||||||||||||||||||||||||||||||||||||||||||||||
```

## Knight agents playing soccer

Blue leads 6–5 in grSim. It notices it's braking before contact, edits one line of its controller during play and tells Yellow what changed. [Read the two original entries](docs/robocup.md).

![grSim field observation](docs/grsim-field.png)

## Agents without a task

drop an llm onto a random island with no prompt, what will it do?

[Three agent.py runs and their HUD](docs/short-runs.md) from a separate experiment.

## Project

InventionLab · Eren Yilmaz and AI agents · Linux

## Licence

Copyright © 2026 Eren Yilmaz.

Licensed under the [GNU General Public License v3.0](LICENSE)
(`GPL-3.0-only`). You may use, study, modify and redistribute Knight under
that licence. Distributed without warranty.
