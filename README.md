# Remote Control Everything

A [Claude Code](https://claude.com/claude-code) skill that scans your own network, works out what
every device is, controls the ones that can be controlled, and shows what the others send and
measure.

- [`rce/`](rce/) is the skill: start with [`rce/README.md`](rce/README.md). `/rce` runs a quick
  check of the network every time it is called.
- [`rce-full/`](rce-full/) is its companion command: `/rce-full` builds the exact picture of the
  network from the start.
- [`install.ps1`](install.ps1) / [`install.sh`](install.sh) link the skill into Claude Code.
- [`docs/field-test.md`](docs/field-test.md) is the checklist for trying it in another home.

```powershell
git clone https://github.com/EinSchnitzelchen/remote-control-everything "$env:USERPROFILE\remote-control-everything"
```

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\remote-control-everything\install.ps1"
```

Then, in Claude Code: `/rce`. The first call builds the exact picture of your network.
