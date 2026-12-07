from dataclasses import dataclass
from enum import Enum
from typing import Any


@dataclass
class AmazonSaveDataConfig:
    path: Any
    callback: Any = None


class AmazonMediaControls(str, Enum):
    Play = "PlayCommand"
    Stop = "StopSequence"
    Pause = "PauseCommand"
    Next = "NextCommand"
    Previous = "PreviousCommand"
    Rewind = "RewindCommand"
    FastForward = "ForwardCommand"


@dataclass
class AmazonDevice:
    account_name: str
    serial_number: str
    device_family: str = "ECHO"
    device_type: str = "A1"
    model: str | None = "Echo Dot"
    online: bool = True
    voice_control_supported: bool = True
    media_player_supported: bool = True


@dataclass
class AmazonVolumeState:
    volume: int | None
    is_muted: bool | None


@dataclass
class AmazonMediaState:
    player_state: str | None
    now_playing_title: str | None
    now_playing_line1: str | None
    now_playing_line2: str | None


@dataclass
class AmazonMusicProvider:
    provider_id: str
    provider_name: str
    availability: str
    default_provider: bool
