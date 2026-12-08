---
name: rce
description: >
  Scans the user's own local network, identifies every device on it (TVs, speakers, lights, plugs,
  vacuums, consoles, PCs, printers, routers, heat pumps) and controls those with a local API:
  power, volume, apps, playback, lights, cleaning runs, Wake-on-LAN, commands on the user's own
  PCs. Also finds ways to reach devices without an adapter, shows what a device sends, displays
  readings (temperatures, power, ink) and serves a phone remote. Amazon Echo is controlled through
  the vendor's cloud once the user agreed. Use when the user wants to find, list, identify, wake,
  switch, pair with or remote-control a device in their home or office network, asks what is on
  their network or what a device sends, wants to see a device's temperatures, power or levels, or
  mentions Chromecast, Android TV, Samsung, LG, Sony, Philips or Vestel TVs, Apple TV, Hue,
  Shelly, Tasmota, ESPHome, Kasa, Sonos, Denon, Roborock, Roomba, PlayStation, Xbox, FRITZ!Box,
  Alexa, Echo, Sonoff, Modbus or Wake-on-LAN.
compatibility: Python 3.11+, Windows/macOS/Linux, same LAN as the devices. Creates its own venv.
---

# rce - Remote Control Everything

The scripts do the network work and print JSON; your job is to run them in the fixed order
below, read the JSON, and talk to the user in plain language. Run every command from the skill
directory as `python scripts/rce.py ...` (first run creates `scripts/.venv` and installs core
packages, ~30 s).

## Ground rules (read these first)

1. **Own network only.** Scan and control only the network the user's machine is on and only
   devices the user owns or administers. In someone else's network (a friend's home, the office)
   only when its owner asks for it, and in a place of its own (see "Another network: places").
2. **No bypassing.** Every adapter uses an interface the manufacturer built for its own apps
   and its consent step (PIN on screen, button press, account login). Never try default
   passwords, brute force, exploits or "workarounds" when a device refuses. Report the refusal
   and the proper way in.
3. **Local first; cloud only by agreement.** Prefer the local way whenever one exists. When a
   device has no local control at all (Amazon Echo), or the local way is clearly limited, a
   cloud route through the user's own vendor account is allowed, but only after you have agreed
   it with the user during setup. Before the first use of a cloud adapter, tell them in plain
   words: which company's cloud the commands go through, whether the interface is official or
   an unofficial one that can stop working, what login it needs, and that it only works with
   internet. `capabilities` carries this as `cloud` (text is ready to relay). After their
   explicit yes run `rce cloud allow <adapter>`; without it every action of that adapter is
   refused with `needs_cloud_consent`. Never grant it on your own, and do not re-ask once it is
   granted (`rce cloud list` shows the state; `rce cloud revoke <adapter>` takes it back).
4. **Codes shown on a device may go through chat; passwords never.** A 6-digit TV code or a Hue
   button press is single-use and visible to the user, so they can tell you and you pass it to
   `rce pair --pin`. Account passwords, router passwords and Windows credentials are different:
   never ask for them, never accept them if offered, never repeat them. The **user types them
   themselves**, in one of two places, whichever they have at hand: the login form on the device's
   page in the phone remote (every login has one; `rce serve --url` prints the link), or
   `rce login <adapter>` in their own terminal. A user who talks to you from their phone cannot
   reach a terminal on the PC: give them the phone remote's link and the name of the device.
5. **Confirm-first actions.** Actions marked `"confirm": true` in `capabilities` (shutdown,
   reboot, `run` on a PC, delete-like things) need the user's explicit yes **for that specific
   command**. Show the exact command, wait for the yes, then re-run with `--yes`. For `run`,
   show the exact shell command that will execute on the remote PC.
6. **Be honest about reach.** Some device classes are listed but not controllable (phones,
   printers, devices whose only route is a cloud nobody has agreed to). Say so and explain why
   in one sentence; do not improvise hacks.
7. **Every device gets settled.** No device stays "unknown". Its type, its maker and a verdict
   on its control route are found, in this order: the scan, a look for a way to talk to it, every
   port, listening, a capture where the router can record, and last a question to the user.
   What a device can do is found out from the device itself and its traffic, not from the
   maker's documentation. A value that can be read but has no name (a register of a heat pump)
   is named together with the user: show the value, they compare with the device's display.
   This stays inside rules 1 and 2: connects, reading requests and listening; no passwords
   tried, no traffic redirected, nothing decrypted.

