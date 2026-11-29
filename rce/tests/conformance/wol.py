"""Conformance case: Wake-on-LAN. Sends UDP broadcasts only; nothing to connect to.
The test device has no MAC, so 'wake' must fail cleanly with a hint."""
SAFE_ACTIONS = ["wake"]
