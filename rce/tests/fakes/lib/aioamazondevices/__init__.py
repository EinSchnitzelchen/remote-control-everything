"""Stand-in for the aioamazondevices library, with the call shapes the alexa helper relies on
(those shapes are checked against the real library by tests/test_contracts.py). No network.
Calls are appended to the file named by the FAKE_ALEXA_CALLS environment variable."""
