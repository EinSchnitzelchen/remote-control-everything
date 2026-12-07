"""The Windows autostart entry runs rce.py under pythonw.exe, where sys.stdout/stderr are None.
A first version died silently on its first write, so the phone remote was gone after a reboot."""
import os
import subprocess
import sys
from pathlib import Path

RCE = Path(__file__).resolve().parents[1] / "scripts" / "rce.py"


def test_cli_survives_missing_std_streams(tmp_path):
    code = (
        "import runpy, sys\n"
        "sys.stdout = None; sys.stderr = None\n"
        f"sys.argv = [{str(RCE)!r}, 'serve', '--url']\n"
        f"runpy.run_path({str(RCE)!r}, run_name='__main__')\n"
    )
    env = {**os.environ, "RCE_NO_VENV": "1", "RCE_HOME": str(tmp_path)}
    res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "serve.json").exists()        # it got as far as loading its config
