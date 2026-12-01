# rce - Remote Control Everything

A [Claude Code](https://claude.com/claude-code) skill that turns Claude into a remote control
for your own home network: it scans the LAN, works out what every device is, and drives the ones
that offer a local API - TVs, streaming boxes, speakers, lights, plugs, robot vacuums, consoles,
PCs and your router.

```
/rce                       ->  "I found 16 devices. Controllable now: MagentaTV ONE (Android TV),
                                Sony Bravia, FRITZ!Box ... After pairing: ... Not controllable: ..."
"turn the TV on and open Netflix"
"make the living room lamp warm white at 40 %"
"send the vacuum home"
"wake my desktop and lock it"
```

## How it works

1. **Discover** - ARP table, parallel ping sweep, mDNS/DNS-SD, SSDP/UPnP, optional FRITZ!Box
   host list, TCP signature ports and an offline MAC-vendor database, all in ~15 s, no admin
   rights, no Npcap/nmap.
2. **Identify** - Home Assistant's discovery fingerprints (as data) plus our own rules give each
   host a class, a confidence and the adapters that can drive it.
3. **Control** - one adapter per protocol, all speaking the manufacturer's intended local API:
   Google Cast, Android TV Remote v2, Samsung Tizen, LG webOS, Sony Bravia, Vestel SmartCenter
   (Telefunken, Toshiba, JVC, Hitachi ...), Apple TV, Fire TV (ADB), Philips Hue, Shelly, Tasmota, ESPHome, TP-Link Kasa/Tapo, Sonos, Denon/Marantz, DLNA,
   Roborock, Xiaomi miIO, iRobot Roomba, PlayStation, Xbox, Windows (WinRM), Linux/macOS (SSH),
   FRITZ!Box (TR-064) and Wake-on-LAN.
4. **Remember** - paired devices and tokens live in `~/.rce/` so the next session controls
   them instantly. Passwords go to the OS credential store, never to disk.

See `references/protocols.md` for every class, what is needed once (PIN, button press, account
login) and what it can do.

## Install

Requirements: Python 3.11+, Windows / macOS / Linux, same network as the devices.

```powershell
git clone https://github.com/EinSchnitzelchen/remote-control-everything "$env:USERPROFILE\remote-control-everything"
```

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\remote-control-everything\install.ps1"
```

On macOS and Linux: clone to `~/remote-control-everything` and run `sh install.sh` in it. The
install script links the `rce` folder of the checkout to `~/.claude/skills/rce` (so `git pull`
updates the skill) and runs the environment check.

Then one command, or just ask Claude to "set up my devices":

```
python scripts/rce.py onboard
```

It creates a private virtualenv in `scripts/.venv`, scans the network, installs only the
packages your devices need (with `uv` when it is installed, otherwise pip) and prints a
checklist: which devices work right away, which need a code from their screen, which need a
login, and what is in the way (VPN, guest Wi-Fi, firewall) if the scan found little.

## Phone remote

```
python scripts/rce.py serve --install
```

starts a small web server on the PC (and at every logon) and prints a link like
`http://192.168.178.60:8765/?token=...`. Open it on your phone in the same Wi-Fi and add it to
the home screen: every controllable device gets a remote built from its capabilities, TVs with a
classic layout. Same adapters, same pairing state as Claude and the CLI; nothing leaves your
network. `rce serve --url` prints the link again, `--stop` and `--uninstall` undo it.

On the phone you can rename devices, sort them into rooms, mark favourites, hide what you never
use, log in to vendor accounts, enter pairing codes, run a connection check, and start scenes
(`python scripts/rce.py scene save filmabend "tv on" "wait 20" "tv launch netflix" "lamp off"`).
The page speaks German and English. A key press reaches the device in about 10 ms.

The PC has to be awake. Waking it from the phone and reaching the remote from outside the home
network are planned as a second stage on top of a FRITZ!Box (port share with auto wake, set up
through TR-064).

## Another network

Everything rce stores belongs to the network it was found in. With the computer in another
network (a friend's home, the office), give that network a place of its own first:

```
python scripts/rce.py place use toms-flat     # empty place for that network; `place use home` goes back
```

Devices, pairings, logins, scenes, panels and the phone remote's link are then kept apart. A
scan behind another router without this step saves nothing and says so. `docs/field-test.md`
in the repository is the checklist for trying rce in a second home.

## Using it without Claude

The CLI stands on its own:

```
python scripts/rce.py discover            # table of devices
python scripts/rce.py capabilities tv     # what can we do with device "tv"
python scripts/rce.py pair tv             # start pairing; TV shows a code
python scripts/rce.py pair tv --pin 123456
python scripts/rce.py do tv launch netflix
python scripts/rce.py do tv volume_down
python scripts/rce.py login fritz         # interactive, asks for the router password
python scripts/rce.py doctor
```

Add `--json` (or pipe the output) for machine-readable results.

## Safety model

- Scans only the subnet your machine is on. Use it on networks you own or administer.
- Uses only the interfaces vendors built for their own apps, with their consent flows (PIN on
  screen, button press, account login). No default-password guessing, no exploits, nothing that
  bypasses a device's own pairing.
- Local first. A device with no local API at all (Amazon Echo) can be controlled through the
  vendor's cloud, but only after you agreed to exactly that: `rce cloud show alexa` says what it
  means, `rce cloud allow alexa` records your yes, `rce cloud revoke` and `rce logout` undo it.
  Without it such an adapter sends nothing and installs nothing. `rce cloud list` shows every
  adapter that touches a cloud and how.
- Codes shown on a device (TV PIN) may be relayed through Claude; passwords are typed by you
  only, in the login form of the phone remote or in your own terminal via `rce login`, and what
  has to be kept is stored in the OS keyring (Windows Credential Manager,
  macOS Keychain, Secret Service), never in chat or in `devices.json`.
- Destructive actions (shutdown, reboot, remote shell commands) require `--yes`; the skill
  instructs Claude to show the exact command and get your approval first.

## Project layout

```
rce/
├── SKILL.md                 what Claude reads
├── scripts/
│   ├── rce.py               CLI entry point (bootstraps the venv)
│   ├── bootstrap.py         venv + requirements handling
│   ├── requirements-*.txt   core + one file per adapter
│   └── rce/
│       ├── discovery/       arp_table, ping_sweep, mdns, ssdp, portprobe, fritz_tr064
│       ├── fingerprints/    HA zeroconf/ssdp tables (JSON) + rce additions
│       ├── adapters/        one module per protocol, common base
│       ├── identify.py      evidence -> class / adapters
│       ├── scan.py          orchestration
│       ├── inventory.py     ~/.rce/devices.json
│       ├── pairing.py       background pairing sessions
│       ├── cloud.py         which adapters use a vendor cloud, and the user's consent
│       ├── sidecar.py       helper processes in their own Python environment
│       ├── sidecars/        the helper scripts (alexa)
│       └── secrets.py       OS keyring wrapper
├── references/              protocols.md, fingerprints.md, adding-an-adapter.md
├── tests/                   pytest, libraries mocked
└── evals/                   skill test prompts (claude plugin eval format)
```

## How it is tested

Most adapters have never met their device, so the tests are layered to catch what mocks cannot:

| Layer | What it proves | Where |
|---|---|---|
| Unit tests | the adapter's logic, with the library mocked | `tests/test_<adapter>.py` |
| API contracts | every library symbol the adapter uses exists with that call shape in the *installed* version | `tests/test_contracts.py`, `rce doctor --deep` |
| Conformance | with the real library: no crash, no hang, a helpful hint when the device refuses, answers nonsense or stays silent | `tests/test_conformance.py` |
| Simulators | the adapter end to end over real sockets against a fake device that speaks the protocol: replaying traffic recorded from a real device (Vestel) or written from the vendor's documentation, independently of the adapter (Shelly, Tasmota, eWeLink, UPnP renderer) | `tests/sims/`, `tests/test_sim_*.py` |
| Platform paths | macOS and Linux branches of discovery, network detection and autostart, fed with captured command output | `tests/test_platforms.py` |
| CI matrix | all of the above on Windows, macOS, Linux with Python 3.11-3.13; weekly against the newest library releases | `.github/workflows/ci.yml` |

Each adapter carries a `maturity`, shown by `rce capabilities`, `rce diagnose` and the phone
remote: `verified` (worked on a real device), `replay` (simulator fed with recorded traffic),
`simulated` (simulator written from vendor documentation) or `mock` (unit tests only). Verified
so far: Vestel TVs (Telefunken), Google Cast, DLNA volume, Wake-on-LAN.

## When a device does not work

```
python scripts/rce.py diagnose <device>     # which layer fails: reachable, library, ports, access, protocol
python scripts/rce.py probe <device> upnp   # what an unsupported device offers over open protocols
python scripts/rce.py survey                # for every device: the ways to talk to it, best first
python scripts/rce.py listen                # what devices announce on their own (passive)
python scripts/rce.py capture <device>      # what a device sends, recorded by your FRITZ!Box
python scripts/rce.py panel <device>        # a device's readings: heat, power, ink, throughput
python scripts/rce.py report <device>       # anonymised report (no addresses, names, serials, credentials)
```

`diagnose` names the failing stage and the next step, including the setting that has to be
enabled on the device. The report is what turns an untested device into a supported one: attach
it to an issue. The phone remote has the same check behind "Check connection".

## Contributing

`references/adding-an-adapter.md` explains the adapter contract and the test expectations.
Run the tests with `python scripts/bootstrap.py dev --all`, then
`<venv python> -m pytest` (`python scripts/bootstrap.py --print-python` prints the interpreter);
add `-m "slow or not slow"` for the timeout tests.

## License

MIT. Discovery fingerprint tables are derived from Home Assistant (Apache-2.0), see `NOTICE`.
