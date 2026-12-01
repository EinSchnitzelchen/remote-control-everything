"""Installer helpers: readable pip failures, unpinned requirement copies, every adapter has its extra."""
from __future__ import annotations

from pathlib import Path

import bootstrap
from rce.adapters import REGISTRY, load

SCRIPTS = Path(bootstrap.__file__).resolve().parent


def test_pip_failures_become_actionable_sentences():
    explain = bootstrap.explain_pip_failure
    msg = explain("error: Microsoft Visual C++ 14.0 or greater is required.\nERROR: Failed building wheel for netifaces")
    assert "netifaces" in msg and "compiler" in msg
    assert "internet" in explain("ERROR: No matching distribution found for pyatv>=0.18").lower() or \
        "Python" in explain("ERROR: No matching distribution found for pyatv>=0.18")
    assert "package index" in explain("HTTPSConnectionPool: Max retries exceeded with url: /simple/zeroconf/")
    assert "rce serve --stop" in explain("ERROR: [WinError 32] The process cannot access the file")
    assert "incompatible" in explain("ERROR: ResolutionImpossible: conflicting dependencies")
    assert explain("something nobody has seen before") is None


def test_unpinned_copy_drops_upper_bounds_and_exact_pins(tmp_path):
    req = tmp_path / "requirements-x.txt"
    req.write_text("# no-deps\n# comment <3\nfoo>=1.2,<2\nbar==0.5.12\nbaz[async]>=0.0.75,<0.1\nqux\n", encoding="utf-8")
    lines = bootstrap._unpinned_copy(req).read_text(encoding="utf-8").splitlines()
    assert lines == ["# no-deps", "# comment <3", "foo>=1.2", "bar>=0.5.12", "baz[async]>=0.0.75", "qux"]


def test_every_requirement_line_is_bounded():
    """A release of any library must not reach users untested: every direct dependency has an upper bound
    or an exact pin (transitive helper packages in the hand-listed no-deps files are exempt)."""
    exempt = {"wcwidth", "attrs", "click", "android_backup", "appdirs", "croniter", "python-dateutil",
              "cryptography", "defusedxml", "micloud", "pytz", "pyyaml", "tqdm"}
    unbounded = []
    for path in SCRIPTS.glob("requirements-*.txt"):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name = line.split("[")[0].split(">")[0].split("=")[0].split("<")[0].strip().lower()
            if name in exempt:
                continue
            if "<" not in line and "==" not in line:
                unbounded.append(f"{path.name}: {line}")
    assert not unbounded, unbounded


def test_every_adapter_extra_has_a_requirements_file():
    for name in sorted(REGISTRY):
        cls = load(name)
        if cls.extra:
            assert (SCRIPTS / f"requirements-{cls.extra}.txt").exists(), f"{name}: requirements-{cls.extra}.txt missing"
        if cls.import_check and cls.import_check not in ("wakeonlan",):
            assert cls.extra, f"{name} needs '{cls.import_check}' but names no extra to install it"


def test_library_from_before_python_312_gets_a_plain_explanation():
    output = ("  import struct, io, binascii, itertools, collections, pickle, sys, os, tempfile, hashlib, importlib, imp\n"
              "ModuleNotFoundError: No module named 'imp'\nERROR: Failed to build 'construct' when getting requirements to build wheel")
    hint = bootstrap.explain_pip_failure(output)
    assert "no longer maintained" in hint and "Python 3.11" in hint and "other adapters are not affected" in hint
