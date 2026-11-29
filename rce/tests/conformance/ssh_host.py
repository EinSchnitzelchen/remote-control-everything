"""Conformance case: SSH host. Status only; port 22. No action may run anything on a real host."""
PORTS = [22]
SAFE_ACTIONS: list[str] = []   # run/shutdown/reboot/uptime/processes would act on THIS machine if it runs sshd


def isolate(monkeypatch, tmp_path):
    """StrictHostKeyChecking=accept-new would add 127.0.0.1 to the developer's real known_hosts."""
    from rce.adapters import ssh_host
    monkeypatch.setattr(ssh_host, "SSH_BASE_OPTS",
                        [*ssh_host.SSH_BASE_OPTS, "-o", f"UserKnownHostsFile={tmp_path / 'known_hosts'}"])


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """A user that does not exist, so no real key login can succeed."""
    keyring[adapter._settings_key()] = {"user": "rce-conformance-test", "port": 22}
