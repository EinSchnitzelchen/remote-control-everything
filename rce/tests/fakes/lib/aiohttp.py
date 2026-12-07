"""Stand-in for aiohttp in helper tests: the alexa helper only creates and closes a session."""


class ClientSession:
    closed = False

    async def close(self):
        self.closed = True
