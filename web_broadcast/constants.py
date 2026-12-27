"""Constants for the Web Broadcast player provider."""

from __future__ import annotations

from typing import Final

from music_assistant_models.enums import ContentType
from music_assistant_models.media_items import AudioFormat

# Provider config key holding the list of station names.
CONF_STATIONS: Final[str] = "stations"
# Provider config key of the read-only entries that list the URL of each station.
CONF_STATION_URL_LABEL: Final[str] = "station_url"
# Player config key of the read-only entry that shows the URL of a station.
CONF_STREAM_URL_LABEL: Final[str] = "stream_url"
# Player config key of the bit rate of the MP3 stream of a station, in kbit/s.
CONF_BIT_RATE: Final[str] = "bit_rate"
BIT_RATES: Final[tuple[int, ...]] = (128, 192, 256, 320)
DEFAULT_BIT_RATE: Final[int] = 192
# Values of the ICY metadata setting of the server: the title alone, or the cover art as well.
ICY_METADATA_BASIC: Final[str] = "basic"
ICY_METADATA_FULL: Final[str] = "full"
# Size in pixels of the cover art, one the image proxy of the server offers.
ARTWORK_SIZE: Final[int] = 512
# Player config key of the read-only entry shown in its place while the station has no URL.
CONF_STREAM_URL_UNAVAILABLE_LABEL: Final[str] = "stream_url_unavailable"

# Prefix of the protocol id of a station, followed by its slug.
PLAYER_ID_PREFIX: Final[str] = "web_broadcast_"
# Path on the stream server under which each station is served.
URL_PATH_PREFIX: Final[str] = "/web_broadcast/"
# Path on the stream server under which the cover art is served, followed by the id the image
# proxy of the server knows the image by and the extension.
ARTWORK_PATH_PREFIX: Final[str] = f"{URL_PATH_PREFIX}artwork/"
ARTWORK_EXTENSION: Final[str] = ".jpg"

# Every source is read in this one format, so the encoder never has to change.
PCM_FORMAT: Final[AudioFormat] = AudioFormat(
    content_type=ContentType.PCM_F32LE, sample_rate=44100, bit_depth=32, channels=2
)
OUTPUT_FORMAT: Final[AudioFormat] = AudioFormat(
    content_type=ContentType.MP3,
    sample_rate=44100,
    bit_depth=16,
    channels=2,
)
SILENCE_SECONDS: Final[float] = 0.1
SILENCE_CHUNK: Final[bytes] = bytes(int(PCM_FORMAT.pcm_sample_size * SILENCE_SECONDS))
# Audio the encoder reads ahead of real time when it starts, to fill the first listener's buffer.
INITIAL_BURST_SECONDS: Final[int] = 2

# Size in bytes of an encoded chunk, and the audio a listener gets between two ICY metadata
# blocks (icy-metaint).
ICY_METADATA_INTERVAL: Final[int] = 16_384
# Encoded chunks a listener may fall behind; beyond that its oldest chunk is dropped, so a slow
# listener never holds up the others.
LISTENER_QUEUE_SIZE: Final[int] = 32
# Long enough for a device that lost its connection to tune in again before the queue pauses,
# short enough that little of the queue plays to nobody.
LISTENER_GRACE_PERIOD: Final[float] = 10.0
