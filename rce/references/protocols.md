# Device classes, protocols and what rce can do with them

Reference for Claude and contributors. One section per device class: how it is discovered, which
Python library the adapter wraps, what the one-time consent step looks like, what can be
controlled, how power-on behaves, and known risks. The library versions named are the ones the
adapters were written against (`scripts/requirements-*.txt` holds the ranges); "HA" = Home
Assistant's discovery tables, which `fingerprints/ha_*.json` mirror.

## Contents

- [Tiers](#tiers)
- [TVs and streaming boxes](#tvs-and-streaming-boxes): Android TV / Google TV, Google Cast, Samsung Tizen, LG webOS, Sony Bravia, Fire TV, Apple TV, Vestel (Telefunken, Toshiba ...)
- [Audio](#audio): Sonos, Denon / Marantz / HEOS, generic DLNA
- [Lights, plugs, relays](#lights-plugs-relays): Philips Hue, Shelly, Tasmota, ESPHome, TP-Link Kasa / Tapo, Sonoff / eWeLink
- [Robot vacuums](#robot-vacuums): Roborock, Xiaomi / Dreame (miIO), iRobot Roomba, Ecovacs
- [Computers and consoles](#computers-and-consoles): Windows PC, Linux / macOS host, PlayStation, Xbox
- [Network gear](#network-gear): FRITZ!Box, other routers
- [Cloud-controlled, by agreement](#cloud-controlled-by-agreement): Amazon Echo / Alexa
- [Detected but not controlled](#detected-but-not-controlled): phones, Tuya, Matter, HomeKit, Blink, Ring, printers, NAS
- [Discovery internals](#discovery-internals)

## Tiers

| Tier | Meaning | Classes |
|---|---|---|
| 1 | Local control, no account, pairing at most | Wake-on-LAN, Cast, Android TV remote, Samsung, LG, Vestel (Telefunken, Toshiba ...), Hue, Shelly, Tasmota, ESPHome, Sonos, Denon, DLNA, Roomba (fw 2.x), Windows/Linux hosts, FRITZ!Box |
| 2 | Local control after a one-time vendor login or console PIN | Apple TV, Fire TV (ADB), Sony Bravia (PSK), Kasa/Tapo, Roborock, Xiaomi miIO, Sonoff / eWeLink, PlayStation, Xbox |
| C | No local way in: control through the vendor's cloud, only after the user agreed at setup | Amazon Echo / Alexa |
| 3 | Detected and explained, no adapter | Tuya, Matter, HomeKit, Ecovacs, Blink, Ring, printers, NAS, phones |

"Login" in Tier 2 always means: the user fills in the login form on the device's page in the
phone remote, or runs `rce login <adapter>` in their own terminal; the
adapter fetches a local key or token, and only that key is stored. Passwords are not persisted.

**Local first, cloud by agreement.** rce prefers the local way wherever one exists. An adapter
that touches a vendor cloud declares it (`cloud` in the adapter class, shown by `rce cloud list`
and in `capabilities`), in one of three forms:

| use | what goes through the cloud | gate |
|---|---|---|
| `setup` | one download of keys at login (eWeLink) | the login, which the user performs themselves |
| `fallback` | commands, but only when the device does not answer locally (Roborock MQTT) | off until `rce cloud allow <adapter>` |
| `control` | every command (Alexa) | the adapter is refused entirely until `rce cloud allow <adapter>` |

Consent is recorded in `~/.rce/consent.json` after the user said yes to a plain description of
what happens (which company, official or not, what login). `rce cloud revoke <adapter>` takes it
back, `rce logout <adapter>` removes the stored sign-in.

## TVs and streaming boxes

### Android TV / Google TV (`androidtv_remote`) - Tier 1

- Devices: Chromecast with Google TV, Sony Bravia (2016+), Philips/TCL/Hisense Android TVs, NVIDIA Shield, MagentaTV ONE, many set-top boxes.
- Discovery: mDNS `_androidtvremote2._tcp.local.`; TCP 6466 (remote) and 6467 (pairing). Almost always also `_googlecast._tcp.local.`.
- Library: `androidtvremote2` 0.3.x (async, Remote protocol v2, no ADB).
- Pairing: `pair` starts a TLS session, the TV shows a 6-digit code, the user reads it, `pair --pin` finishes. A client certificate is stored in `~/.rce/certs/`. The session must stay open while the code is entered, which is why pairing runs in a background worker.
- Capabilities: power on/off/toggle, any key code (DPAD, HOME, BACK, MEDIA_*), volume, launch app by deep link or package, type text, current app, power state.
- Power-on: works when the TV is in network standby; otherwise `on` falls back to Wake-on-LAN. Some TVs need "Remote control over network" or "Network standby" enabled.
- Risk: low; library is maintained by the Home Assistant team.

### Google Cast (`cast`) - Tier 1

- Devices: Chromecast, Chromecast-built-in TVs and soundbars, Nest speakers/displays, Android TVs.
- Discovery: mDNS `_googlecast._tcp.local.` (TXT `id`, `md` model, `fn` name); TCP 8008/8009; `http://host:8008/ssdp/device-desc.xml` gives UDN, manufacturer, model.
- Library: `PyChromecast` 14.x (threaded; the adapter runs it in an executor).
- Pairing: none.
- Capabilities: status (app, volume, playback), play a media URL, YouTube video, launch Cast apps (Netflix, YouTube, Spotify, Prime, Disney+, Twitch, Plex ...), quit app, play/pause/stop/seek, volume, mute.
- Power-on: no power concept. Starting a cast wakes TVs via HDMI-CEC. Nest speakers are always on.
- Risk: low.

### Samsung Smart TV, Tizen 2016+ (`samsung_tizen`) - Tier 1

- Discovery: SSDP ST `urn:samsung.com:device:RemoteControlReceiver:1` or `urn:samsung.com:service:MainTVAgent2:1`; `http://host:8001/api/v2/` returns device JSON; mDNS `_airplay._tcp.local.` with TXT manufacturer `Samsung*` on newer sets.
- Library: `samsungtvws` 3.x (async WebSocket on 8002 with TLS; REST on 8001 for device info and `PowerState`).
- Pairing: first WebSocket connect shows an Allow/Deny popup on the TV; the returned token is stored in `devices.json`. Newer TVs ask every time until *Device Connection Manager > Access Notification* is set to "First Time Only". Same subnet required.
- Capabilities: send remote keys (KEY_VOLUP, KEY_HOME, KEY_POWER ...), list/launch apps (the WebSocket app list is not available on every model; friendly app ids come from community tables), source/input, channel, play/pause, device info.
- Power-on: KEY_POWER only turns off; on = Wake-on-LAN (model dependent, some 2015/2016 models ignore it).
- Risk: low-medium; community library, actively maintained.

### LG webOS (`lg_webos`) - Tier 1

- Discovery: SSDP ST `urn:lge-com:service:webos-second-screen:1` (TV must be on); WS 3000 / WSS 3001. SSDP does not carry the MAC; the scanner reads it from the ARP table.
- Library: `bscpylgtv` (async; runs on Python 3.11; also supports picture settings). `aiowebostv` is HA's choice but needs Python 3.12+.
- Pairing: first connect shows a prompt on the TV; accept it within 90 s; the `client_key` is stored in `devices.json` (not in the library's sqlite store). Only PROMPT pairing is used; the library's PIN mode needs a terminal.
- Capabilities: power off, volume/mute, inputs, launch/close apps, media keys, remote buttons via pointer socket, on-screen notifications.
- Power-on: only Wake-on-LAN, and only if "Mobile TV On" / "Turn on via Wi-Fi" (2025+: *Support > IP control settings > Wake on LAN*) is enabled. The network stack is off in standby otherwise.
- Risk: low-medium.

### Sony Bravia (`sony_bravia`, plus `androidtv_remote` and `cast`) - Tier 2

- Discovery: SSDP ST `urn:schemas-sony-com:service:ScalarWebAPI:1`, manufacturer `Sony*`; most models are Android/Google TV and also expose the remote and Cast services.
- Library: `pybravia` (async, Sony REST / IRCC).
- Login: a Pre-Shared Key set in the TV (*Network > Home Network > IP Control > Authentication = Normal and Pre-Shared Key*), entered via `rce login sony_bravia`; stored per TV in the keyring under `device:<id>:sony_bravia`. rce does not implement the PIN pairing; the Pre-Shared Key is the way.
- Capabilities: power, volume, inputs (HDMI 1-4), IRCC remote codes, app launch, system info, playing content.
- Power-on: REST power on works if "Remote start" is enabled; otherwise Wake-on-LAN.
- Risk: low. For most users the `androidtv_remote` adapter is enough and simpler.

### Amazon Fire TV (`androidtv_adb`) - Tier 2

- Discovery: ADB TCP 5555 once enabled; mDNS `_amzn-wplay._tcp.local.`; DIAL/SSDP present; hostnames `AFT*`.
- Library: `androidtv` 0.0.7x with `adb-shell` (pure Python ADB). Maintainer stepped back in 2024; community patches only.
- Pairing: user enables *Developer options > ADB debugging*; first connect shows "Allow USB debugging?" on the TV, tick *Always allow* (otherwise the prompt returns on every connect). ADB keys live in `~/.rce/certs/`.
- Capabilities: turn on/off, launch app by package (Fire OS package names mapped), key events, volume, media, installed/running apps, current app and state, `shell` (confirm-first).
- Power-on: Fire TV stays ADB-reachable in sleep; `on` sends a wake key event. No Wake-on-LAN.
- Risk: medium (library maintenance). Echo Show devices run Fire OS but do not expose ADB by default.

### Apple TV / HomePod (`apple_tv`) - Tier 2

- Discovery: mDNS `_mediaremotetv._tcp.local.`, `_companion-link._tcp.local.`, `_airplay._tcp.local.`, `_raop._tcp.local.`; HomePod also `_hap._tcp.local.`.
- Library: `pyatv` 0.18 (async). Needs pydantic 2; the archived `xbox-smartglass-core` pins pydantic 1, so both extras in one venv leave whichever lost the resolution degraded (rce prefers pydantic 2).
- Pairing: per protocol; a PIN appears on the Apple TV screen for Companion and then AirPlay (MRP is tunnelled over AirPlay on tvOS 15+); `pair` asks for each code in turn. HomePod: Companion cannot be paired; AirPlay/RAOP require "Allow AirPlay for: Anyone on same network".
- Capabilities: remote keys, now-playing metadata, app launch (Companion), audio streaming (RAOP), keyboard input, power on/off.
- Power-on: `turn_on` via MRP/Companion; deep-sleep wake uses Bonjour Sleep Proxy + Wake-on-LAN (experimental in pyatv). Any request wakes the device.
- Risk: low; well maintained.

### Vestel-based Smart TV (`vestel`, plus `dlna` and `wol`) - Tier 1

- Brands: Telefunken, Toshiba (EU), JVC, Hitachi, Finlux, Medion, Techwood, Polaroid, Bush, Digihome and other Vestel OEMs running the Linux "Smart TV" firmware with the SmartCenter companion app. Verified on a Telefunken (Vestel MB211, firmware 3.33).
- Discovery: SSDP MediaRenderer with manufacturer `ACCESS CO., LTD.` (NetFront DLNA stack) on port 2870 (`/dmr.xml`), TCP 56789/56790 open, MAC OUI Vestel Elektronik (70:54:B4 ...). No mDNS.
- Library: none; the adapter speaks the community-documented protocol over httpx and a tiny WebSocket reader.
  - Keys: `POST http://tv:56789/apps/SmartCenter` with `<?xml version='1.0' ?><remote><key code='NNNN'/></remote>` (fallbacks: unquoted code with `application/xml`, legacy path `/apps/vr/remote`). Codes: power 1012, mute 1013, vol 1016/1017, channel 1032/1033, digits 1000-1009, arrows 1019-1022, OK 1053, back 1010, exit 1037, menu 1048, home 1046, source 1056, play 1025, pause 1049, stop 1024, colours 1050-1055, Netflix 1064, YouTube 1062, Disney+ 1077 (app keys vary by firmware).
  - Apps: DIAL on the same port, `GET/POST /apps/Netflix|YouTube|AmazonInstantVideo`; YouTube may answer 403, then key 1062 is used.
  - Info: `GET http://tv:56790/dd.xml` (model, software version, MAC).
  - Events: `ws://tv:7681/` broadcasts `tv_status:0|1` and `<tv_state value='STANDBY'/>`; the adapter listens ~2.5 s to learn the power state.
  - Volume read/set and mute go through the DLNA RenderingControl (port 2870), the only reliable path.
- Pairing: none, but the TV setting "Virtual Remote" must be on.
- Power: `off` sends key 1012. Some firmwares keep Wi-Fi up in standby ("light standby"), then `on` sends 1012 again; the MB211 tested here drops off the network within seconds, and `on` falls back to Wake-on-LAN, which brought it back in about 16 s (verified; the TV's "Wake On" setting was enabled). Without that setting the TV cannot be woken over the network.
- Risk: low-medium; protocol is reverse-engineered but stable across many years of firmware. Sources: mutlutekir/ha-vestel-toshiba-tv, T3m3z/pyvesteltv, regepower/vestel-smartcenter, shkspr.mobi Toshiba telnet notes.

## Audio

### Sonos (`sonos`) - Tier 1

- Discovery: SSDP ST `urn:schemas-upnp-org:device:ZonePlayer:1`, mDNS `_sonos._tcp.local.`, HTTP 1400.
- Library: `soco` 0.32 (sync).
- Pairing: none.
- Capabilities: play/pause/next/previous, volume/mute, queue, grouping ("party mode"), favourites, alarms, EQ, sleep timer, play a URL.
- Power-on: always on.
- Risk: low.

### Denon / Marantz / HEOS (`denon`) - Tier 1

- Discovery: SSDP MediaRenderer/AiosDevice with manufacturer Denon/Marantz; HEOS mDNS `_heos-audio._tcp.local.`, telnet 1255.
- Library: `denonavr` 1.x (async). Its `netifaces` dependency has no Windows wheels, so `requirements-denon.txt` installs `netifaces2` (drop-in) with `--no-deps`.
- Pairing: none.
- Capabilities: power, volume (receiver works in dB -80..+18; `volume 0-100` maps linearly, `volume -35db` sets dB directly), mute, input, sound mode, play/pause/next/previous.
- Power-on: over HTTP only if *Network Control: Always On* (network standby); otherwise Wake-on-LAN.
- Risk: low.

### Generic DLNA / UPnP MediaRenderer (`dlna`) - Tier 1

- Discovery: SSDP ST `urn:schemas-upnp-org:device:MediaRenderer:1|2|3`.
- Library: `async_upnp_client` 0.49 (async; `DmrDevice` profile).
- Pairing: none. The adapter needs the device description URL: the scanner stores the SSDP `LOCATION` as `extra.ssdp_location`; otherwise a unicast M-SEARCH to the host is tried.
- Capabilities: set media URI and play, pause/stop/seek, volume/mute, next/previous, transport state.
- Power-on: none; depends on the device.
- Risk: low. Used as a fallback for TVs and speakers without a vendor adapter.

## Lights, plugs, relays

### Philips Hue bridge (`hue`) - Tier 1

- Discovery: mDNS `_hue._tcp.local.`; `GET http://bridge/api/config` returns `bridgeid`; `/clip/v2/resource` answering 401 or 403 marks a V2 bridge.
- Library: `aiohue` 4.x (async, CLIP v2; the adapter fetches full state instead of opening the event stream).
- Pairing: `pair` reports "press the round link button", then retries `create_app_key` every 2 s for up to 90 s (error "link button not pressed" until then). Key stored in `devices.json`. Targets for actions: a light name/id, a room/zone name, or `all`.
- Capabilities: lights (on/off, brightness, colour, colour temperature), rooms/zones, scenes, sensors.
- Power-on: bridge always on.
- Risk: low. Hue bulbs without a bridge (Bluetooth-only) are not reachable over LAN.

### Shelly Gen1 / Gen2+ (`shelly`) - Tier 1

- Discovery: mDNS `_shelly._tcp.local.` (Gen2+), `_http._tcp.local.` with name `shelly*` (Gen1 and Gen2).
- Library: none; the adapter speaks the documented HTTP API directly (Gen1 `/relay/0?turn=on`, `/status`; Gen2 JSON-RPC `/rpc/Switch.Set`, `/rpc/Shelly.GetStatus`). `aioshelly` needs Python 3.12+, so it is not used.
- Pairing: none; optional device password (Gen1 basic auth, Gen2 digest) via `rce login shelly` per device.
- Capabilities: relays on/off/toggle, dimmer brightness, covers open/close/stop, power and energy readings, inputs.
- Power-on: always on.
- Risk: low; stable public API.

### Tasmota (`tasmota`) - Tier 1

- Discovery: no mDNS in stock builds; HTTP probe `GET /cm?cmnd=Status%200` returns JSON with `Status.Module`. Vendor often Espressif.
- Library: none; HTTP `/cm?cmnd=<command>` (Power, Dimmer, Color, Status). MQTT is not used.
- Pairing: none; optional web password (`user=admin&password=...`) via `rce login tasmota`. Unauthorised requests come back as HTTP 200 with a `WARNING` JSON, which the adapter maps to a login hint.
- Capabilities: Power on/off/toggle per channel, dimmer, colour / colour temperature, status/energy, raw `command` and `restart` (confirm-first).
- Power-on: always on.
- Risk: low.

### ESPHome (`esphome`) - Tier 1

- Discovery: mDNS `_esphomelib._tcp.local.`; TCP 6053.
- Library: `aioesphomeapi` (async native API).
- Pairing: `noise_psk` encryption key from the device's YAML (API password was removed in ESPHome 2026.1); entered via `rce login esphome` per device.
- Capabilities: list entities; command switch, light, cover, fan, climate, button; read sensors.
- Power-on: always on.
- Risk: low.

### TP-Link Kasa / Tapo (`kasa`) - Tier 2

- Discovery: UDP broadcast to 9999 (legacy, XOR) and 20002 (KLAP/AES). No mDNS.
- Library: `python-kasa` 0.12 (async).
- Login: Tapo and newer Kasa firmware (KLAP/AES) require the TP-Link account e-mail and password to derive the local session key. `rce login kasa` stores the credentials in the OS keyring because the protocol needs them on every connect; legacy Kasa plugs work without.
- Capabilities: on/off, brightness, colour temperature, colour, effects, energy monitoring, child plugs, hubs with sensors.
- Power-on: always on.
- Risk: low; well maintained.

### Sonoff / eWeLink (`ewelink`) - Tier 2

- Discovery: mDNS `_ewelink._tcp.local.`; the TXT record carries the device id and its (encrypted) state. The HTTP port is announced there (8081 by default, 8080 on some models).
- Library: none; AES-128-CBC with `cryptography`, HTTP POST `/zeroconf/<command>`.
- Login: `rce login ewelink` (terminal or the phone form) downloads the device keys from the eWeLink account once; the password is not stored. DIY-mode devices need no login.
- Capabilities: on / off / toggle per channel, status, dimmer level where the device has one.
- Cloud use: `setup` only. After the key download everything is local.
- Risk: medium; the protocol is community-documented, and eWeLink can change its login.

## Robot vacuums

### Roborock (`roborock`) - Tier 2

- Discovery: local TCP 58867 (V1 protocol); device list and `local_key` come from the Roborock cloud; the UDP 58866 broadcast used by other projects is not confirmed in `python-roborock`.
- Library: `python-roborock` 7.x (async). Local control uses `LocalChannel` + the V1 RPC layer (`RoborockLocalClientV1` no longer exists); cloud fallback via `create_device_manager`. These are semi-internal classes and may move between releases.
- Login: `rce login roborock` once (e-mail code or password) fetches the home data; stored are the username, `user_data` tokens, each robot's `duid`, `local_key`, model and rooms. The password is not stored. `devices` / `select` bind a LAN IP to one robot of the account. Dyad/Zeo (A01/B01) are MQTT-only.
- Capabilities: start/stop/pause, return to dock, fan speed, room (segment) clean, status, consumables. Maps need the cloud.
- Power-on: always on.
- Cloud use: `fallback`. The login fetches the local key; commands go to the robot directly. The route through Roborock's MQTT servers is used only when the robot does not answer locally, and only after `rce cloud allow roborock`.
- Risk: medium; cloud login flows change.

### Xiaomi / Dreame / Yeelight, miIO (`miio`) - Tier 2

- Discovery: UDP 54321 handshake; mDNS `_miio._udp.local.` (Yeelight names `yeelink-*`).
- Library: `python-miio` 0.5.12 (stable release from 2022, 0.6 dev since 2024; sync).
- Login: a 32-hex device token, obtained through `miiocli cloud` (Xiaomi account) or app backup extraction; `rce login miio` guides that and stores the token per device.
- Capabilities: vacuum start/stop/pause/home/fan speed/zones; lights, purifiers, fans, plugs; MIoT via `MiotDevice`.
- Power-on: always on.
- Risk: **high** (unmaintained release); the adapter degrades to detection-only when the import fails.

### iRobot Roomba (`roomba`) - Tier 1 for fw 2.x

- Discovery: UDP 5678 broadcast `irobotmcs`; mDNS `_amzn-alexa._tcp.local.` with name `irobot-*`/`roomba-*`.
- Library: `roombapy` 2.x, the async rewrite: `RoombaClient(ip, blid, password)` with `connect`, `send_command`, `set_preference`, `.reported` (the old `Roomba`/`RoombaFactory` classes are gone).
- Pairing: `pair` tells the user to hold the Home button until the Wi-Fi LED blinks, then polls `RoombaPassword(ip).get_password()` every 3 s for up to 90 s; BLID from discovery or the `Roomba-<blid>` hostname. One local connection at a time.
- Capabilities: start/stop/pause, dock, fan/water settings, state, position.
- Power-on: always on.
- Risk: medium; Prime/V4 generation (e.g. Roomba 105) is cloud-only and not supported.

### Ecovacs Deebot - Tier 3

- Cloud-only MQTT API; `deebot-client` additionally does not run on Windows. Detected by vendor OUI and explained.

## Computers and consoles

### Windows PC (`windows_pc`) - Tier 1

- Discovery: open 3389 (RDP), 5985/5986 (WinRM), 445 (SMB); hostname `.local` answers on Windows 10+; MAC vendor hints (Intel, Realtek, Dell ...).
- Library: `pywinrm` for WinRM (NTLM or basic, 5985/5986); the system `ssh` CLI as an alternative mode when the target runs OpenSSH (keys only, no password stored); `wakeonlan`.
- Login: `rce login windows_pc` per host. It probes 5985/22; with WinRM it stores username, password, transport and port in the OS keyring under `device:<id>:windows` (the documented password exception: WinRM needs it per call); in SSH mode only user and port. WinRM must be enabled on the target by an administrator.
- Capabilities: `wake` (WoL), `status` (ping, ports, logged-in user, uptime), `shutdown`, `reboot`, `sleep` (hibernates when hibernation is enabled), `lock` (via WinRM this reaches session 0 only), `run <command>` (prefix `ps:` for PowerShell; returns stdout/stderr/exit code), `processes`, `uptime`. `shutdown`, `reboot` and `run` are confirm-first: Claude shows the exact command and waits for the user's yes.
- Power-on: WoL requires BIOS + NIC "Wake on Magic Packet" and Fast Startup off for S5.
- Risk: low; `run` is powerful by design, see SKILL.md rule 4.

### Linux / macOS host (`ssh_host`) - Tier 1

- Discovery: SSH 22, mDNS `_ssh._tcp.local.`, `_workstation._tcp.local.`, Raspberry Pi vendor.
- Library: system `ssh` (`BatchMode=yes`, `ConnectTimeout=5`, `StrictHostKeyChecking=accept-new`) with the user's existing keys/agent; no password handling. Optional `rce login ssh_host` stores user and port only.
- Capabilities: `status`, `run <command>` (confirm-first), `shutdown` / `reboot` (confirm-first, `sudo -n`; a NOPASSWD sudo rule is needed), `uptime`, `processes`, `wake`.
- Risk: low.

### PlayStation 4/5 (`playstation`) - Tier 2

- Discovery: UDP `SRCH` to 987 (PS4, protocol 00020020) / 9302 (PS5, 00030010); response 200 = on, 620 = rest mode. Implemented with plain sockets; the generation is remembered after the first answer.
- Library: `pyps4-2ndscreen` for PS4 standby and `link`. (`playdirector` depends on `netifaces`, which does not build on Windows, so it is not used.)
- Login: `rce login playstation` stores the 64-hex *Second Screen credential* per console, either pasted or captured by letting the PC pose as a PS4 for the PlayStation app (`Credentials("rce").listen()`). No PSN OAuth is needed for wake. PS4 `link <8-digit pin>` (from *Settings > Mobile App Connection Settings*) is a one-time step for `standby`.
- Capabilities: `status`, `wake`, `discover`; PS4 also `standby` and `link`. PS5 standby needs the Remote Play OAuth session and is not available. No controller input, no app launch.
- Risk: medium; Sony changes flows.

### Xbox (`xbox`) - Tier 2

- Discovery: SmartGlass discovery broadcast; console Live ID.
- Library: `xbox-smartglass-core` 1.3 (archived 2021). It installs on Python 3.11 only: a pinned dependency uses a module that Python 3.12 removed, and `rce setup xbox` says so there.
- Login: `rce login xbox` stores the console's Live ID (*Settings > System > Console info*). Power-off needs a connection, which most consoles only grant with an Xbox Live token; anonymous connection works only if the console allows it.
- Capabilities: `status`, `on` (power-on packet with the Live ID; console must be in Instant-on mode), `off` (anonymous connection only, otherwise a hint), `discover`. Media keys and title launch are not implemented.
- Risk: **high** (archived library, pins pydantic 1 while pyatv needs pydantic 2); degrades to detection-only when the import fails.

## Network gear

### AVM FRITZ!Box (`fritz`) - Tier 1

- Discovery: SSDP ST `urn:schemas-upnp-org:device:fritzbox:1`, `http://fritz.box:49000/tr64desc.xml`, mDNS `_fbox._tcp.local.`.
- Library: `fritzconnection` 1.15 (sync, TR-064).
- Login: `rce login fritz` stores the router address, user and password in the OS keyring under `fritz` (TR-064 needs them on each call); the scanner's FRITZ!Box source reads the same entry.
- Capabilities: `status` (model, uptime, WAN state, external IPs), `hosts` (names for every device the router has ever seen; also used by the scanner), `wol <mac|device>` (direct wake via `X_AVM-DE_WakeOnLANByMACAddress`, local magic packet as fallback), `guest_wifi on|off`, `wifi_status`, `calls`, `reconnect` and `reboot` (confirm-first).
- Risk: low.

### Other routers

Detected as `router` by default-gateway position and SSDP `InternetGatewayDevice`. Only Wake-on-LAN relay is offered; vendor APIs (UniFi, OpenWrt, Speedport) are out of scope for v1.

## Cloud-controlled, by agreement

### Amazon Echo / Alexa (`alexa`) - Tier C

- Why cloud: an Echo offers nothing to the local network. Its one open port (TCP 55443) requires a client certificate only Amazon's services hold; Echo Show models add Spotify Connect and a Netflix endpoint, neither of which controls the device. Amazon states that ADB is not available on Echo Show.
- Discovery: Amazon OUI, TCP 55443, hostnames `echo-*` / `amazon-*`. Blink and Ring devices share the OUI and are told apart by their TLS certificate.
- Library: `aioamazondevices` 18.x (Apache-2.0, the library behind Home Assistant's "Alexa Devices"). It needs Python 3.13+, so it is installed into its own environment (`scripts/.venv-alexa`) and driven through `rce/sidecars/alexa_helper.py`; see "Sidecar environments" in `adding-an-adapter.md`.
- Consent: `rce cloud allow alexa`, after the user heard what it means: commands travel PC -> Amazon -> Echo, it needs internet, and it is the Alexa app's interface, not a published API, so Amazon may change it, demand a new login, or object to its use.
- Login: the form on the Echo's page in the phone remote, or `rce login alexa` in the user's own terminal: e-mail, password, and the 6-digit code of an authenticator app. Amazon's two-step verification must use an app for this; SMS codes do not work. Stored in the OS credential store: the tokens, cookies and device key Amazon issues for this registration (split over several entries because of their size) and the account's device list. The password is used once and not kept. Amazon shows the registration in the account's device list, where the user can remove it. The login form is deliberately not offered on the phone remote: it is served over plain HTTP.
- Capabilities: speak, announce, `ask` (a request handled as if spoken, which reaches every device linked in the Alexa app), volume, play / pause / stop / next / previous, music by search phrase, routines, do-not-disturb, status (online, volume, what is playing).
- Linking: Amazon does not tell which account device has which MAC address, so a LAN device is tied to an account device by name: automatically with one Echo, otherwise `do <echo> devices` and `do <echo> link "<name>"`.
- Power-on: always on.
- Risk: high for an adapter. Unofficial interface; Amazon rate-limits and occasionally asks to approve a sign-in or to log in again. Maturity `mock` until confirmed with a real account; amazon.de is expected to work (the library follows the account's marketplace) but has not been confirmed here.

## Detected but not controlled

| Class | How we know | Why no control |
|---|---|---|
| Phones / tablets | iOS lockdown port 62078, randomized MACs, hostnames `android-*`, `iphone` | No LAN control API by design |
| Blink, Ring | OUI Amazon plus a TLS certificate naming Blink (immedia-semi) or Ring | Cloud-only cameras and doorbells; no adapter yet (they would fall under the cloud rule above) |
| Tuya / Smart Life | OUI Tuya | Needs the device `local_key` from the Tuya cloud; no adapter. `rce survey` reports the local port and device id |
| Matter devices | mDNS `_matter._tcp`, `_matterc._udp` | Need a Matter controller with commissioning (BLE); `matterjs-server` under Node is the route, out of scope for v1 |
| HomeKit accessories | mDNS `_hap._tcp` | HomeKit pairing requires a controller; many are also Matter or vendor-API devices |
| Printers | mDNS `_ipp`, `_printer`, `_pdl-datastream`; ports 631/9100 | Nothing worth controlling remotely |
| NAS | Synology/QNAP OUI, `_http` TXT `vendor=synology`, port 5000 | Only Wake-on-LAN offered |

## Phone remote and remote access

`rce serve` (scripts/rce/serve.py, UI in scripts/rce/web/remote.html) is a standard-library HTTP
server on port 8765 with a token in the URL. It calls the same `rce.api` layer as the CLI.
Autostart is user-level: a `.vbs` in the Windows Startup folder, a launchd agent on macOS, a
systemd user unit on Linux.

How it stays fast (scripts/rce/runtime.py, measured on the reference machine):

- Every device gets its own worker (thread + event loop) for as long as it is in use; calls for one
  device run in order, devices never wait for each other, idle workers close after 60 s.
- Adapter instances are reused with `persistent = True`. Adapters that are `session_bound`
  (Android TV remote: one TLS session) keep their connection between key presses.
- Status queries of all other adapters run on a second lane per device, so a slow status never
  sits in front of a key; results are cached for 2.5 s and dropped when an action runs. The page
  itself asks for status once, 1.5 s after the last key press.
- HTTP clients share their TLS context (scripts/rce/http.py): building one per request cost
  ~220 ms, the request itself ~5 ms. A key press through the server now takes about 10 ms.
- Sonoff/eWeLink state is read with a direct mDNS question to the device (40 ms) instead of a
  multicast lookup (1-2 s); the device answers about once per second, so one retry is built in.

Why the phone cannot talk to devices directly: a page served over HTTPS (any Claude artifact)
may not fetch `http://192.168.x.x` (mixed content), a browser cannot send Wake-on-LAN (UDP), and
SOAP/TR-064 calls need headers that trigger CORS preflights the devices do not answer. Something
on the LAN has to be awake and run the adapters; today that is the PC.

Reaching the remote from outside the home network, and waking a sleeping PC for it, is not part
of rce. What it would take on a FRITZ!Box: a TR-064 port share for 8765 with AVM's "start this
computer automatically when accessed from the internet" flag
(`X_AVM-DE_SetAutoWakeOnLANByMACAddress`), the MyFRITZ! hostname, and a certificate for it so the
page is served over HTTPS. Do not improvise this; tell the user it is not offered.

## Discovery internals

- **ARP table** (`arp -a` / `ip neigh`) - instant, gives MACs for everything the OS talked to.
- **Ping sweep** - parallel system `ping` across the interface's subnet; fills the ARP table and marks hosts alive. No raw sockets, no admin rights, no Npcap. In a subnet larger than /22 only the /24 of this computer and the /24 of the router are swept.
- **Quiet hosts** - a host that did not answer the ping but has a freshly confirmed neighbour entry, or accepts or refuses a TCP connect, is alive too (phones, doorbells, firewalled PCs).
- **Names** - a PTR question per host to the router's DNS and a NetBIOS node status question to each host; works on any router.
- **mDNS** (`zeroconf`) - enumerates `_services._dns-sd._udp` plus a known list of ~40 types, then resolves each instance (addresses, port, TXT). Richest source.
- **SSDP** - two `M-SEARCH ssdp:all`, then fetch each `LOCATION` XML for `friendlyName`, `manufacturer`, `modelName`, `deviceType`, services.
- **FRITZ!Box TR-064** (optional) - `FritzHosts.get_hosts_info()` for names of all known hosts; needs `rce login fritz`.
- **Port probes** - TCP connect on ~30 signature ports for alive hosts (8001 Samsung, 8009 Cast, 3000 LG, 6466 Android TV remote, 1400 Sonos, 5555 ADB, 3389 RDP, 55443 Echo ...).
- **Vendor** - `netaddr`'s bundled IEEE OUI registry (offline). Randomized MACs (second hex digit 2/6/A/E) are flagged and skipped.
- **Identification** - see `fingerprints.md`.

Sources: PyPI pages of each library; HA `homeassistant/generated/zeroconf.py` and `ssdp.py`; vendor docs (Shelly API, Tasmota commands, ESPHome API, Sony Bravia REST, Amazon Fire TV ADB); pyatv docs; openHAB LG webOS binding notes; psdevwiki (PlayStation discovery); OpenXbox SmartGlass docs; fritzconnection docs.
