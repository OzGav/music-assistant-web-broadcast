"""Helper functions for the Web Broadcast player provider."""

from __future__ import annotations

from typing import TYPE_CHECKING

from slugify import slugify

from .constants import ARTWORK_EXTENSION, ARTWORK_PATH_PREFIX

if TYPE_CHECKING:
    from music_assistant_models.player_queue import PlayerQueue
    from music_assistant_models.queue_item import QueueItem
    from music_assistant_models.streamdetails import StreamMetadata

    from music_assistant.controllers.metadata import MetaDataController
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
    stream_metadata = _shown_stream_metadata(current_item, audio_analysis)
    if stream_metadata and stream_metadata.title:
        if stream_metadata.artist:
            return f"{stream_metadata.artist} - {stream_metadata.title}"
        return stream_metadata.title
    return current_item.name or DEFAULT_TITLE


def artwork_url_for_queue(
    queue: PlayerQueue | None,
    audio_analysis: AudioAnalysisController,
    metadata: MetaDataController,
    base_url: str,
) -> str:
    """
    Return the URL of the cover art of what the queue plays, empty when it has none.

    :param queue: The queue of the station.
    :param audio_analysis: The server's audio analysis, which tells what a stream shows now.
    :param metadata: The server's metadata controller, which serves the images.
    :param base_url: The base URL of the stream server.
    """
    current_item = queue.current_item if queue else None
    if current_item is None:
        return ""
    stream_metadata = _shown_stream_metadata(current_item, audio_analysis)
    if stream_metadata and stream_metadata.image_url:
        image_id = metadata.compute_image_id("builtin", stream_metadata.image_url)
    elif current_item.image:
        image_id = metadata.compute_image_id(current_item.image.provider, current_item.image.path)
    else:
        return ""
    # StreamUrl often holds the link to a website, so a receiver may only take a URL with the
    # extension of an image for cover art. The image proxy of the server has no such URLs.
    return f"{base_url}{ARTWORK_PATH_PREFIX}{image_id}{ARTWORK_EXTENSION}"


def format_icy_metadata_frame(title: str, artwork_url: str | None = None) -> bytes:
    """
    Return the ICY metadata block that announces a title.

    :param title: The title to announce.
    :param artwork_url: The URL of the cover art, empty to clear the last one, None to send none.
    """
    # The sequence that ends a field would cut the title and turn its rest into other fields.
    title = title.replace("';", "\N{RIGHT SINGLE QUOTATION MARK};")
    artwork = b"" if artwork_url is None else f"StreamUrl='{artwork_url}';".encode()
    payload = f"StreamTitle='{title}';".encode() + artwork
    if len(payload) > _ICY_MAX_PAYLOAD:
        overflow = len(payload) - _ICY_MAX_PAYLOAD
        shortened = title.encode()[:-overflow].decode(errors="ignore")
        payload = f"StreamTitle='{shortened}';".encode() + artwork
    payload += bytes(-len(payload) % _ICY_BLOCK_SIZE)
    return bytes((len(payload) // _ICY_BLOCK_SIZE,)) + payload


def _shown_stream_metadata(
    item: QueueItem, audio_analysis: AudioAnalysisController
) -> StreamMetadata | None:
    """Return what the stream of a queue item shows now, such as the song on a radio station."""
    if item.streamdetails is None:
        return None
    return audio_analysis.shown_stream_metadata(item.streamdetails)
