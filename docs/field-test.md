# Field test in another home

rce has so far seen one network. This is the plan for trying it in a second one: what to bring,
what to do there, what to write down. The point is to find what breaks on devices and routers
that were never on the developer's desk, so a failure with a report is a good result.

## Three ways to bring it

| | When | What is needed |
|---|---|---|
| **A. Your laptop in their Wi-Fi** | fastest; nothing is installed on their side | the laptop with the skill; a *place* for their network (below) |
| **B. Their computer, from GitHub** | they want to keep using it | Claude Code, Python 3.11 - 3.13, git; their GitHub account invited to the private repo |
| **C. Their computer, from a zip** | no GitHub account | Claude Code, Python 3.11 - 3.13; `dist/rce-skill.zip` unpacked into `~/.claude/skills/` |

For B, on their computer:

```powershell
git clone https://github.com/EinSchnitzelchen/remote-control-everything "$env:USERPROFILE\remote-control-everything"
```

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\remote-control-everything\install.ps1"
```

(macOS / Linux: `git clone ... ~/remote-control-everything && sh ~/remote-control-everything/install.sh`.)
The install script links the skill into Claude Code and runs `rce doctor`; the first run builds
the skill's own virtualenv and takes about half a minute.

For C, unpack the zip into `~/.claude/skills/`: it holds the two folders `rce` and `rce-full`, so
`SKILL.md` ends up at `~/.claude/skills/rce/SKILL.md`. Then run
`python ~/.claude/skills/rce/scripts/rce.py doctor` once.

## A. Your laptop: use a place

Everything rce stores belongs to one network. Before the first scan in their Wi-Fi:

```
python scripts/rce.py place use <name>        # e.g. toms-flat; creates an empty place and switches
```

From then on devices, pairings, logins, cloud consent, scenes, panels and the phone remote's
link are theirs and separate from home. The phone remote restarts with a new link for the place.
If this step is forgotten, the scan notices the other router, saves nothing and says so.

Back home: `python scripts/rce.py place use home`. When the test data is no longer needed:
`python scripts/rce.py place remove <name> --yes` (copy `~/.rce/places/<name>/reports` first if
reports were written).

## On site

It is their network: scan it because they asked, let them type their own passwords (the login
forms in the phone remote, never through chat), and every cloud route is their decision.

1. Join the normal Wi-Fi, not the guest network (guest networks isolate devices). VPN off.
2. In Claude Code: `/rce`. The first call in a network builds the exact picture (`rce baseline`):
   scan, listening, a verdict per device, harder looks at devices that stay unidentified.
   Windows Firewall may ask once to allow Python: allow it for private networks.
3. Claude stops wherever only a person can go on: a network obstacle, the router login, a code
   from a TV, a login, a cloud decision, the name of a device nothing could identify.
4. The run ends with the overview and the phone remote's link: open it on a phone in the same Wi-Fi.

## What to try, and what a pass looks like

| Step | Pass | If not |
|---|---|---|
| Exact picture (`/rce`, first call) | every device their router lists as online is in the overview, none "not identified" | note which are missing and how they are connected (guest Wi-Fi, repeater, LAN) |
| Identification | class and maker are right for TVs, speakers, lights, consoles, router | `rce report <device>` |
| One TV or speaker | pairing works, power / volume / an app react | `rce diagnose <device>`, then `rce report <device>` |
| One light or plug | on / off reacts within a second | same |
| Phone remote | page opens, device page shows the right layout, a key press reaches the device | note phone model and browser |
| Survey (`rce survey`) | each device has a verdict that matches reality (cloud-only devices say so) | note device and what is wrong |
| Listening (`rce listen --seconds 30`) | devices that announce themselves show up with a readable summary | note silent devices |
| Capture (`rce capture <device>`) | only with a FRITZ!Box and only if they log in themselves; summary names the vendor's servers | **first run on a real box**: keep the exact message if it fails |
| Readings (`rce panel <device>`) | printer ink, router throughput, Shelly power show plausible values | `rce panel <device>` output |
| A device with measurements (heat pump, inverter, wallbox, meter) | survey says `readable` or `open` | write down maker, exact model, and what the survey said; the panel is built from the maker's register list afterwards |

## What to bring back

- `rce doctor` output (Python version, platform, which packages installed).
- For every device that was misidentified or did not react: `rce report <device> --note "what happened"`.
  Reports are anonymised (no addresses, names, serials, credentials); let the owner read them.
- The scan summary line and how long the scan took.
- Router make and model; whether the home uses repeaters / mesh.
- Anything Claude said that was wrong or confusing, in a sentence.

## Known limits to expect

- Adapters marked `mock` or `simulated` in `rce capabilities` have not met a real device yet.
  Verified so far: Vestel TVs, Google Cast, DLNA volume, Wake-on-LAN.
- Routers other than FRITZ!Box: no host list from the router and no capture; scanning,
  listening and the survey work the same.
- Tuya / Smart Life devices are found and explained, not controlled (local key needed).
- Xbox: the adapter's library installs on Python 3.11 only; on 3.12 / 3.13 `rce setup xbox` fails and
  says why. Everything else works on 3.11 - 3.13.
- Ring, Blink, Ecovacs: cloud only, listed with the reason.
- The phone remote speaks plain HTTP inside the home network; the login forms say so.
- No shipped heat pump profile: a panel is built per model.