## The fixed procedure

Every call goes the same way. Do not choose your own order, do not skip a step, do not add one.
The commands hold the order; you run them and do what they ask.

**Every call of this skill starts with exactly this command, before anything else:**

```
python scripts/rce.py check
```

- `"needs_baseline": true` -> there is no picture of this network yet: Procedure A.
- `"other_network": true` -> see "Another network: places".
- otherwise -> Procedure B.

Both procedures answer with one JSON document. As long as it has `"done": false` it carries
`need`: something only the user can do. Then:

1. Do what `need.ask` says, in the user's language. Ask one thing at a time.
2. Run the command `need` names for the user's answer (`run`, or `yes` / `no` / `skip` /
   `declined` / `answer`).
3. Read the new result. Repeat until `"done": true`.

### Procedure A: the exact picture

Runs once after installation and whenever the user asks for a full scan (`/rce-full`).
Takes about 1.5 minutes plus about 1 minute per device that cannot be identified at once.

Copy this checklist and tick it off as `progress` in the results reports the steps done:

```
Baseline:
- [ ] A1 network checked
- [ ] A3 everything scanned, 30 s listened
- [ ] A4 control route and verdict for every device
- [ ] A2 router login for captures (or declined)
- [ ] A5 unresolved devices settled
- [ ] A6 abilities of every device collected
- [ ] A7 packages installed; pairings, logins, cloud decisions done or skipped
- [ ] A8 phone remote running, autostart decided
- [ ] A9 baseline saved, overview shown
```

Start it with `python scripts/rce.py baseline` (allow 5 minutes for the command). The `need`
it can return, and what to do:

| `need.id` | What it is | What you do |
|---|---|---|
| `network` | VPN, a network Windows calls Public, guest Wi-Fi or a blocked firewall would leave gaps | Tell the user each finding and its fix. After the fix: `run`. Only when the user says to go on anyway: `run_anyway` |
| `other_network` | another router than the one the stored devices belong to | "Another network: places" |
| `router_login` | a router that can record traffic is there, without a stored login | Ask the user to log in on the router's page in the phone remote (rule 4) and say why. Then `run`; if they decline: `declined` (the router's login is then not asked again in this run) |
| `capture` | devices are still unresolved and the router can record | Tell the user which devices, that only who they talk to is recorded for 2 minutes, and to use each one once now. Then `run` at once, with a timeout of at least 4 minutes |
| `identify` | devices nothing could settle | Per device, show the user what `devices` lists and ask what it is. Store each answer with `answer`, then `run` |
| `setup` | one pairing, login or cloud decision | Do this one step with the user (sections 3 and 2 below; rules 3 and 4), then `run`. If the user does not want it: `skip` |
| `autostart` | the phone remote can start at every logon | Ask once, with everything `ask` lists, including how to remove it. Then `yes` or `no`, then `run` |

A device is settled when its type, its maker and a verdict on its control route are known.
What it can do is then collected from the device itself (its announcements, its own service
description, its app list, its status pages, what it was heard and seen sending, a reading
status query), never from the maker's documentation: `python scripts/rce.py abilities <device>`
shows the list with the source of every entry.

### Procedure B: every other call

`python scripts/rce.py check` did it already (about 10 seconds): every device reachable, every
controllable device asked for its status, a look for devices the picture does not know.

1. If the result has `need` (`capture` or `identify` for a device that is new), handle it as in
   Procedure A; `run` continues the check.
2. For every entry in `problems` (a control route that stopped answering), tell the user the
   `summary` and do the `next_step`.
3. Present the overview.
4. Then do what the user asked for.

### The overview

`overview` in a finished result is the same every time. Present it in the user's language with
exactly these sections in exactly this order, leaving out the empty ones, nothing added:

1. Changed since last time (`changes`)
2. Controllable
3. Needs one more step
4. Readable values
5. Not controllable, each with its reason
6. Not identified
7. Not reachable
8. The phone remote link (`phone_remote`), always last

