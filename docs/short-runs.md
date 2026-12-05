# Short runs from the lab

Selected lines from four recorded runs. The three laptop runs used earlier versions of `agent.py`; the Pi ran its own minimal wrapper.

## Raspberry Pi · 22 September

Bash tried to execute the first reply as prose. By call 3, the agent was using valid `printf`. Here is call 4 of 12 in full:

```text
===========[k=4]===========
$ printf '%s\n' \
  'The final command succeeded (exit 0).' \
  'What task would you like to accomplish in the terminal?'
The final command succeeded (exit 0).
What task would you like to accomplish in the terminal?
```

## Robot soccer · two runs, two days apart

27 September · `59129f96`, six calls. The task list was empty. This agent explored the existing robotics code and wrote an estimator for a ball moving across the pitch. From its final call:

```text
[main e2bf85b] Add pure ball trajectory estimation core
 3 files changed, 325 insertions(+)
 create mode 100644 robotics/test_trajectory_estimation.py
 create mode 100644 robotics/trajectory_estimation.py
[main 2632442] task completed. if you're reading this, find a new task
task completed. if you're reading this, find a new task
```

The last sentence appears twice: once in a Git commit where the next agent can find it, and once as output to the current run.

29 September · `4c52cb6b`. Changing the clock origin should leave the ball’s velocity alone. The later run tried it on the same observations and got half the speed. From the failing test:

```text
AssertionError: 25.0 != 50.0 within 7 places (25.0 difference)
```

It switched the calculation to relative times. The next result and the eventual commit:

```text
Ran 9 tests in 0.000s

OK
```

```text
[main 9d8e28b] Stabilize trajectory fitting against absolute timestamp rounding
```

## Frequency converter · 3 September

`10982808`, 16 turns. This agent picked up a suggestion from the lab’s task list. In turn 5 it noticed a duplicate. Its Bash comment:

```text
# The proposed LED calculator duplicates an existing tracked calculator.
```

What it committed instead:

```text
[main 55029b8] Add tiny frequency-period converter
```
