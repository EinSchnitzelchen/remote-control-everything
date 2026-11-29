"""Conformance case: Vestel SmartCenter. Plain HTTP on 56789/56790, WebSocket on 7681, DLNA on 2870.
No pairing. 'TV unreachable' is a valid ok status (the TV is simply off)."""
PORTS = [56789, 56790, 7681, 2870]
# All of these are HTTP requests to the test address. 'on' without a MAC cannot send Wake-on-LAN.
SAFE_ACTIONS = ["apps", "home", "off", "on", "power"]