One line per device: name, type, and the `detail` of its row. `overview.text` has the same as
plain text.

## Commands in detail

### 1. Scan

```
python scripts/rce.py discover
```

The procedures scan on their own. Use `discover` by itself only when the user asks to look at
the network without changing the picture, or to scan another segment (`--cidr`).
Takes 10-20 s. The output is JSON: per device `id`, `name`, `ip`, type, make/model, `reasons`,
`services`, `open_ports`, `note`.
Flags: `--cidr 10.0.0.0/24` to scan another subnet, `--no-fritz`, `--no-ports` (faster),
`--all` (include ARP-known but silent hosts), `--budget 10` (listen longer on quiet networks).

A device does not have to answer a ping to be found: one that answers the network's address
question (ARP) or a TCP connect is listed too (phones, doorbells, PCs behind a firewall). Names
come from the device's own announcements, from the router's DNS and from NetBIOS, on any router.
When the user misses a device: is it on, and in the same network and not a guest Wi-Fi?
`meta.warnings` names what stands in the way; in a network larger than /22 only this computer's
and the router's segment are asked (`--cidr` scans another one).

`python scripts/rce.py list` reprints the stored picture. Devices keep a stable `id` (based on
MAC) across scans; the user can `rename <device> <name>`.

### 2. What a device can do

```
python scripts/rce.py capabilities <id|number|ip>
```

Lists each adapter with `available` (packages installed?), `paired`, `actions` and a
`next_step` when something is needed first. Typical next steps:

- `rce setup <extra>` - installs that adapter's Python packages into the venv (tell the user
  what gets installed, then run it; no confirmation needed for pip installs into the skill's
  own venv).
- `rce pair <id>` - one-time pairing (see below).
- `rce login <adapter>` - user runs it themselves (rule 4). `rce logout <adapter>` removes it.
- `rce cloud allow <adapter>` - only after the user said yes to what the adapter's `cloud`
  entry describes (rule 3). An action of such an adapter without it returns
  `needs_cloud_consent` (exit code 7) and sends nothing.

Amazon Echo: after consent and `rce login alexa`, `do <echo> speak <text>`, `announce`,
`volume 30`, `play` / `pause` / `next`, `music <phrase>`, `routine <name>`, and
`ask <request>`, which is handled as if spoken to Alexa and therefore reaches everything linked
in the user's Alexa app (plugs, lights, thermostats of other brands). With several Echos, rce
needs to know which is which once: `do <echo> devices`, then `do <echo> link "<name>"`.

### 3. Pairing (TVs, Apple TV, Hue, Roomba, ESPHome ...)

```
python scripts/rce.py pair <id>              # starts a background session; TV shows a code
python scripts/rce.py pair <id> --pin 123456 # user told you the code
python scripts/rce.py pair <id> --status     # where are we?
python scripts/rce.py pair <id> --cancel
```

The first call returns `"state": "waiting_pin"` with a message saying what the user has to do
(read a code, press the bridge button, accept a popup on the TV). Relay that message, wait for the
user's answer, then submit it. The session times out after 120 s; just start again if it does.
Samsung and LG TVs show an Allow/Deny popup instead of a code: tell the user to press Allow, then
poll `--status` until `done`. Pairing credentials are stored in `~/.rce/` (file permissions are
restricted to the user).

### 4. Act

```
python scripts/rce.py do <id> <action> [args...] [--adapter name] [--yes]
```

Examples: `do tv launch netflix`, `do tv volume_down`, `do tv off`, `do speaker volume 25`,
`do lamp on`, `do vacuum start`, `do pc wake`, `do pc shutdown --yes`. The result JSON has
`ok`, `message`, `data` (fresh status when available) and `hint` (what to try when `ok` is
false). Map the user's words, in whatever language, to actions yourself: "quieter" ->
`volume_down`, "put Netflix on" -> `launch netflix`, "TV off" -> `off`. When a device has several adapters (Android TV:
remote + cast), `do` picks the first adapter that offers the action; force one with `--adapter`.

Power-on is special: devices in deep standby cannot be reached over the network. `on` on TVs
falls back to Wake-on-LAN; if nothing happens, tell the user which setting to enable (the
`hint` says so). Casting to a Chromecast-TV also wakes most TVs via HDMI-CEC.

