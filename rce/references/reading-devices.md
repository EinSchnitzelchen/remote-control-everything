# Reading devices: ways in, traffic, panels

Three tools for the devices the adapter table does not settle: `survey` finds the ways to talk
to a device, `listen` / `capture` show what it sends on its own, and a *panel* turns readable
values into a view of its own in the phone remote. Read this before building a panel or before
telling a user that a device cannot be reached.

## Contents

- [Survey: the ways in](#survey-the-ways-in)
- [Traffic: what a device sends](#traffic-what-a-device-sends)
- [Panels: a device's readings](#panels-a-devices-readings)
- [Building a panel for a device](#building-a-panel-for-a-device)
- [Limits](#limits)

## Survey: the ways in

```
python scripts/rce.py survey                 # every device that is on
python scripts/rce.py survey <device>        # one device, with all details
python scripts/rce.py survey <device> --all-ports    # every TCP port, about a minute
```

Per device the result has `ways` (best first), a one-sentence `verdict`, the `next` step, the
`open_ports` with what the service said when connected to, and `notes` from what was heard or
captured. Each way has a `state`:

| state | meaning | what to do |
|---|---|---|
| `ready` | an adapter works now | use it |
| `readable` | values come without a login (status page, Modbus, UPnP) | show them: `rce panel` |
| `needs_pairing` | the device's own one-time pairing | `rce pair` |
| `needs_login` | the device or its vendor wants a login the user has | the form in the phone remote |
| `needs_setup` | packages are missing | `rce setup` |
| `needs_agreement` | only through the vendor's cloud | the user decides (ground rule 3) |
| `needs_key` | a local protocol exists, but only with a key the vendor account hands out (Tuya) | say so; a cloud-assisted adapter would need the user's agreement |
| `open` | a port answers, nothing in rce speaks it yet | `rce probe`, then a panel or an adapter |

The survey connects and sends GET requests, nothing else. It looks at a fixed list of status
pages that well-known devices answer without a login (Shelly, Tasmota, WLED, HomeWizard,
Fronius, go-eCharger, myStrom). A server that answers 401/403 is recorded as `needs_login` and
gets no further request.

The result is stored on the device (`extra.survey`) and shown in the phone remote under
"Connection & traffic", where the user can run it again.

## Traffic: what a device sends

```
python scripts/rce.py listen [--seconds 20]             # announcements, passive, no rights needed
python scripts/rce.py capture [<device> ...] [--seconds 30]    # everything, recorded by the FRITZ!Box
python scripts/rce.py traffic <device>                  # what is stored for one device
```

**`listen`** opens the UDP ports devices broadcast or multicast on (mDNS, SSDP, DHCP requests,
NetBIOS, LLMNR, WS-Discovery, Tuya beacons, Shelly CoIoT, SMA Speedwire, KNX, Yeelight, WiZ,
LIFX, Kasa, miIO) and writes down who said what. Nothing is sent. It decodes what is public:
a Tuya beacon gives the device id and protocol version, a DHCP request the name and vendor
class a device introduces itself with, an SMA meter its power readings. `silent` in the result
lists the devices that said nothing: they talk only to their vendor, or only when used.

**`capture`** is for those. A computer on a switch or Wi-Fi never sees another device's
connections, and rce does not redirect traffic to itself. The router carries everything
anyway, and a FRITZ!Box can record it for its owner: `capture` logs in to the box with the
login from `rce login fritz`, reads the packet stream for the given seconds and keeps a summary
per device:

- `lookups`: the host names the device asked for (its vendor's servers)
- `remote` / `local`: who it talked to, on which port, encrypted or not
- `plain`: readable requests (HTTP method and path without the query string, MQTT client id)
- `listening`: ports other hosts opened connections to: ways in the survey may not know yet
- `reading`: the same in sentences

Payloads are not stored and nothing is decrypted. If the user has not logged in to the
FRITZ!Box, `capture` says so; the login form is on the FRITZ!Box page of the phone remote.
Other routers: there is no capture adapter yet; say that only announcements can be read.

Reading the result: only encrypted connections to the vendor and no open port means cloud-only,
and that is the honest answer. A `plain` HTTP request to a local address, or a port in
`listening`, is a lead: look at it with `rce probe <device> http <port> <path>`.

`capture` was written from AVM's documentation of the login and of the capture page and is
tested against a stand-in; treat its first run on a real box as a test and report what it says.

## Panels: a device's readings

A panel is the view a device with measurements gets in the phone remote: a heat pump shows
outside, flow, return and hot-water temperatures and whether the compressor runs; a meter shows
power; a printer its ink; a router its throughput. The page refreshes it every 5 seconds and
draws the course of the last minutes.

```
python scripts/rce.py panel <device>                  # read the values now
python scripts/rce.py panel <device> spec             # the spec in use and where it comes from
python scripts/rce.py panel <device> set <file.json>  # install a spec for this device
python scripts/rce.py panel <device> remove
```

Specs come from profiles shipped in `scripts/rce/panel_profiles/` (matched by class, vendor,
model, adapter or an open port) or from `~/.rce/panels/<device-id>.json`, installed with `set`.
The installed one wins. Shipped today: Epson printers (ink, status), FRITZ!Box (throughput,
line, connection) and Shellys that measure power.

### Spec

```json
{
  "title": "Heat pump",
  "layout": "heat_pump",
  "readings": [
    {"key": "outside", "label": "Outside", "kind": "temperature", "unit": "°C", "role": "outside",
     "scale": 0.1,
     "source": {"type": "modbus", "table": "input", "address": 506, "dtype": "int16"}},
    {"key": "power", "label": "Power", "kind": "power", "unit": "W", "role": "power",
     "source": {"type": "http_json", "path": "/api/status", "pointer": "/meters/0/power"}}
  ]
}
```

Reading fields: `key` (unique), `label`, `kind`, `unit`, `role`, `source`, and optionally
`scale`, `offset`, `round`, `map` (value to text, e.g. `{"0": "off", "1": "on"}`), `min`,
`max`, `color`, `optional` (leave the reading out when the device does not have it).

| source `type` | fields | reads |
|---|---|---|
| `http_json` | `path`, `pointer`, `port` (80), `tls` | GET, then a JSON pointer such as `/meters/0/power` |
| `http_text` | `path`, `regex` (group 1), `port`, `tls` | GET, then a regular expression on the page |
| `modbus` | `address`, `table` (`holding`/`input`), `dtype` (`int16` `uint16` `int32` `uint32` `float32`), `unit` (1), `port` (502), `word_order` | Modbus TCP function 3 or 4 |
| `upnp` | `service`, `action` (Get...), `out`, `description`, `port` | one reading UPnP action |
| `status` | `field` (dotted, e.g. `meters.0.power_w`) | the adapter's own `status` |

A reading with `"each"` instead of `"source"` (an `http_text` source) plus
`"fields": {"value": 1, "label": 2, "color": 3}` yields one reading per match: the ink tanks of
a printer.

`kind`: `temperature` `power` `energy` `percent` `level` `rate` `state` `number` `duration`
`pressure` `flow` `voltage` `current`. `layout`: `heat_pump`, `energy`, `printer`, `network`,
`tiles`; left out, it follows from the roles and kinds. Roles the layouts place:

- `heat_pump`: `outside`, `flow`, `return`, `compressor` (on/off or a number above 0), `power`,
  `hot_water`, `buffer`, `room`; everything else becomes a tile
- `energy`: `power` (the gauge)
- `network`: `down`, `up`, `max_down`, `max_up`
- `printer`: every reading of kind `level` is a tank, drawn in its `color`

Labels are English in the spec. The page translates the labels it knows (Outside, Flow, Return,
Hot water, Power ...); when a new profile ships, add its labels to `I18N.de.fields` in
`scripts/rce/web/remote.html` (a test checks this). In a spec written for one user's device,
write the labels in the user's language.

## Building a panel for a device

Do this when a device has values worth seeing and no panel yet: the survey says `readable` or
`open`, or the user asks to see what their heat pump, inverter, wallbox, meter or sensor does.

1. **Find where the values are.** `rce survey <device>` names the way: a status page
   (`rce probe <device> http <port> <path>` shows the body), Modbus on 502, a UPnP service
   (`rce probe <device> upnp`).
2. **Find what they mean, with the user.** For a status page the JSON keys usually say it.
   Modbus registers carry no names: read a range, show the user the values and let them compare
   with the device's own display (outside temperature, flow, hot water). A value counts as
   named only when the user confirmed it; never present a guess as a fact, and do not take the
   meaning from the maker's documentation instead of the device. Both tables are worth a look
   (input = function 4, holding = function 3), and temperatures are usually tenths of a degree.
3. **Write the spec** to a file, with roles so the layout fits, and install it:
   `rce panel <device> set <file.json>`. The command validates it, installs it and reads once;
   check that the values are plausible, and tell the user which ones you could confirm.
4. **Show it.** The device now has its panel in the phone remote; give the user the device's
   name there.

A panel reads. Switching the device (a heat pump's mode, a wallbox's current) is an adapter's
job with confirm-first actions (`references/adding-an-adapter.md`), not a panel's.

## Limits

- Own network, devices from the inventory only. A spec cannot name a host: every source reads
  from the device the panel belongs to.
- Reading only: GET, Modbus function 3 and 4, UPnP actions named Get/List/... Validation refuses
  everything else.
- No password is tried anywhere, and a login wall ends the look at that server.
- No redirecting of other devices' traffic (ARP spoofing) and no decrypting. What cannot be
  seen by listening or by the router's own capture stays unseen.
- A capture shows which servers the people in the home reach through that device. It stays on
  the user's computer as a summary; do not paste it anywhere without asking.
