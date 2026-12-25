"""The always-open MP3 stream of one Web Broadcast station."""

from __future__ import annotations

import asyncio
from contextlib import aclosing, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant_models.enums import PlaybackState
from music_assistant_models.errors import AudioError, MusicAssistantError

from music_assistant.constants import (
    DEFAULT_STREAM_HEADERS,
    DLNA_CONTENT_FEATURES_REALTIME,
    ICY_HEADERS,
)
from music_assistant.helpers.audio import get_mime_type
from music_assistant.helpers.ffmpeg import get_ffmpeg_stream
from music_assistant.helpers.util import sanitize_http_header_value

from .constants import (
    ICY_METADATA_INTERVAL,
    INITIAL_BURST_SECONDS,
    LISTENER_GRACE_PERIOD,
    LISTENER_QUEUE_SIZE,
    OUTPUT_FORMAT,
    PCM_FORMAT,
    SILENCE_CHUNK,
    SILENCE_SECONDS,
)
from .helpers import artwork_url_for_queue, format_icy_metadata_frame, icy_title_for_queue

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from music_assistant_models.player import PlayerMedia

    from .player import WebBroadcastPlayer

# ICY "no change" block: a zero length byte without a payload.
_ICY_NO_CHANGE_FRAME = b"\x00"
# How long a closing station waits for its encoder to end by itself.
_ENCODER_STOP_TIMEOUT = 3.0


@dataclass(eq=False)
class Listener:
    """One HTTP connection tuned in to a station."""

    queue: asyncio.Queue[bytes | None]
    wants_titles: bool
    last_metadata_sent: bytes = b""
    has_artwork: bool = False


