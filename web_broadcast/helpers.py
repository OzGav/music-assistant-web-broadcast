"""Helper functions for the Web Broadcast player provider."""

from __future__ import annotations

from typing import TYPE_CHECKING

from slugify import slugify

if TYPE_CHECKING:
    from music_assistant_models.player_queue import PlayerQueue

    from music_assistant.controllers.streams.audio_analysis import AudioAnalysisController

DEFAULT_TITLE = "Music Assistant"
# The length byte of an ICY metadata block counts blocks of 16 bytes.
_ICY_BLOCK_SIZE = 16
_ICY_MAX_PAYLOAD = 255 * _ICY_BLOCK_SIZE


def slugify_station_name(name: str) -> str:
    """
    Return the URL-safe slug of a station name.

    :param name: The name of the station.
    :return: A lowercase ASCII slug, empty when the name has no letters or digits.
    """
    return slugify(name)


def icy_title_for_queue(queue: PlayerQueue | None, audio_analysis: AudioAnalysisController) -> str:
    """
    Return the title to send as ICY metadata for what the queue plays.

    :param queue: The queue of the station.
    :param audio_analysis: The server's audio analysis, which tells what a stream shows now.
    """
    current_item = queue.current_item if queue else None
    if current_item is None:
        return DEFAULT_TITLE
    stream_metadata = (
        audio_analysis.shown_stream_metadata(current_item.streamdetails)
        if current_item.streamdetails
        else None
    )
    if stream_metadata and stream_metadata.title:
        if stream_metadata.artist:
            return f"{stream_metadata.artist} - {stream_metadata.title}"
        return stream_metadata.title
    return current_item.name or DEFAULT_TITLE


def format_icy_metadata_frame(title: str) -> bytes:
    """
    Return the ICY metadata block that announces a title.

    :param title: The title to announce.
    """
    payload = f"StreamTitle='{title}';".encode()
    if len(payload) > _ICY_MAX_PAYLOAD:
        overflow = len(payload) - _ICY_MAX_PAYLOAD
        shortened = title.encode()[:-overflow].decode(errors="ignore")
        payload = f"StreamTitle='{shortened}';".encode()
    payload += bytes(-len(payload) % _ICY_BLOCK_SIZE)
    return bytes((len(payload) // _ICY_BLOCK_SIZE,)) + payload
