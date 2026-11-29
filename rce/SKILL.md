---
name: rce
description: >
  Remote Control Everything - scan the user's own local network, identify what is on it (TVs,
  streaming boxes, speakers, lights, plugs, robot vacuums, consoles, PCs, printers) and control the
  devices that offer a local API: power, volume, apps, playback, lights, cleaning runs, Wake-on-LAN,
  remote commands on their own PCs. Use this skill whenever the user wants to find, list, identify,
  wake, switch, pair with or remote-control any device in their home or office network, asks "what
  is on my network", wants a remote for their TV or vacuum from the terminal, or mentions
  Chromecast, Android TV, Samsung/LG/Sony/Telefunken/Toshiba TV, Apple TV, Hue, Shelly, Tasmota, ESPHome, Kasa,
  Sonos, Denon, Roborock, Roomba, PlayStation, Xbox, FRITZ!Box or Wake-on-LAN - even when they do
  not say "scan" or "remote control" explicitly.
compatibility: Python 3.11+, Windows/macOS/Linux, same LAN as the devices. Creates its own venv.
---

# rce - Remote Control Everything

One command finds the devices around the user, a second one drives them. The scripts do the
network work and print JSON; your job is to run them, read the JSON, and talk to the user in
plain language. Run every command from the skill directory as
`python scripts/rce.py ...` (first run creates `scripts/.venv` and installs core packages, ~30 s).

## Ground rules (read these first)

1. **Own network only.** Scan and control only the network the user's machine is on and only
   devices the user owns or administers. If the user asks to scan or control someone else's
   network, decline.
2. **No bypassing.** Every adapter uses the manufacturer's intended local API and its consent
   step (PIN on screen, button press, account login). Never try default passwords, brute force,
   exploits or "workarounds" when a device refuses. Report the refusal and the official way in.
3. **Codes shown on a device may go through chat; passwords never.** A 6-digit TV code or a Hue
   button press is single-use and visible to the user, so they can tell you and you pass it to
   `rce pair --pin`. Account passwords, router passwords and Windows credentials are different:
   never ask for them, never accept them if offered, never repeat them. Those go through
   `rce login <adapter>`, which the **user runs in their own terminal**; it prompts with getpass.
4. **Confirm-first actions.** Actions marked `"confirm": true` in `capabilities` (shutdown,
   reboot, `run` on a PC, delete-like things) need the user's explicit yes **for that specific
   command**. Show the exact command, wait for the yes, then re-run with `--yes`. For `run`,
   show the exact shell command that will execute on the remote PC.
5. **Be honest about reach.** Some device classes are listed but not controllable (phones,
   Echo, Tuya, printers). Say so and explain why in one sentence; do not improvise hacks.

## Workflow

### 1. Scan

```
python scripts/rce.py discover
```

Takes 10-20 s. Shows a numbered table: id, name, IP, type, make/model, control
(`yes` / `after pairing` / `after login` / `no` / `paired`) and confidence. When stdout is not a
terminal (that is you) the output is JSON with the same fields plus `reasons`, `services`,
`open_ports`, `note`. Present it to the user as a short list grouped by controllable vs not.
Flags: `--cidr 10.0.0.0/24` to scan another subnet, `--no-fritz`, `--no-ports` (faster),
`--all` (include ARP-known but silent hosts), `--budget 10` (listen longer on quiet networks).

`python scripts/rce.py list` reprints the last scan without rescanning. Devices keep a stable
`id` (based on MAC) across scans; the user can `rename <device> <name>`.

### 2. Pick a device and look at what it can do

```
python scripts/rce.py capabilities <id|number|ip>
```

Lists each adapter with `available` (packages installed?), `paired`, `actions` and a
`next_step` when something is needed first. Typical next steps:

- `rce setup <extra>` - installs that adapter's Python packages into the venv (tell the user
  what gets installed, then run it; no confirmation needed for pip installs into the skill's
  own venv).
