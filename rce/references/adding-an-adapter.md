# Adding an adapter

An adapter is one Python module in `scripts/rce/adapters/` that drives one protocol. Read
`scripts/rce/adapters/base.py` first; `wol.py` (minimal), `cast.py` (sync library in executor)
and `androidtv_remote.py` (pairing with PIN) are the reference implementations.

## Contents

- [Contract](#contract): the class attributes and the four methods every adapter has; login as a form
- [The two safety nets every adapter needs](#the-two-safety-nets-every-adapter-needs): API contract and conformance case
- [Wiring](#wiring): registry, fingerprints, requirements file, documentation
- [Action naming](#action-naming): the shared vocabulary the phone remote relies on

## Contract

```python
from .base import Action, Arg, BaseAdapter, PairContext, Result

class Adapter(BaseAdapter):
    name = "shelly"              # key used in identify.py CLASSES and adapters/__init__.py REGISTRY
    label = "Shelly relay"
    extra = "shelly"             # requirements-<extra>.txt in scripts/, or None when stdlib/httpx suffice
    import_check = "aioshelly"   # module whose import proves the extra is installed, or None
    needs_pairing = False        # True -> pair() must be implemented, is_paired() consulted
    needs_login = False          # True -> classmethod login() + login_key (OS keyring entry)
    login_key = None             # e.g. "kasa" (account-wide) or f"device:{device.id}" (per device)

    def capabilities(self) -> list[Action]: ...
    async def status(self) -> Result: ...
    async def pair(self, ctx: PairContext) -> Result: ...     # only if needs_pairing
    async def do(self, action: str, args: list[str]) -> Result: ...
```

Rules that keep the CLI and SKILL.md honest:

- **Return `Result`, never raise for expected failures** (device off, wrong PIN, not paired).
  Put the recovery step in `hint` ("rce pair tv", "enable Network Standby on the TV").
  Unexpected exceptions are fine; the CLI reports them with the type name.
- **`do()` must end with fresh state when cheap**: return `data=self._state(...)` so Claude can
  confirm the effect ("volume is now 25").
- **Dependencies are lazy.** Import the library inside methods after `self.require()`, never at
  module top level, so `capabilities` works without the package and the CLI can say
  `rce setup <extra>`. Add `requirements-<extra>.txt`; if a dependency has no Windows wheel,
  start the file with `# no-deps` and list the dependencies by hand (see `requirements-denon.txt`).
- **Pairing**: call `await ctx.get_pin(prompt)` for codes the device shows; it returns `None` on
  timeout. For "press the button / accept the popup" flows, call `ctx.report("waiting_confirm",
  "Press Allow on the TV")` and poll the library until it succeeds or ~90 s pass. Store what the
  next connection needs with `self.save_creds(...)` (goes to `~/.rce/devices.json`, user-only
  permissions) or in `self.cert_paths()` for certificates. **Never store account passwords there.**
- **Login** (accounts, device passwords): declare `login_fields` and implement
  `@classmethod login_with(cls, values) -> (ok, message)`: verify against the device/cloud, then
  `cls.store_login({...})` (OS keyring via `keyring`). This is the only login an adapter needs:
  the phone remote renders the fields as a form (the user may only have their phone at hand) and
  `rce login` asks for the same fields on a terminal. `rce login` refuses to run without a TTY and
  the form is filled in by the user, so this code never gets a password from Claude.
  - `login_intro`: where the user finds what is asked for, and whether a password is kept.
  - `login_per_device = True` when the login belongs to one device (a TV's key, a PC's account):
    `cls.login_device(values)` returns `(inventory, device)`; the phone sends the page it is on,
    the terminal asks which device.
  - Return `(None, message)` when one more step is needed (a code was e-mailed): the form stays
    open and is sent again. Field keys: `secret`, `default`, `numeric`, `optional`.
  - Add the German text of every label and intro to `fields` in `web/remote.html`
    (`tests/test_phone_login.py` checks it).
  - Override `login()` only to offer more on a terminal (capture mode, a choice of routes); it
    must still end in `login_with()`.
  - Prefer storing a derived token or local key over the password; store the password only when
    the protocol needs it on every connection (Kasa/Tapo, WinRM, TR-064), and say so in the intro.
  - A password that is optional on the device (Shelly, Tasmota): keep `needs_login = False`; the
    phone remote then offers the form folded away.
- **Cloud use**: local first. If any part of the adapter talks to a vendor's servers, declare it
  in a class attribute, because the user decides about it (SKILL.md rule 3, `rce/cloud.py`):
  ```python
  cloud = {"use": "control",            # or "fallback" (local first) or "setup" (one-time key download)
           "provider": "Amazon (Alexa)", "official": False,
           "why": "one sentence: why there is no local way",
           "summary": "plain language for the user: what travels where, what login, what can break"}
  ```
  `control` adapters are refused by `rce.api` until `rce cloud allow <adapter>`; also check
  `cloud.blocked(type(self))` in your own request path. `fallback` adapters must test
  `cloud.is_allowed(self.name)` before leaving the local route. Do not build a cloud adapter for a
  device that has a usable local API. `login_on_phone = False` takes a login off the phone
  remote; it is an escape hatch for a flow that cannot be a form, not a default for cloud logins.
- **Sidecar environments**: when the library needs a newer Python than rce's minimum, start
  `requirements-<extra>.txt` with `# python>=3.13`. `bootstrap.py` then installs it into
  `scripts/.venv-<extra>` (an installed interpreter if one is new enough, otherwise one fetched by
  uv). Put the library calls into `scripts/rce/sidecars/<extra>_helper.py`, a stand-alone script
  speaking JSON lines (`rce/sidecar.py`), set `sidecar = "<extra>"` on the adapter and override
  `dependency_missing()` with `sidecar.ready(...)`. The API contract is then checked inside that
  environment. Tests never start a real helper: add a stand-in under `tests/fakes/` and register
  it in the `fake_sidecars` fixture. `alexa.py` is the example.
- **Dangerous actions** (`shutdown`, `reboot`, `run`, factory reset ...) get `confirm=True`.
  The CLI refuses them without `--yes`; SKILL.md tells Claude to ask the user first.
- **Timeouts everywhere**: wrap network calls in `asyncio.wait_for(..., 10)`; a scan or action
  must never hang the CLI.
- **Sync libraries** run in `loop.run_in_executor(None, fn)`; see `cast.py`.
- **Degrade gracefully**: if the library import fails even though the package is installed
  (old, unmaintained libraries), `dependency_missing()` reports it and the adapter is listed as
  unavailable; do not crash the registry.

## The two safety nets every adapter needs

Mock tests show the adapter agrees with itself. Two further layers check it against reality
without a device; both are mandatory.

**API contract** (`api_contract` on the class, syntax in `scripts/rce/contract.py`). List every
symbol of the device library the adapter touches, written as it is called:

```python
api_contract = [
    "androidtvremote2:AndroidTVRemote(_, _, _, _)",                        # constructor, 4 positional args
    "await androidtvremote2:AndroidTVRemote.async_connect()",               # must be a coroutine
    "androidtvremote2:AndroidTVRemote.send_key_command(_)",                 # must NOT be a coroutine
    "pychromecast:get_chromecast_from_host(_, tries, timeout)",             # keyword names are checked
    "pychromecast.controllers.media:MediaStatus.player_state  #instance",   # set in __init__
]
```

`tests/test_contracts.py` verifies it by introspection against the installed library, and
`rce doctor --deep` does the same on a user's machine. When a check fails, find out who is
wrong by reading the library; never loosen an entry to make it pass.

**Conformance case** (`tests/conformance/<name>.py`). Declares the ports the adapter talks to,
read-only `SAFE_ACTIONS`, and a `prepare()` that fakes pairing/login so the connection code
really runs. `tests/test_conformance.py` then drives the adapter with the real library against
a target that refuses, one that answers nonsense, and (`pytest -m slow`) one that never answers.
The rules: return a `Result`, never raise, stay inside the time budget, and on failure give a
`hint` that tells the user what to do. `SAFE_ACTIONS` must be strictly read-only: the tests run
against 127.0.0.1, which is the developer's own machine.

**Simulator** (`tests/sims/<name>.py` + `tests/test_sim_<name>.py`), the step from `mock` to
something a user can rely on. A small stdlib server that speaks the device's protocol on
127.0.0.1 and keeps state; the tests drive the real adapter against it and assert on both the
`Result` and the simulator's state. The rule that makes it worth anything: **write the simulator
from the vendor's documentation or from recorded traffic, never from the adapter's code.** A
simulator that mirrors the adapter only confirms the adapter's assumptions. When simulator and
adapter disagree, the documentation decides, and the adapter gets fixed.

`maturity` states how far the evidence goes; raise it only with the evidence in hand:

| value | means | set it when |
|---|---|---|
| `mock` | unit tests with a mocked library | default |
| `simulated` | end to end against a simulator written from vendor documentation | the simulator tests pass |
| `replay` | end to end against a simulator fed with traffic recorded from a real device | recordings exist in the simulator, cited in its docstring |
| `verified` | worked on a real device | you or a user ran it; name the device in a comment |

`ports`, `udp_ports` and `setup_hint` on the class feed `rce diagnose`: the ports it checks, and
the sentence it shows when they are closed ("enable ADB debugging under Developer options").

Start from `python scripts/rce.py adapter scaffold <name> [--library pkg] [--port N] [--pairing]
[--login]`: it writes an adapter, conformance case and test skeleton that already pass the
conformance rules, and prints the remaining wiring.

## Wiring

1. `scripts/rce/adapters/__init__.py`: add `"<name>": "rce.adapters.<module>"` to `REGISTRY`.
2. `scripts/rce/identify.py`: make sure a `ClassInfo` lists the adapter in `adapters=(...)`, with
   `needs_pairing` / `needs_login` matching the adapter. Add discovery rules there if HA's
   tables do not cover the device (see `fingerprints.md`).
3. `scripts/requirements-<extra>.txt` when a package is needed. Give every library an upper
   bound at the version you tested (`foo>=1.3,<2`, for 0.x libraries the next minor); unmaintained
   libraries get an exact pin. The weekly CI job installs without bounds and tells you when a new
   release still satisfies the contract and the bound can move.
4. `tests/test_<name>.py`: unit tests with the library mocked (`monkeypatch`, fake classes).
   Cover `capabilities()`, at least one `do()` path, the not-paired / not-installed paths and
   the `confirm` flag for dangerous actions. Run `scripts/.venv/Scripts/python.exe -m pytest tests`.
5. `references/protocols.md`: update the class section (discovery, pairing, capabilities,
   power-on, risk).

## Action naming

Use the shared vocabulary so Claude can map user intent across device types:
`status`, `on`, `off`, `power` (toggle), `volume <0-100>`, `volume_up`, `volume_down`, `mute`,
`unmute`, `play`, `pause`, `stop`, `next`, `previous`, `launch <app>`, `input <name>`,
`key <code>`, `brightness <0-100>`, `color <name|hex>`, `start`, `dock`, `wake`, `shutdown`,
`reboot`, `sleep`, `lock`, `run <command>`. Add device-specific extras after these.