class Broadcast:
    """
    The MP3 stream of one station, shared by everyone tuned in to it.

    The stream never ends while someone listens: it carries the audio of the media the queue
    plays, and silence when there is none. Audio is only read from a source while someone
    listens.
    """

    def __init__(self, player: WebBroadcastPlayer) -> None:
        """
        Initialize the stream of a station.

        :param player: The player of the station.
        """
        self._player = player
        self._mass = player.mass
        self._logger = player.logger
        self._listeners: set[Listener] = set()
        self._encoder_task: asyncio.Task[None] | None = None
        self._encoder_stop_requested = False
        # The media of the current source, None while the station sends silence.
        self._source: PlayerMedia | None = None
        # Changes with every new source and every stop, so a source that was replaced is
        # never taken for one that ended, and a source is never read twice.
        self._revision = 0
        self._started_revision: int | None = None
        self._paused_without_listener = False
        self._closing = False
        # The bit rate of the running encoder, in kbit/s.
        self._bit_rate: int | None = None
        self._current_metadata = b""
        # The same title with an empty URL, for a listener that still shows cover art.
        self._clearing_metadata = b""
        # The URL of the cover art in the current metadata, None when it holds no URL.
        self._artwork_url: str | None = None

    def play(self, media: PlayerMedia) -> None:
        """
        Make a media the source of the stream, in place of what it plays now.

        Without a listener the media is held until someone tunes in.

        :param media: The media to broadcast.
        """
        self._source = media
        self._revision += 1
        self._paused_without_listener = False

    def stop(self) -> None:
        """Stop reading the source: listeners hear silence until the next media is played."""
        # A station that paused without a listener keeps that state: the queue stops it once
        # the pause outlasts its pause timeout, and the next listener still resumes it.
        self._source = None
        self._revision += 1

    def resume_queue(self) -> None:
        """Have the queue of the station play on from where it paused."""
        self._paused_without_listener = False
        if (player := self._player.player) is None:
            return
        self._mass.create_task(self._mass.player_queues.resume(player.player_id))

    async def serve(self, request: web.Request) -> web.StreamResponse:
        """
        Answer a request for the stream of the station.

        :param request: The request of a listener, or a HEAD probe.
        """
        if self._closing:
            raise web.HTTPServiceUnavailable(reason="The station is closing")
        if request.method == "HEAD":
            return web.Response(status=200, headers=self._response_headers(wants_titles=False))
        listener = Listener(
            queue=asyncio.Queue(maxsize=LISTENER_QUEUE_SIZE),
            wants_titles=request.headers.get("Icy-MetaData", "") == "1",
        )
        first_listener = not self._listeners
        self._listeners.add(listener)
        if first_listener:
            self._on_first_listener()
        try:
            return await self._stream_to_listener(request, listener)
        finally:
            self._listeners.discard(listener)
            if not self._listeners:
                self._mass.call_later(
                    LISTENER_GRACE_PERIOD, self._on_grace_period_over, task_id=self._grace_task_id
                )

    async def close(self) -> None:
        """Stop the stream and disconnect every listener."""
        self._closing = True
        try:
            self._mass.cancel_timer(self._grace_task_id)
            self.stop()
            self._paused_without_listener = False
            self._disconnect_listeners()
            if (task := self._encoder_task) is None or task.done():
                return
            # Ending the encoder at a chunk boundary lets ffmpeg close cleanly; a cancel is the
            # fallback for an encoder that hangs.
            self._encoder_stop_requested = True
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=_ENCODER_STOP_TIMEOUT)
            except TimeoutError:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        finally:
            self._closing = False

    async def _stream_to_listener(
        self, request: web.Request, listener: Listener
    ) -> web.StreamResponse:
        """Send the stream to one listener until it leaves or is disconnected."""
        response = web.StreamResponse(
            status=200,
            reason="OK",
            headers=self._response_headers(wants_titles=listener.wants_titles),
        )
        # Without a Content-Length an HTTP/1.1 listener gets chunked transfer encoding and an
        # HTTP/1.0 one a plain stream until the connection closes.
        response.force_close()
        await response.prepare(request)
        self._logger.debug(
            "Listener tuned in to %s (titles: %s)", self._player.display_name, listener.wants_titles
        )
        bytes_until_metadata = ICY_METADATA_INTERVAL
        try:
            while (chunk := await listener.queue.get()) is not None:
                if listener.wants_titles:
                    # Count the audio bytes per listener: a chunk does not always end where
                    # the next metadata block is due.
                    audio, chunk = chunk, b""
                    while audio:
                        head, audio = audio[:bytes_until_metadata], audio[bytes_until_metadata:]
                        chunk += head
                        bytes_until_metadata -= len(head)
                        if bytes_until_metadata == 0:
                            chunk += self._next_metadata_frame(listener)
                            bytes_until_metadata = ICY_METADATA_INTERVAL
                try:
                    await response.write(chunk)
                except ConnectionError:
                    break
        finally:
            self._logger.debug("Listener left %s", self._player.display_name)
        return response

    @property
    def _grace_task_id(self) -> str:
        """Return the id of the timer that runs once the last listener stayed away."""
        return f"web_broadcast_grace_{self._player.protocol_id}"

    def _on_first_listener(self) -> None:
        """Start the encoder and the queue for the first listener."""
        self._mass.cancel_timer(self._grace_task_id)
        self._encoder_stop_requested = False
        if self._encoder_task is None:
            self._start_encoder()
        if self._paused_without_listener:
            self.resume_queue()

    def _on_grace_period_over(self) -> None:
        """Pause a station that plays to nobody and stop its encoder."""
        if self._listeners:
            return
        if self._is_playing():
            self._logger.debug("Nobody listens to %s, pausing", self._player.display_name)
            self._pause()
        self._encoder_stop_requested = True

    def _is_playing(self) -> bool:
        """Return whether the station plays a source."""
        return self._source is not None and self._player.playback_state == PlaybackState.PLAYING

    def _pause(self) -> None:
        """Stop reading the source and report a pause that the next listener resumes."""
        self.stop()
        self._paused_without_listener = True
        self._player.report_paused()

    def _start_encoder(self) -> None:
        """Start the encoder of the stream."""
        self._encoder_task = self._mass.create_task(
            self._run_encoder(), task_name=f"web_broadcast_encoder_{self._player.protocol_id}"
        )

    async def _run_encoder(self) -> None:
        """Encode the station's audio and hand each chunk to every listener."""
        self._bit_rate = self._player.bit_rate
        encoder = get_ffmpeg_stream(
            audio_input=self._pcm_input(),
            input_format=PCM_FORMAT,
            output_format=OUTPUT_FORMAT,
            # Paced at the input, so music and silence share one clock and the stream never
            # runs ahead of playback.
            extra_input_args=[
                "-readrate",
                "1",
                "-readrate_initial_burst",
                str(INITIAL_BURST_SECONDS),
            ],
            extra_output_args=[
                # Comes after the default bit rate of the server, so this one applies.
                "-b:a",
                f"{self._bit_rate}k",
                # A live stream has no use for the tags and the seek header of an MP3 file.
                "-id3v2_version",
                "0",
                "-write_xing",
                "0",
            ],
            chunk_size=ICY_METADATA_INTERVAL,
        )
        try:
            async with aclosing(encoder):
                async for chunk in encoder:
                    self._update_metadata()
                    self._fan_out(chunk)
                    if self._encoder_stop_requested and not self._listeners:
                        break
        except AudioError as err:
            self._logger.warning("Encoder of %s failed: %s", self._player.display_name, err)
            # The listeners reconnect, which starts a new encoder and resumes the queue.
            self._disconnect_listeners()
        finally:
            self._encoder_task = None
            self._encoder_stop_requested = False
            self._bit_rate = None
            if self._started_revision == self._revision and self._is_playing():
                # The source was read in part and cannot be read again.
                self._pause()
            # A listener that tuned in while the encoder ended gets a new one.
            if self._listeners and not self._closing:
                self._start_encoder()
                if self._paused_without_listener:
                    self.resume_queue()

    async def _pcm_input(self) -> AsyncGenerator[bytes]:
        """Yield the audio of the current source, and silence while there is none."""
        while True:
            media, revision = self._source, self._revision
            if media is not None and revision != self._started_revision:
                self._started_revision = revision
                async for chunk in self._source_pcm(media, revision):
                    yield chunk
            else:
                yield SILENCE_CHUNK

    async def _source_pcm(self, media: PlayerMedia, revision: int) -> AsyncGenerator[bytes]:
        """Yield the audio of one source until it ends or is replaced, silence while it starts."""
        stream = self._mass.streams.get_stream(media, PCM_FORMAT, self._player.protocol_id)
        try:
            async with aclosing(stream):
                first_chunk = asyncio.ensure_future(anext(stream))
                try:
                    while not first_chunk.done():
                        await asyncio.wait({first_chunk}, timeout=SILENCE_SECONDS)
                        if revision != self._revision:
                            return
                        if not first_chunk.done():
                            yield SILENCE_CHUNK
                finally:
                    if not first_chunk.done():
                        first_chunk.cancel()
                        with suppress(asyncio.CancelledError, StopAsyncIteration):
                            await first_chunk
                with suppress(StopAsyncIteration):
                    chunk = first_chunk.result()
                    # The queue measures its position against the audio of this source.
                    self._player.report_playing()
                    yield chunk
                    async for chunk in stream:
                        if revision != self._revision:
                            return
                        yield chunk
        except MusicAssistantError as err:
            # A failing source must not end the stream of the listeners.
            self._logger.warning(
                "Source %s failed on %s: %s",
                media.title or media.uri,
                self._player.display_name,
                err,
            )
        if revision == self._revision:
            self._on_source_ended(media)

    def _on_source_ended(self, media: PlayerMedia) -> None:
        """Go idle after a source ended, for the queue to play on or to stay at its end."""
        self._source = None
        # At the end of the queue the station stays idle; when the flow ended early, for a
        # live item for example, the queue sends the next item on the idle and silence covers
        # the gap.
        self._logger.debug("Source of %s ended", media.title or media.uri)
        self._player.mark_idle()

    def _fan_out(self, chunk: bytes) -> None:
        """Hand a chunk to every listener, dropping the oldest chunk of one that fell behind."""
        for listener in list(self._listeners):
            try:
                listener.queue.put_nowait(chunk)
            except asyncio.QueueFull:
                listener.queue.get_nowait()
                listener.queue.put_nowait(chunk)

    def _disconnect_listeners(self) -> None:
        """End the response of every listener."""
        listeners, self._listeners = self._listeners, set()
        for listener in listeners:
            _disconnect(listener)

    def _current_title(self) -> str:
        """Return the title of what the station sends now."""
        if self._source is None or (player := self._player.player) is None:
            return self._player.display_name
        return icy_title_for_queue(
            self._mass.player_queues.get(player.player_id), self._mass.streams.audio_analysis
        )

    def _update_metadata(self) -> None:
        """Bring the metadata for the listeners in line with what the station sends now."""
        title = self._current_title()
        self._artwork_url = self._current_artwork_url()
        self._current_metadata = format_icy_metadata_frame(title, self._artwork_url)
        self._clearing_metadata = format_icy_metadata_frame(title, "")

    def _current_artwork_url(self) -> str | None:
        """Return the URL of the cover art to send, empty without one, None when switched off."""
        if not self._player.send_artwork:
            return None
        if self._source is None or (player := self._player.player) is None:
            return ""
        return artwork_url_for_queue(
            self._mass.player_queues.get(player.player_id),
            self._mass.streams.audio_analysis,
            self._mass.metadata,
            self._mass.streams.base_url,
        )

    def _next_metadata_frame(self, listener: Listener) -> bytes:
        """Return the ICY metadata block a listener is due: what plays when it changed for it."""
        current = self._current_metadata
        if not current or current == listener.last_metadata_sent:
            return _ICY_NO_CHANGE_FRAME
        listener.last_metadata_sent = current
        had_artwork, listener.has_artwork = listener.has_artwork, bool(self._artwork_url)
        if had_artwork and self._artwork_url is None:
            # Switched off while it listens: it would go on showing the last cover art.
            return self._clearing_metadata
        return current

    def _response_headers(self, *, wants_titles: bool) -> dict[str, str]:
        """Return the headers of a response to a listener."""
        station_name = sanitize_http_header_value(self._player.display_name)
        headers = {
            **DEFAULT_STREAM_HEADERS,
            "contentFeatures.dlna.org": DLNA_CONTENT_FEATURES_REALTIME,
            "Content-Type": get_mime_type(OUTPUT_FORMAT.output_format_str),
            "icy-name": station_name,
        }
        if wants_titles:
            headers |= {
                **ICY_HEADERS,
                "icy-name": station_name,
                "icy-description": f"Music Assistant station: {station_name}",
                "icy-br": str(self._bit_rate or self._player.bit_rate),
                "icy-pub": "0",
                "icy-metaint": str(ICY_METADATA_INTERVAL),
            }
        return headers


def _disconnect(listener: Listener) -> None:
    """Tell a listener's response to end."""
    while not listener.queue.empty():
        listener.queue.get_nowait()
    listener.queue.put_nowait(None)
