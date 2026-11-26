# How rce decides what a device is

`scripts/rce/identify.py` turns the evidence a scan collected about one host into a device class,
a label, a confidence and the list of adapters that can drive it. Read this when a device is
misidentified or a new class should be recognised.

## Evidence

Every discovery source adds `Evidence(source, kind, value, detail)` to the `Host`:

| source | kind | example value | detail |
|---|---|---|---|
| arp | mac | `a8:71:16:98:fd:8a` | |
| ping | alive | `true` | |
| mdns | service_type | `_googlecast._tcp.local.` | `instance`, `port`, `props` (TXT) |
| mdns | instance | `MagentaTV-ONE-8a99...` | `service_type` |
| ssdp | st / service | `urn:samsung.com:device:RemoteControlReceiver:1` | `usn`, `server` |
| ssdp | manufacturer / modelName / friendlyName / deviceType | `SkyworthDigital` | `location` |
| port | open_port | `8009` | `label` (`cast`) |
| fritz | host | `tv` | `interface`, `active` |
| local | self | `true` | the scanning machine |

Hostnames (mDNS server names, SSDP friendly names, FRITZ!Box names) and the MAC vendor
(`netaddr` OUI registry) are stored on the host directly.

## Rules, strongest first

1. **SSDP** - `fingerprints/ha_ssdp.json` (Home Assistant's table, Apache-2.0): each
   integration lists dicts whose keys (`st`, `manufacturer`, `deviceType`, `modelName`,
   `modelDescription`) must all glob-match. Confidence 0.95. Extra manufacturer hints for
   Sony, Samsung, LG, Denon, Sonos live in `_ssdp_candidates`.
2. **mDNS** - `fingerprints/ha_zeroconf.json` plus our own `fingerprints/rce_zeroconf.json`
   (service types HA does not need: `_ewelink`, `_occam`, `_shelly`, `_ssh` ...). Rules can
   constrain the instance `name` and TXT `properties` with globs. Confidence 0.9.
3. **Open ports** - `PORT_RULES`, confidence 0.6-0.8. Port-only evidence can pick the class but
   never adds a *secondary* adapter (an open 8009 on an Echo Show does not make it castable).
4. **Hostname patterns** - `HOSTNAME_RULES` (regex on the short hostname), 0.4-0.7.
5. **MAC vendor** - `VENDOR_RULES` (substring on the OUI organisation), 0.2-0.6. Randomized
   MACs (locally administered bit) skip this step.
6. **Default gateway** - `router`, 0.7.

Candidates are aggregated per class key: the best confidence wins, each additional distinct
reason adds 0.05 (capped at 1.0). `GENERIC_DOMAIN_CONFIDENCE` lowers protocol-level matches
(`dlna_dmr`, `matter`, `homekit_controller`, `cast`, `ssh_host` ...) so a vendor match wins
over "it speaks DLNA". `BRAND_OVERRIDES` then lets a brand (Sony Bravia) replace the platform
it runs on (Android TV) while keeping the platform's adapters.

The winner's `ClassInfo` provides class, label, adapters, `needs_pairing` / `needs_login` and a
`note` for classes we only detect. Adapters of other candidates with score >= 0.8 are appended
(so an Android TV gets `androidtv_remote` + `cast`). `wol` is appended whenever a MAC is known
and the class is something that sleeps (TVs, PCs, NAS, receivers, consoles).

Keys starting with `@` refer to `GENERIC` classes (`@windows_pc`, `@printer`, `@amazon_echo`);
other keys are Home Assistant integration domains mapped in `CLASSES`. An HA domain without a
mapping still yields a sensible label ("xyz (known to Home Assistant)") so nothing is hidden.

## Adding or fixing a rule

- Device announces an mDNS type nobody maps: add it to `fingerprints/rce_zeroconf.json`
  (`{"_foo._tcp.local.": [{"domain": "foo"}]}`) and a `ClassInfo` for `foo` in `CLASSES`.
- Device is only recognisable by vendor + port: add a `PORT_RULES` or `VENDOR_RULES` entry.
- Device is misidentified: run `python scripts/rce.py show <id>` to see `reasons`, `services`,
  `open_ports`, then adjust confidences or add a `BRAND_OVERRIDES` entry. Add a regression test
  in `tests/test_identify.py` built from the real evidence (see the existing tests, which come
  from a real home network).
- Refresh the HA tables: `python -I scripts/tools_convert_ha_fingerprints.py zeroconf.py ssdp.py scripts/rce/fingerprints`
  after downloading `homeassistant/generated/{zeroconf,ssdp}.py` from the Home Assistant repo.

## Device naming and ids

`scan._display_name` prefers: FRITZ!Box name > router model (for the gateway) > shortest
sensible SSDP friendlyName > mDNS instance that looks like a name > short hostname > "<vendor>
<label> <last IP octet>". Hex/UUID-looking strings are skipped. The `id` is a slug of that name,
kept stable across scans by MAC (`Inventory.merge`); `rce rename` sets a user name that wins
from then on.
