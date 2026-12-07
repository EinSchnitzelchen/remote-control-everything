import json
import os

from .structures import AmazonDevice, AmazonMediaState, AmazonMusicProvider, AmazonVolumeState


class CannotAuthenticate(Exception):
    pass


class WrongMethod(Exception):
    pass


def _record(*call):
    path = os.environ.get("FAKE_ALEXA_CALLS")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(list(call), default=str) + "\n")


class _Signal(list):
    frozen = False

    def freeze(self):
        self.frozen = True

    async def send(self, *args):
        for receiver in self:
            await receiver(*args)


class _Login:
    def __init__(self, api):
        self._api = api

    async def login_mode_interactive(self, otp_code):
        _record("login_interactive", self._api.email, bool(self._api.password), otp_code)
        if otp_code == "000000":
            raise CannotAuthenticate("the code was not accepted")
        self._api.login_data = {"access_token": "issued", "site": "https://www.amazon.de"}
        return self._api.login_data

    async def login_mode_stored_data(self):
        if not self._api.login_data:
            raise WrongMethod
        _record("login_stored", self._api.email, bool(self._api.password))
        self._api.login_data = {**self._api.login_data, "access_token": "refreshed"}   # Amazon rotates tokens
        return self._api.login_data


class AmazonEchoApi:
    def __init__(self, client_session, login_email, login_password, *, save_data, login_data=None):
        self.email, self.password, self.login_data = login_email, login_password, login_data
        self.save_path = save_data.path
        assert save_data.callback is None, "the helper must not ask for raw responses on disk"
        self.login = _Login(self)
        self.domain = "de"
        self.routines: list[str] = []
        self.on_volume_state_event = _Signal()
        self.on_media_state_event = _Signal()
        self.on_dnd_event = _Signal()
        self._devices = {
            "S1": AmazonDevice("Küche", "S1"),
            "S2": AmazonDevice("Büro", "S2", online=False),
            "S3": AmazonDevice("Steckdose", "S3", device_family="PLUG", voice_control_supported=False,
                               media_player_supported=False),
        }

    @property
    async def music_providers(self):
        return {"AMAZON_MUSIC": AmazonMusicProvider("AMAZON_MUSIC", "Amazon Music", "AVAILABLE", True),
                "SPOTIFY": AmazonMusicProvider("SPOTIFY", "Spotify", "AVAILABLE", False)}

    async def get_devices_data(self):
        return self._devices

    async def sync_media_state(self):
        if self.on_volume_state_event.frozen:
            await self.on_volume_state_event.send({"S1": AmazonVolumeState(40, False)})
        if self.on_media_state_event.frozen:
            await self.on_media_state_event.send({"S1": AmazonMediaState("PLAYING", "Song", "Artist", "Album")})

    async def sync_dnd_state(self):
        if os.environ.get("FAKE_ALEXA_DND_FAILS"):
            raise RuntimeError("dnd endpoint down")
        if self.on_dnd_event.frozen:
            await self.on_dnd_event.send({"S1": True})

    async def update_routines(self):
        self.routines = ["Gute Nacht", "Guten Morgen"]

    async def set_default_device(self, device):
        _record("set_default_device", device.serial_number)

    async def call_routine(self, name):
        _record("call_routine", name)

    async def call_alexa_speak(self, device, text):
        _record("speak", device.serial_number, text)

    async def call_alexa_announcement(self, device, text, display_text=None):
        _record("announce", device.serial_number, text)

    async def call_alexa_text_command(self, device, text):
        _record("text_command", device.serial_number, text)

    async def call_alexa_sound(self, device, name):
        _record("sound", device.serial_number, name)

    async def call_alexa_music(self, device, phrase, provider_id):
        _record("music", device.serial_number, phrase, provider_id)

    async def set_device_volume(self, device, volume):
        _record("volume", device.serial_number, volume)

    async def set_do_not_disturb(self, device, enable):
        _record("dnd", device.serial_number, enable)

    async def send_media_command(self, device, command):
        _record("media", device.serial_number, command.value)
