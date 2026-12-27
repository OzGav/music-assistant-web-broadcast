"""The player of a Web Broadcast station."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType, PlaybackState, PlayerFeature
from music_assistant_models.errors import UnsupportedFeaturedException
from music_assistant_models.player import DeviceInfo, PlayerMedia, PlayerSource

from music_assistant.constants import (
    CONF_ENABLE_ICY_METADATA,
    CONF_ENTRY_ENABLE_ICY_METADATA,
    PlaybackMethod,
)
from music_assistant.models.player_protocol import PlayableFormat, PlayerProtocol

from .broadcast import Broadcast
from .constants import (
    BIT_RATES,
    CONF_BIT_RATE,
    CONF_STREAM_URL_LABEL,
    CONF_STREAM_URL_UNAVAILABLE_LABEL,
    DEFAULT_BIT_RATE,
    ICY_METADATA_BASIC,
    ICY_METADATA_FULL,
    OUTPUT_FORMAT,
)

if TYPE_CHECKING:
    from music_assistant_models.enums import ContentType

    from music_assistant.constants import PlaybackQuality
    from music_assistant.models.player import Player

    from .provider import WebBroadcastProvider


class WebBroadcastPlayer(PlayerProtocol):
    """A station: a player whose queue is broadcast on a fixed URL."""

    def __init__(
        self,
        provider: WebBroadcastProvider,
        protocol_id: str,
        station_slug: str,
        display_name: str,
    ) -> None:
        """
        Initialize the player of a station.

        :param provider: The provider of the station.
        :param protocol_id: The protocol id of the station.
        :param station_slug: The URL-safe slug of the station.
        :param display_name: The name of the station.
        """
        super().__init__(provider, protocol_id)
        self._station_slug = station_slug
        self._stream_url: str | None = None
        self._attr_name = display_name
        self._attr_supported_features = {PlayerFeature.PLAY_MEDIA}
        self._attr_device_info = DeviceInfo(
            model="Web Broadcast Station",
            manufacturer="Music Assistant",
        )
        self.broadcast = Broadcast(self)

    @property
    def source_list(self) -> list[PlayerSource]:
        """Return the queue of the station as its only source, without pause and seek."""
        # Replaces the queue source the player gets by default: a broadcast cannot seek, and
        # the UI offers stop in place of pause. A station that does not play can be started.
        if (player := self.player) is None:
            return []
        queue = self.mass.player_queues.get(self.queue_id or player.player_id)
        return [
            PlayerSource(
                id=player.player_id,
                name="Music Assistant Queue",
                passive=False,
                can_play_pause=(
                    self._attr_playback_state != PlaybackState.PLAYING
                    and bool(queue and queue.items)
                ),
                can_seek=False,
                can_next_previous=True,
            ),
        ]

    @property
    def playable_formats(self) -> list[PlayableFormat]:
        """Return MP3, the only format a station streams."""
        # A listener can tune in to MP3 at any moment. FLAC and WAV start with a header that
        # a listener who tunes in later never gets.
        return [
            PlayableFormat(
                OUTPUT_FORMAT.content_type, (OUTPUT_FORMAT.sample_rate,), (OUTPUT_FORMAT.bit_depth,)
            )
        ]

    @property
    def live_source_codecs(self) -> dict[PlaybackQuality, ContentType]:
        """Return MP3 only, the one codec a station streams, which hides the live source setting."""
        return self.playback_quality_codecs

    @property
    def declares_supported_sample_rates(self) -> bool:
        """Return True: a station streams the one format of its playable formats."""
        return True

    @property
    def playback_methods(self) -> set[PlaybackMethod]:
        """Return the continuous stream as the only playback method: the queue is one stream."""
        return {PlaybackMethod.CONTINUOUS}

    @property
    def queue_id(self) -> str | None:
        """Return the id of the queue of the station, None while it has no player."""
        if (player := self.player) is None:
            return None
        # Since server 2.12 a queue has an id of its own, before that it has the id of its player.
        queue_id_for = getattr(self.mass.player_queues, "queue_id_for", None)
        return str(queue_id_for(player.player_id)) if queue_id_for else player.player_id

    @property
    def bit_rate(self) -> int:
        """Return the bit rate of the MP3 stream of the station, in kbit/s."""
        value = self.get_config_value(CONF_BIT_RATE, DEFAULT_BIT_RATE)
        return value if isinstance(value, int) and value in BIT_RATES else DEFAULT_BIT_RATE

    @property
    def send_artwork(self) -> bool:
        """Return whether listeners that ask for titles get the address of the cover art too."""
        return self.get_config_value(CONF_ENABLE_ICY_METADATA) == ICY_METADATA_FULL

    def set_stream_url(self, url: str | None) -> None:
        """
        Set the URL the station is served on, to show in its settings.

        :param url: The URL, None while the station is not served.
        """
        self._stream_url = url

    async def get_config_entries(self) -> list[ConfigEntry]:
        """Return the config entries of the station."""
        return [
            # The ICY metadata setting of the server, without the choice to switch it off: a
            # station always sends titles to a listener that asks for them. A change applies to
            # the running stream, so playback does not have to restart.
            replace(
                CONF_ENTRY_ENABLE_ICY_METADATA,
                options=[
                    ConfigValueOption(ICY_METADATA_BASIC),
                    ConfigValueOption(ICY_METADATA_FULL),
                ],
                default_value=ICY_METADATA_BASIC,
                requires_reload=False,
            ),
            ConfigEntry(
                key=CONF_BIT_RATE,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_BIT_RATE,
                options=[
                    ConfigValueOption(bit_rate, title=f"{bit_rate} kbit/s")
                    for bit_rate in BIT_RATES
                ],
            ),
            ConfigEntry(
                key=CONF_STREAM_URL_LABEL,
                type=ConfigEntryType.LABEL,
                translation_params=[self._stream_url],
            )
            if self._stream_url
            else ConfigEntry(key=CONF_STREAM_URL_UNAVAILABLE_LABEL, type=ConfigEntryType.LABEL),
        ]

    async def on_attach(self, player: Player) -> None:
        """Start serving the station on its URL."""
        self._provider_of_station.open_station(self._station_slug)

    async def on_detach(self) -> None:
        """End the stream and stop serving the station on its URL."""
        await super().on_detach()
        self.mark_idle()
        await self._provider_of_station.close_station(self._station_slug)

    async def play_media(self, media: PlayerMedia) -> None:
        """
        Broadcast a media of the station's queue, once someone listens.

        :param media: The media to broadcast.
        :raises UnsupportedFeaturedException: When the media is not from the station's queue.
        """
        queue_id = self.queue_id
        if media.queue_item_id is None or queue_id is None or media.source_id != queue_id:
            raise UnsupportedFeaturedException(
                f"{self.display_name} can only broadcast what is played from its queue",
                translation_key="source_not_supported",
                translation_owner=self.translation_owner,
                translation_args=[self.display_name],
            )
        self.broadcast.play(media)
        self._attr_current_media = media
        self._attr_playback_state = PlaybackState.PLAYING
        # The position only runs once the audio of the media flows, see report_playing.
        self._attr_elapsed_time = 0
        self._attr_elapsed_time_last_updated = None
        self.update_state()

    async def play(self) -> None:
        """Play on from where a station paused because nobody listened."""
        # The queue only asks a paused station to play. It plays on from this position, and
        # play_media holds the media until someone listens.
        self._attr_playback_state = PlaybackState.PLAYING
        self._attr_elapsed_time_last_updated = time.time()
        self.update_state()
        self.broadcast.resume_queue()

    async def stop(self) -> None:
        """Stop the station: its listeners hear silence until something is played again."""
        self.broadcast.stop()
        self.mark_idle()

    def report_playing(self) -> None:
        """Report that the audio of the current media started to flow."""
        if self._attr_playback_state != PlaybackState.PLAYING:
            return
        self._attr_elapsed_time = 0
        self._attr_elapsed_time_last_updated = time.time()
        self.update_state()

    def report_paused(self) -> None:
        """Report the station as paused at its current position."""
        self._attr_elapsed_time = self.corrected_elapsed_time or 0
        self._attr_elapsed_time_last_updated = time.time()
        self._attr_playback_state = PlaybackState.PAUSED
        self.update_state()

    def mark_idle(self) -> None:
        """Report the station as idle, with nothing being broadcast."""
        self._attr_playback_state = PlaybackState.IDLE
        self._attr_current_media = None
        self._attr_elapsed_time = None
        self._attr_elapsed_time_last_updated = None
        self.update_state()

    @property
    def _provider_of_station(self) -> WebBroadcastProvider:
        """Return the provider of the station."""
        return cast("WebBroadcastProvider", self.provider)
