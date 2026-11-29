"""Conformance case: Windows PC. Status only; WinRM 5985, SSH 22, RDP 3389. No action may touch a real host."""
PORTS = [5985, 22, 3389]
SAFE_ACTIONS: list[str] = []   # sleep/lock/run/shutdown/processes/uptime would act on THIS machine if it runs WinRM/SSH


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """WinRM mode with an account that does not exist: at worst one failed login for 'rce-conformance-test'."""
    keyring[adapter._login_key()] = {"username": "rce-conformance-test", "password": "not-a-real-password",
                                     "transport": "ntlm", "port": 5985}
