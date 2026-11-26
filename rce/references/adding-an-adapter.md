# Adding an adapter

An adapter is one Python module in `scripts/rce/adapters/` that drives one protocol. Read
`scripts/rce/adapters/base.py` first; `wol.py` (minimal), `cast.py` (sync library in executor)
and `androidtv_remote.py` (pairing with PIN) are the reference implementations.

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
- **Login** (accounts, device passwords): implement `@classmethod login(cls) -> bool` using
  `cls.prompt_credentials([...])`; verify against the device/cloud; then `cls.store_login({...})`
  (OS keyring via `keyring`). Prefer storing a derived token or local key over the password; store
  the password only when the protocol needs it on every connection (Kasa/Tapo, WinRM, TR-064).
  `rce login` refuses to run without a TTY, so this code never runs from Claude.
- **Dangerous actions** (`shutdown`, `reboot`, `run`, factory reset ...) get `confirm=True`.
  The CLI refuses them without `--yes`; SKILL.md tells Claude to ask the user first.
- **Timeouts everywhere**: wrap network calls in `asyncio.wait_for(..., 10)`; a scan or action
  must never hang the CLI.
- **Sync libraries** run in `loop.run_in_executor(None, fn)`; see `cast.py`.
- **Degrade gracefully**: if the library import fails even though the package is installed
  (old, unmaintained libraries), `dependency_missing()` reports it and the adapter is listed as
  unavailable; do not crash the registry.

## Wiring

1. `scripts/rce/adapters/__init__.py`: add `"<name>": "rce.adapters.<module>"` to `REGISTRY`.
2. `scripts/rce/identify.py`: make sure a `ClassInfo` lists the adapter in `adapters=(...)`, with
   `needs_pairing` / `needs_login` matching the adapter. Add discovery rules there if HA's
   tables do not cover the device (see `fingerprints.md`).
3. `scripts/requirements-<extra>.txt` when a package is needed.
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
