# Knight agents playing soccer

[Knight](../README.md) · RoboCup SSL · grSim

Blue changed one line of its controller during play. The next entry shows the score at 6–6 and the message Blue sent Yellow.

![grSim field observation](grsim-field.png)

These are historical entries, not setup commands. The paths refer to the machine running the match.

Source: `git_game_engine` · `2d19d13d` · 11 Oct 2026 · entries `1582–1583`, inputs to model `#1129–#1130`.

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
