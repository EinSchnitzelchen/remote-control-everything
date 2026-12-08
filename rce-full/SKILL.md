---
name: rce-full
description: >
  Rebuilds the exact picture of the user's network for the rce skill: scans everything, settles
  every device (type, maker, control route), finds out what each device can do from the device
  itself, and sets up what can be controlled. Use when the user types /rce-full, asks for a full
  scan or a fresh start of rce, or says that devices are missing or wrongly identified. The
  everyday command is /rce, which only runs the quick check.
compatibility: Needs the rce skill installed next to this one (same skills folder).
---

# rce-full - the exact picture, from the start

This skill has no scripts of its own. It runs Procedure A of the `rce` skill, which is installed
next to it: this folder's sibling `../rce/`.

1. Read `../rce/SKILL.md`: the ground rules and the section "Procedure A: the exact picture".
   They apply here unchanged.
2. Run, from the `../rce/` folder:

   ```
   python scripts/rce.py baseline --fresh
   ```

3. Follow Procedure A exactly as written there: do what `need` says, run the command it names,
   repeat until the result has `"done": true`, then present the overview.

`--fresh` starts the run from the first step. What the user declared about a device earlier
(`rce identify`), pairings, logins and the autostart decision are kept.
