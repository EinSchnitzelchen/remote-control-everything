"""Convert Home Assistant's generated discovery tables to JSON data files.

Usage: python -I tools_convert_ha_fingerprints.py <zeroconf.py> <ssdp.py> <out_dir>

The HA files are plain Python modules holding dict literals. We never import
or exec them; we parse them with `ast` and evaluate only literal nodes.
Source: https://github.com/home-assistant/core (Apache-2.0) - see NOTICE.
"""
import ast
import json
import sys
from pathlib import Path


def literal_assignments(path: Path) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
            if name:
                out[name] = ast.literal_eval(node.value)
    return out


def main() -> None:
    zc_path, ssdp_path, out_dir = map(Path, sys.argv[1:4])
    out_dir.mkdir(parents=True, exist_ok=True)
    zc = literal_assignments(zc_path)
    ssdp = literal_assignments(ssdp_path)
    (out_dir / "ha_zeroconf.json").write_text(
        json.dumps(zc.get("ZEROCONF", {}), indent=1, sort_keys=True), encoding="utf-8")
    (out_dir / "ha_homekit.json").write_text(
        json.dumps(zc.get("HOMEKIT", {}), indent=1, sort_keys=True), encoding="utf-8")
    (out_dir / "ha_ssdp.json").write_text(
        json.dumps(ssdp.get("SSDP", {}), indent=1, sort_keys=True), encoding="utf-8")
    print(f"zeroconf service types: {len(zc.get('ZEROCONF', {}))}")
    print(f"homekit models: {len(zc.get('HOMEKIT', {}))}")
    print(f"ssdp domains: {len(ssdp.get('SSDP', {}))}")


if __name__ == "__main__":
    main()
