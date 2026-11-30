# When a device does not do what it should

For Claude. Start every investigation with one command and act on its answer; do not guess.

```
python scripts/rce.py diagnose <device>
```

It walks seven stages and stops being useful to guess at the first `FAIL`. The JSON has
`failed_stage`, `summary`, `next_step` (what to do) and `maturity_note`.

## By failed stage

| failed_stage | What it means | What you do |
|---|---|---|
| `reachable` | No ping, no ARP entry, no open port. The device is off, asleep, moved to another address, or in another network. | If it has a MAC: `do <device> wake`, wait 20-30 s, `discover`. Otherwise ask the user to switch it on. If it is on: ask about VPN, guest Wi-Fi, mesh "client isolation". |
| `adapter` | rce has nothing for this device class. | Tell the user plainly and why (`next_step` carries the reason). Offer `probe` (below) to see what the device offers over open protocols. Do not improvise control. |
| `library` | Package missing, or the installed version no longer matches the adapter's API contract. | Missing: `setup <extra>`. Mismatch: say that a library update broke this adapter, reinstall as `next_step` says, and suggest `report`. Do not patch library calls by hand during a user session. |
| `ports` | The device answers, but none of the protocol's ports is open. | Most often the feature is disabled on the device; `next_step` names the setting (e.g. "Virtual Remote", "ADB debugging", "Network Control: Always On"). Second cause: misidentified device; look at `show <device>` and `probe <device> ports`. |
| `access` | Pairing or login missing, or the device is only reachable through a vendor cloud the user has not agreed to. | `pair <device>` (codes may come through chat) or let the user run `login <adapter>` / use the phone form (passwords never through chat). For the cloud case: relay the adapter's `cloud.summary`, and only after an explicit yes run `cloud allow <adapter>`. |
| `protocol` | Everything is in place and the real request still fails. | Read `detail` and `hint`. "crashed" or "hung" is an adapter bug: run `doctor --deep`, then `report <device>` and show the user the report. A refusal from the device (wrong key, not allowed) is not a bug: follow the hint. |

`needs_cloud_consent` (exit code 7) from `do` is not a failure to diagnose: it is the cloud rule
at work. Nothing was sent. Ask the user as described in SKILL.md rule 3.

Alexa specifics: "Amazon did not accept the login" means a wrong password, an expired or SMS
code (it must come from an authenticator app), or Amazon waiting for the user to approve the new
sign-in by e-mail or in the app; approve, then `login alexa` again. "not known yet which Echo
this is" needs `do <echo> link "<name>"` once. An Echo that reacts with a delay of a second or
two is normal: the command travels through Amazon.

When `ok` is true and the user still sees nothing happen: the command reached the device but
the device ignored it. Typical: TV in the wrong input, app not installed, volume controlled by a
soundbar (CEC), a child lock. Say what you verified ("the TV accepted the key") and ask what they see.

## Maturity sets expectations

`capabilities` and `diagnose` show the adapter's `maturity`:

- `verified`: worked on a real device of this kind. A failure is most likely setup or state.
- `replay` / `simulated`: passes end-to-end against a simulator (recorded traffic / vendor
  documentation). The protocol logic is sound; quirks of a concrete model may still bite.
- `mock`: only unit-tested. Treat the first real use as a trial, tell the user so once, and offer
  `report` after a failure: that report is how the adapter gets fixed.

## Unknown or unsupported devices: `probe`

Read-only inspection over open, documented protocols. Works only on devices from the inventory.

```
python scripts/rce.py probe <device> ports          # which well-known device ports are open
python scripts/rce.py probe <device> mdns           # TXT records it announced
python scripts/rce.py probe <device> upnp           # UPnP services, actions and their arguments
python scripts/rce.py probe <device> dial           # DIAL app launcher (TVs, streaming boxes)
python scripts/rce.py probe <device> http 80 /      # one GET, body truncated
python scripts/rce.py probe <device> upnp-call RenderingControl GetVolume InstanceID=0 Channel=Master
```

What you may conclude and do:

- A UPnP `MediaRenderer` (AVTransport, RenderingControl) can be driven by the `dlna` adapter:
  `do <device> status --adapter dlna`, `volume`, `play_url`.
- UPnP actions whose name starts with Get/List/Browse are read-only and run directly. Anything
  else (`SetVolume`, `Play`, `Reboot` ...) changes the device: show the user the exact call and
  rerun with `--yes` only after their yes.
- A DIAL launcher starts apps with an empty POST to `<application_url><AppName>`; say so, and use
  an adapter that implements it (`cast`, `vestel`) rather than hand-made requests where one fits.
- An HTTP page on port 80 usually is the device's own web UI: give the user the link.

Where probing ends:

- **HTTP 401 / 403** means the interface wants credentials. Stop. Name the official way
  (pairing, vendor app, a setting on the device). Never try passwords, default or otherwise.
- No port scans beyond `probe ports`, no fuzzing, no firmware or exploit talk. If the device
  offers nothing open, the honest answer is "this device cannot be controlled locally".
- Only the user's own network and devices from the inventory.

## Reporting, so the next person has it easier

```
python scripts/rce.py report <device> --note "what the user saw, in their words"
```

Writes an anonymised markdown file (addresses mapped to 192.0.2.x, MAC reduced to the vendor
prefix, names and serials removed, no credentials) under `~/.rce/reports/` and prints it. Show
the text to the user and tell them where the file is; whether to post it as an issue is their
decision. Offer it when a `mock` or `simulated` adapter failed at `protocol`, when a device was
misidentified, and when an unsupported device turned out to speak an open protocol.

## Adding support for a device

When probing shows a clean, documented protocol and the user wants it supported:
`python scripts/rce.py adapter scaffold <name> [--library pkg] [--port N] [--pairing] [--login]`
creates the adapter, its conformance case and a test skeleton, and prints the remaining wiring.
Then follow `adding-an-adapter.md`. This is development work on the skill: do it when the user
asks for it, not in the middle of "turn the TV on".