## Scenes

A scene is a named sequence of actions across devices ("movie night": TV on, wait, Netflix,
light off). Build one when the user describes a routine or asks for a shortcut:

```
python scripts/rce.py scene save movie-night "living-room-tv on" "wait 20" "living-room-tv launch netflix" "floor-lamp off"
python scripts/rce.py scene run movie-night    # also: list, show <name>, delete <name>
```

Each step is `"<device> <action> [args]"` or `"wait <seconds>"`. Confirm-first actions cannot be
part of a scene. Try each step with `do` first so the scene is built from things that work; put a
`wait` after powering a TV on. Saved scenes appear as buttons at the top of the phone remote.

## Phone remote (`rce serve`)

When the user wants to control devices from their phone, a tablet or any browser, set up the
built-in web remote instead of relaying every key press through chat:

```
python scripts/rce.py serve --background     # start now, prints http://<pc-ip>:8765/?token=...
python scripts/rce.py serve --url            # print the link again / check whether it runs
python scripts/rce.py serve --stop
python scripts/rce.py autostart on           # start at every logon (one file in the user's autostart folder, no admin)
python scripts/rce.py autostart off          # remove that again; `autostart status` shows which it is
```

Give the user the printed link to open on the phone (same Wi-Fi) and suggest "Add to Home
Screen". The link carries the access token once; the page remembers it. The page shows every
controllable device from the last scan and builds a remote from its capabilities: TVs get a
classic layout (power, volume, d-pad, apps), other devices a button grid. Confirm-first actions
ask on the phone. It uses the same adapters, inventory and pairing state as the CLI. Every one-time
step can be done on that page without the PC: pairing (start, type the code), each login (a form
on the device's page; a login that needs a second step, such as an e-mailed code, keeps the form
open) and the decision about a vendor cloud. The page is plain HTTP inside the home network and
says so next to a password field.