- `rce pair <id>` - one-time pairing (see below).
- `rce login <adapter>` - user runs it themselves (rule 3).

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
false). Map the user's words to actions yourself: "leiser" -> `volume_down`, "mach Netflix an"
-> `launch netflix`, "Fernseher aus" -> `off`. When a device has several adapters (Android TV:
remote + cast), `do` picks the first adapter that offers the action; force one with `--adapter`.

Power-on is special: devices in deep standby cannot be reached over the network. `on` on TVs
falls back to Wake-on-LAN; if nothing happens, tell the user which setting to enable (the
`hint` says so). Casting to a Chromecast-TV also wakes most TVs via HDMI-CEC.

## Phone remote (`rce serve`)

When the user wants to control devices from their phone, a tablet or any browser, set up the
built-in web remote instead of relaying every key press through chat:

```
python scripts/rce.py serve --background     # start now, prints http://<pc-ip>:8765/?token=...
python scripts/rce.py serve --install        # also start at every logon (user-level autostart, no admin)
python scripts/rce.py serve --url            # print the link again / check whether it runs
python scripts/rce.py serve --stop | --uninstall
```

Give the user the printed link to open on the phone (same Wi-Fi) and suggest "Add to Home
Screen". The link carries the access token once; the page remembers it. The page shows every
controllable device from the last scan and builds a remote from its capabilities: TVs get a
classic layout (power, volume, d-pad, apps), other devices a button grid. Confirm-first actions
ask on the phone. It uses the same adapters, inventory and pairing state as the CLI, so pair
and login steps still happen through you or the user's terminal.

Limits to tell the user: the PC must be awake and on the same network as the devices; the
first start may trigger a Windows Firewall prompt for Python (allow on private networks); the
link is only valid inside the home network. Waking the PC from a phone or reaching the remote
from outside needs the router-based setup described in `references/protocols.md` under
"Phone remote and remote access" (not built yet).

## Unknown or uncontrollable devices

When `controllable` is `no`, the JSON `note` explains why (cloud-only, phone, printer, protocol
needs a hub). For `unknown` devices, show the user what the scanner saw (`show <id>`: vendor,
hostnames, services, open ports) and look the class up in `references/protocols.md`. If a
generic protocol applies (a UPnP MediaRenderer, an HTTP device page on port 80), say so; do not
probe further than the scanner already did without asking.

## Troubleshooting

- **Empty or tiny scan**: VPN or guest Wi-Fi isolates clients; mDNS/SSDP need the same subnet.
  Ask the user to disconnect the VPN or run with `--cidr`. Windows Firewall may ask to allow
  Python once.
- **Device found yesterday, missing now**: it is asleep. `do <id> wake` if it has a MAC.
- **`not paired` / `InvalidAuth`**: the device dropped our credentials; `pair <id> --force`.
- **Package install fails**: some adapters wrap unmaintained libraries (see
  `references/protocols.md`, column "risk"). Tell the user the adapter is degraded to
  detection-only and what the manual route is.
- `python scripts/rce.py doctor` prints Python, network, package and keyring status.
  `doctor --deep` additionally checks every adapter's library against the adapter's API contract
  and reports `INCOMPATIBLE` with the exact symbols when an installed library version no longer
  fits. Run it whenever an adapter fails with an unexpected error (AttributeError, TypeError,
  ImportError) before trying anything else, and tell the user what it found.
- **Maturity.** `capabilities` shows `maturity` per adapter: `verified` (exercised on a real
  device), `replay` (tested against recorded device traffic) or `mock` (unit tests only). Say so
  honestly when a `mock` adapter is used for the first time ("this adapter has not been tried
  on a real device yet"), and treat its first failure as a finding to report, not as user error.
- On macOS and Linux the interpreter is usually `python3` instead of `python`.

## Where to look next

- `references/protocols.md` - per device class: library, discovery signature, pairing flow,
  capabilities, power-on behaviour, known risks, sources. Read the section for a class before
  explaining its limits to the user.
- `references/adding-an-adapter.md` - how adapters are built; use it when the user wants a new
  device class supported.
- `references/fingerprints.md` - how identification works and how to add a rule when a device
  is misidentified.