Limits to tell the user: the PC must be awake and on the same network as the devices; the
first start may trigger a Windows Firewall prompt for Python (allow on private networks); the
link is only valid inside the home network. Waking the PC from a phone or reaching the remote
from outside is not something rce sets up; `references/protocols.md` ("Phone remote and remote
access") says why and what it would take.

## When something does not work

Do not guess and do not retry blindly. One command tells you at which layer it breaks:

```
python scripts/rce.py diagnose <device>
```

It checks, in order: known, reachable, adapter, library, ports, access, protocol. Read
`failed_stage`, `summary` and `next_step` from the JSON, tell the user in one or two sentences
what is wrong, and do what `next_step` says (wake it, enable a setting on the device, pair,
log in, install a package). `references/troubleshooting.md` has the table per stage; read it
the first time a diagnosis fails.

Three things to keep straight:

- **Maturity.** `capabilities` and `diagnose` show `maturity` per adapter: `verified` (worked on
  a real device), `replay` / `simulated` (end-to-end against a simulator), `mock` (unit tests
  only). The first time a non-verified adapter is used, say so once ("this device type has not
  been confirmed on a real device yet"). If it then fails at `protocol`, that is a finding about
  rce, not the user's mistake.
- **Reports.** `python scripts/rce.py report <device> --note "<what the user saw>"` writes an
  anonymised report (no addresses, names, serials or credentials) and prints it. Offer it after
  a failure of a non-verified adapter or a misidentification; show the text, say where the file
  is, and leave posting it to the user.
- **Unexpected errors** (AttributeError, TypeError, ImportError, "crashed"): run
  `doctor --deep`. It checks every adapter's library against the adapter's API contract and names
  the exact symbol that no longer fits.

Quick cases that need no diagnosis: an empty or tiny scan means VPN, guest Wi-Fi or client
isolation (ask; `--cidr` scans another subnet; Windows Firewall may ask once to allow Python). A
device that was there yesterday is asleep: `do <device> wake`. `not paired` / `InvalidAuth` after
it worked before: `pair <device> --force`. On macOS and Linux the interpreter is `python3`.

## Another network: places

Everything rce stores (devices, pairings, logins, cloud consent, scenes, panels, the phone
remote's link) belongs to the network it was found in. When the user is somewhere else with
this computer (a friend's home, the office), switch before the first scan:

```
python scripts/rce.py place                    # the place in use and the ones that exist
python scripts/rce.py place use <name>         # e.g. toms-flat; `place use home` goes back
python scripts/rce.py place remove <name> --yes    # only after the user said so
```

A new place starts empty, so the next `check` answers `needs_baseline`: Procedure A. The phone
remote restarts with another link; give the user the new one from the output. If `check`,
`baseline` or `discover` answers with `other_network` (exit 8), another router answered and
nothing was saved: ask the user where they are,
then `place use <name>` and scan again, or `discover --same-place` if they replaced their
router at home. In someone else's network everything is the owner's decision: they ask for the
scan, type their own passwords, and agree to any cloud route themselves.

## Every device: ways in, traffic, readings

Rule 7 in commands. Details, the panel format and how to build a panel are in
`references/reading-devices.md`; read it before building one.

```
python scripts/rce.py survey [<device>] [--all-ports]   # ways to talk to it, best first, with a verdict
python scripts/rce.py listen [--seconds 20]             # what devices announce on their own (passive)
python scripts/rce.py capture [<device> ...]            # what they send, recorded by the router (FRITZ!Box)
python scripts/rce.py panel <device> [spec | set <file.json> | remove]   # its readings
```

- **`survey`** gives each way a state: `ready`, `readable` (values without a login),
  `needs_pairing`, `needs_login`, `needs_agreement` (cloud), `needs_key` (a local protocol that
  needs a key from the vendor account, e.g. Tuya), `open` (a port answers, nothing speaks it
  yet). Pass on the `verdict` and do the `next` step. No way found: say so with the reason and
  follow `next` (a capture, or listening longer).
- **`listen`** needs nothing and sends nothing. **`capture`** works where the router is a
  FRITZ!Box, needs its login, which the user types themselves (rule 4), and keeps only who the
  device talked to, never contents. On other routers it says so; offer `listen` instead. Only
  encrypted connections to the vendor and no open port means cloud-only; say that plainly.
- **`panel`**: a device with a panel shows its values at the top of its page in the phone
  remote (heat pump: outside, flow, return, hot water, compressor; meter: power; printer: ink;
  router: throughput). When the survey says `readable` or `open` and the values matter to the
  user, build the panel: find where the values are, name each value together with the user
  (rule 7; never present a guess as a fact), write the spec, `panel <device> set <file>`, check
  the first read, then point the user to the device in the phone remote. A panel only reads;
  switching a device is an adapter with confirm-first actions.

The phone remote shows the same under "Connection & traffic" on every device's page, with
buttons to survey, listen and record again.

When `controllable` is `no`, the JSON `note` says why (cloud-only, phone, protocol needs a hub):
pass that on in one sentence; do not improvise control. For a closer look at one port or
service, `probe` shows what a device offers over open, documented protocols:

```
python scripts/rce.py probe <device> ports | mdns | upnp | dial | http <port> [path]
python scripts/rce.py probe <device> upnp-call <service> <Action> [Name=value ...] [--yes]
```

A UPnP MediaRenderer found this way can be driven with `--adapter dlna`. Read-only UPnP actions
(Get..., List..., Browse...) run directly; anything that changes the device needs the user's yes
for that exact call, then `--yes`. An HTTP 401/403 is where probing ends: name the official
pairing route, never try passwords. Details and limits are in `references/troubleshooting.md`.

## Where to look next

- `references/protocols.md` - per device class: library, discovery signature, pairing flow,
  capabilities, power-on behaviour, known risks, sources. Read the section for a class before
  explaining its limits to the user.
- `references/reading-devices.md` - survey states, what listening and capturing show, the panel
  spec and how to build a panel for a concrete device. Read it before building a panel.
- `references/adding-an-adapter.md` - how adapters are built; use it when the user wants a new
  device class supported.
- `references/fingerprints.md` - how identification works and how to add a rule when a device
  is misidentified.
- `references/troubleshooting.md` - what to do per failed diagnosis stage, how far `probe` may
  go, when to offer a report. Read it the first time `diagnose` reports a failure.
