"""Tests of the stations, their players and their streams, without a server."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from music_assistant_models.enums import ContentType, MediaType, PlaybackState
from music_assistant_models.errors import AudioError, UnsupportedFeaturedException
from music_assistant_models.player import PlayerMedia

from music_assistant.constants import CONF_ENABLE_ICY_METADATA, PlaybackMethod, PlaybackQuality
from music_assistant.models.player import Player
from web_broadcast.broadcast import Listener
from web_broadcast.constants import (
    LISTENER_GRACE_PERIOD,
    PCM_FORMAT,
    SILENCE_CHUNK,
)
from web_broadcast.helpers import (
    artwork_url_for_queue,
    format_icy_metadata_frame,
    icy_title_for_queue,
    slugify_station_name,
)
from web_broadcast.player import WebBroadcastPlayer
from web_broadcast.provider import Station, WebBroadcastProvider

CHUNK_SIZE = 64
CHUNKS = [bytes([65 + index]) * CHUNK_SIZE for index in range(3)]
METADATA = b"\x01StreamTitle='T';"
PLAYER_ID = "pl000000000001"
QUEUE_ID = "qu000000000001"
PROTOCOL_ID = "web_broadcast_kitchen"
SESSION_ID = "session"
URL_PATH = "/web_broadcast/kitchen.mp3"


def _media(item_id: str, source_id: str | None = QUEUE_ID) -> PlayerMedia:
    """Return the media of an item of the station's queue."""
    media = PlayerMedia(
        uri=f"queue://{item_id}",
        media_type=MediaType.TRACK,
        source_id=source_id,
        queue_item_id=item_id,
    )
    media.queue_session_id = SESSION_ID
    return media


def _close_coroutine(target: Any, **_: Any) -> MagicMock:
    """Stand in for create_task: close a coroutine instead of running it."""
    if asyncio.iscoroutine(target):
        target.close()
    return MagicMock()


def _make_player(provider: MagicMock | WebBroadcastProvider | None = None) -> WebBroadcastPlayer:
    """Return an idle station, attached to a player, that records its state updates."""
    provider = provider or MagicMock()
    mass = cast("MagicMock", provider.mass)
    mass.create_task.side_effect = _close_coroutine
    mass.player_queues.queue_id_for.side_effect = {PLAYER_ID: QUEUE_ID}.__getitem__
    player = WebBroadcastPlayer(
        provider=cast("WebBroadcastProvider", provider),
        protocol_id=PROTOCOL_ID,
        station_slug="kitchen",
        display_name="Kitchen",
    )
    attached_to = MagicMock(player_id=PLAYER_ID)
    attached_to.name = "Kitchen"
    player._player = attached_to
    player.__dict__["update_state"] = MagicMock()
    return player


def _make_provider() -> WebBroadcastProvider:
    """Return a provider with one station and a mocked Music Assistant server."""
    provider = WebBroadcastProvider.__new__(WebBroadcastProvider)
    provider.mass = MagicMock()
    provider.config = MagicMock()
    provider.logger = MagicMock()
    provider.stations = {
        "kitchen": Station(
            slug="kitchen",
            player=_make_player(provider),
            url_path=URL_PATH,
            unregister_route=lambda: None,
        )
    }
    return provider


def _store_station_names(provider: WebBroadcastProvider, names: list[str]) -> None:
    """Make the provider read its station names from, and write them to, the given list."""
    cast("MagicMock", provider.config).get_value.side_effect = lambda _key: names
    provider.__dict__["_update_config_value"] = lambda _key, value: names.__setitem__(
        slice(None), value
    )


def _mass(player: WebBroadcastPlayer) -> MagicMock:
    """Return the mocked server of a station."""
    return cast("MagicMock", player.mass)


async def _audio(
    chunks: list[bytes],
    error: Exception | None = None,
    started: asyncio.Event | None = None,
) -> AsyncGenerator[bytes]:
    """Yield the given chunks once started, then fail with the given error if there is one."""
    if started is not None:
        await started.wait()
    for chunk in chunks:
        yield chunk
    if error is not None:
        raise error


def _serve_sources(player: WebBroadcastPlayer, sources: dict[str, AsyncGenerator[bytes]]) -> None:
    """Make the server hand out the given audio for the media of each queue item."""
    _mass(player).streams.get_stream.side_effect = lambda media, *_: sources[media.queue_item_id]


async def _read(pcm: AsyncGenerator[bytes], count: int) -> list[bytes]:
    """Return the next chunks of the audio the encoder reads."""
    return [await asyncio.wait_for(anext(pcm), timeout=5) for _ in range(count)]


# the list of stations and the URL per station


async def test_a_station_with_the_url_of_another_is_renamed() -> None:
    """A station whose name gives the URL of an earlier one is stored under a numbered name."""
    provider = _make_provider()
    provider.stations = {}
    names = ["Rock", "rock!", "Rock 2", "Rock", "Jazz"]
    _store_station_names(provider, names)
    mass = cast("MagicMock", provider.mass)
    mass.config.get_protocol_ids_of_provider.return_value = []
    mass.players.get_protocol.return_value = None
    mass.players.register = AsyncMock()

    await provider.loaded_in_mass()
    await provider.discover_players()

    assert names == ["Rock", "rock! (2)", "Rock 2 (2)", "Rock (3)", "Jazz"]
    assert [(slug, station.player.name) for slug, station in provider.stations.items()] == [
        ("rock", "Rock"),
        ("rock-2", "rock! (2)"),
        ("rock-2-2", "Rock 2 (2)"),
        ("rock-3", "Rock (3)"),
        ("jazz", "Jazz"),
    ]
    assert [call.args[0].protocol_id for call in mass.players.register.await_args_list] == [
        "web_broadcast_rock",
        "web_broadcast_rock-2",
        "web_broadcast_rock-2-2",
        "web_broadcast_rock-3",
        "web_broadcast_jazz",
    ]


async def test_discovering_again_skips_attached_stations_and_keeps_the_others() -> None:
    """A second discovery leaves an attached station alone and offers the same object again."""
    provider = _make_provider()
    provider.stations = {}
    _store_station_names(provider, ["Rock", "Jazz"])
    mass = cast("MagicMock", provider.mass)
    mass.players.get_protocol.return_value = None
    mass.players.register = AsyncMock()

    await provider.discover_players()
    first = [call.args[0] for call in mass.players.register.await_args_list]
    assert [protocol.protocol_id for protocol in first] == [
        "web_broadcast_rock",
        "web_broadcast_jazz",
    ]

    # the rock station is attached by now, the jazz station is still waiting (e.g. disabled)
    mass.players.get_protocol.side_effect = lambda protocol_id: (
        first[0] if protocol_id == "web_broadcast_rock" else None
    )
    mass.players.register.reset_mock()
    await provider.discover_players()

    assert [call.args[0] for call in mass.players.register.await_args_list] == [first[1]]


async def test_only_a_station_that_left_the_config_is_removed_on_load() -> None:
    """A stored station that is no longer configured is removed, a configured one is kept."""
    provider = _make_provider()
    _store_station_names(provider, ["Kitchen"])
    mass = cast("MagicMock", provider.mass)
    mass.config.get_protocol_ids_of_provider.return_value = [PROTOCOL_ID, "web_broadcast_gone"]
    mass.players.remove_protocol = AsyncMock()

    await provider.loaded_in_mass()

    mass.players.remove_protocol.assert_awaited_once_with("web_broadcast_gone")


async def test_a_removed_station_leaves_the_config() -> None:
    """Removing a station's player takes its name out of the stations config."""
    provider = _make_provider()
    names = ["Kitchen", "Jazz"]
    _store_station_names(provider, names)

    await provider.on_protocol_removed(PROTOCOL_ID)

    assert names == ["Jazz"]
    assert "kitchen" not in provider.stations


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Rock Radio", "rock-radio"),
        ("Jazz / Blues 24/7", "jazz-blues-24-7"),
        ("Café", "cafe"),
        ("   spaces   ", "spaces"),
        ("", ""),
        ("!!!", ""),
    ],
)
def test_slugify_station_name(name: str, expected: str) -> None:
    """A station name gives a URL-safe lowercase slug."""
    assert slugify_station_name(name) == expected


# the route per attached station


async def test_a_station_has_a_url_only_while_it_is_attached() -> None:
    """Attaching a station serves its URL, detaching ends its stream and the URL."""
    provider = _make_provider()
    station = provider.stations["kitchen"]
    station.url_path = ""
    station.unregister_route = None
    unregister_route = MagicMock()
    streams = cast("MagicMock", provider.mass).streams
    streams.register_dynamic_route.return_value = unregister_route
    streams.base_url = "http://ma:8097"
    without_url = {entry.key for entry in await station.player.get_config_entries()}
    assert "stream_url_unavailable" in without_url

    await station.player.on_attach(cast("Player", station.player.player))

    streams.register_dynamic_route.assert_called_once_with(
        URL_PATH, provider._handle_stream_request, "*"
    )
    assert station.url_path == URL_PATH
    entries = {entry.key: entry for entry in await station.player.get_config_entries()}
    assert entries["stream_url"].translation_params == [f"http://ma:8097{URL_PATH}"]

    await station.player.play_media(_media("first"))
    await station.player.on_detach()

    unregister_route.assert_called_once()
    assert station.unregister_route is None
    assert station.url_path == ""
    assert station.player.broadcast._source is None
    assert station.player.playback_state == PlaybackState.IDLE


async def test_a_request_for_an_unknown_station_is_not_found() -> None:
    """A request on a path that no attached station has is answered with not found."""
    provider = _make_provider()

    with pytest.raises(web.HTTPNotFound):
        await provider._handle_stream_request(MagicMock(path="/web_broadcast/gone.mp3"))


async def test_a_probe_is_answered_without_tuning_in() -> None:
    """A HEAD request gets the headers of the stream and starts nothing."""
    player = _make_player()

    response = await player.broadcast.serve(MagicMock(method="HEAD"))

    assert response.status == 200
    assert response.headers["Content-Type"] == "audio/mpeg"
    assert not player.broadcast._listeners
    _mass(player).create_task.assert_not_called()


# the player of a station


def test_play_is_offered_only_while_the_station_is_not_playing() -> None:
    """A stopped station with a queue can be started, a playing one can only be stopped."""
    player = _make_player()
    _mass(player).player_queues.get.return_value = MagicMock(items=3)
    player._attr_playback_state = PlaybackState.PLAYING
    while_playing = player.source_list[0].can_play_pause
    player.mark_idle()
    while_idle = player.source_list[0].can_play_pause
    _mass(player).player_queues.get.return_value = MagicMock(items=0)
    with_empty_queue = player.source_list[0].can_play_pause

    assert (while_playing, while_idle, with_empty_queue) == (False, True, False)
    assert not player.source_list[0].can_seek


def test_the_queue_source_carries_the_id_of_the_player() -> None:
    """The station's queue source replaces the one of its player, so it has the player's id."""
    player = _make_player()

    assert player.source_list[0].id == PLAYER_ID
    _mass(player).player_queues.get.assert_called_once_with(QUEUE_ID)


def test_the_queue_has_the_id_of_the_player_on_an_older_server() -> None:
    """Before server 2.12 a queue has no id of its own, so the id of the player is used."""
    player = _make_player()
    assert player.queue_id == QUEUE_ID

    del _mass(player).player_queues.queue_id_for
    assert player.queue_id == PLAYER_ID

    player._player = None
    assert player.queue_id is None


async def test_station_offers_titles_with_or_without_cover_art() -> None:
    """The ICY metadata setting has no off switch and applies without a restart of playback."""
    entries = await _make_player().get_config_entries()

    icy_entry = next(entry for entry in entries if entry.key == CONF_ENABLE_ICY_METADATA)
    assert not icy_entry.hidden
    assert not icy_entry.requires_reload
    assert icy_entry.default_value == "basic"
    assert [option.value for option in icy_entry.options] == ["basic", "full"]


def test_a_station_streams_mp3_only_as_one_continuous_stream() -> None:
    """MP3 is the only playback quality, and the queue is always played as one stream."""
    player = _make_player()

    assert player.playback_quality_codecs == {PlaybackQuality.COMPRESSED: ContentType.MP3}
    assert player.playback_methods == {PlaybackMethod.CONTINUOUS}


@pytest.mark.parametrize(("stored", "expected"), [(None, 192), (128, 128), (999, 192)])
async def test_the_encoder_takes_the_bit_rate_of_the_station_when_it_starts(
    stored: int | None, expected: int
) -> None:
    """The encoder and the headers use the station's bit rate setting, else the default."""
    player = _make_player()
    _mass(player).config.get_base_protocol_config.return_value.get_value.return_value = stored
    player._config = _mass(player).config.get_base_protocol_config.return_value
    encoder_args: dict[str, Any] = {}
    headers_while_encoding: dict[str, str] = {}

    async def encode(**kwargs: Any) -> AsyncGenerator[bytes]:
        encoder_args.update(kwargs)
        headers_while_encoding.update(player.broadcast._response_headers(wants_titles=True))
        await kwargs["audio_input"].aclose()
        empty: list[bytes] = []
        for chunk in empty:
            yield chunk

    with patch("web_broadcast.broadcast.get_ffmpeg_stream", encode):
        await player.broadcast._run_encoder()

    output_args = encoder_args["extra_output_args"]
    assert output_args[output_args.index("-b:a") + 1] == f"{expected}k"
    assert headers_while_encoding["icy-br"] == str(expected)


def test_mark_idle_clears_the_playback_state() -> None:
    """An idle station reports no media and no elapsed time."""
    player = _make_player()
    player._attr_playback_state = PlaybackState.PLAYING
    player._attr_elapsed_time = 30
    player._attr_elapsed_time_last_updated = 1.0

    player.mark_idle()

    assert player.playback_state == PlaybackState.IDLE
    assert player.current_media is None
    assert player.elapsed_time is None
    assert player.elapsed_time_last_updated is None
    cast("MagicMock", player.update_state).assert_called_once()


@pytest.mark.parametrize(
    "media",
    [
        PlayerMedia(uri="spotify_connect://source", media_type=MediaType.AUDIO_SOURCE),
        PlayerMedia(uri="flow://stream", media_type=MediaType.FLOW_STREAM, source_id=QUEUE_ID),
        _media("first", source_id="another_queue"),
    ],
    ids=["audio_source", "no_queue_item", "other_queue"],
)
async def test_play_media_refuses_media_that_is_not_from_the_station_queue(
    media: PlayerMedia,
) -> None:
    """Media from outside the station's queue is refused and leaves the station as it was."""
    provider = MagicMock()
    player = _make_player(provider)

    with pytest.raises(UnsupportedFeaturedException) as raised:
        await player.play_media(media)

    assert raised.value.translation_key == "source_not_supported"
    assert raised.value.translation_owner == provider.translation_owner
    assert raised.value.translation_args == ["Kitchen"]
    assert player.playback_state == PlaybackState.IDLE
    assert player.broadcast._source is None
    cast("MagicMock", player.update_state).assert_not_called()


async def test_play_media_holds_a_queue_item_until_someone_listens() -> None:
    """An item of the station's queue plays at once, but its audio is only read for a listener."""
    player = _make_player()
    media = _media("first")

    await player.play_media(media)

    assert player.playback_state == PlaybackState.PLAYING
    assert player.current_media is media
    assert player.broadcast._source is media
    # the position only runs once the audio flows
    assert player.corrected_elapsed_time is None
    _mass(player).streams.get_stream.assert_not_called()


def test_the_position_starts_when_the_audio_flows_and_only_while_playing() -> None:
    """The elapsed time starts with the audio of a playing station and is left alone otherwise."""
    player = _make_player()
    player.report_playing()
    while_idle = player.elapsed_time

    player._attr_playback_state = PlaybackState.PLAYING
    player.report_playing()

    assert (while_idle, player.elapsed_time) == (None, 0)
    assert player.elapsed_time_last_updated is not None


# the audio the encoder reads


async def test_an_idle_station_sends_silence() -> None:
    """Without a source the encoder reads silence, and no source is fetched."""
    player = _make_player()
    pcm = player.broadcast._pcm_input()

    assert await _read(pcm, 2) == [SILENCE_CHUNK, SILENCE_CHUNK]

    await pcm.aclose()
    _mass(player).streams.get_stream.assert_not_called()


async def test_a_held_item_is_read_from_the_stream_the_server_hands_out() -> None:
    """The audio of an item comes from the server's stream of its media, in the fixed format."""
    player = _make_player()
    media = _media("first")
    _serve_sources(player, {"first": _audio(CHUNKS)})
    await player.play_media(media)
    pcm = player.broadcast._pcm_input()

    assert await _read(pcm, 3) == CHUNKS

    await pcm.aclose()
    _mass(player).streams.get_stream.assert_called_once_with(media, PCM_FORMAT, PROTOCOL_ID)
    assert player.elapsed_time_last_updated is not None


async def test_a_replaced_source_is_not_taken_for_one_that_ended() -> None:
    """A skip replaces the source under the running encoder without the station going idle."""
    player = _make_player()
    _serve_sources(player, {"first": _audio(CHUNKS), "second": _audio(CHUNKS[2:])})
    await player.play_media(_media("first"))
    pcm = player.broadcast._pcm_input()
    assert await _read(pcm, 1) == CHUNKS[:1]

    await player.play_media(_media("second"))

    assert await _read(pcm, 1) == CHUNKS[2:]
    await pcm.aclose()
    assert player.playback_state == PlaybackState.PLAYING


async def test_a_source_that_ended_leaves_the_station_idle_on_silence() -> None:
    """At the end of a source the station reports idle and sends silence."""
    player = _make_player()
    _serve_sources(player, {"first": _audio(CHUNKS[:1])})
    await player.play_media(_media("first"))
    pcm = player.broadcast._pcm_input()

    assert await _read(pcm, 2) == [CHUNKS[0], SILENCE_CHUNK]

    await pcm.aclose()
    assert player.playback_state == PlaybackState.IDLE
    assert player.broadcast._source is None


async def test_a_failing_source_leaves_the_stream_on_silence() -> None:
    """A source that fails ends with the audio it gave, and the listeners hear silence."""
    player = _make_player()
    _serve_sources(player, {"first": _audio(CHUNKS[:1], AudioError("source gone"))})
    await player.play_media(_media("first"))
    pcm = player.broadcast._pcm_input()

    assert await _read(pcm, 2) == [CHUNKS[0], SILENCE_CHUNK]

    await pcm.aclose()
    cast("MagicMock", player.logger).warning.assert_called_once()
    assert player.playback_state == PlaybackState.IDLE


async def test_silence_covers_a_source_that_is_slow_to_start() -> None:
    """While a source has no audio yet the encoder reads silence, then the source."""
    player = _make_player()
    started = asyncio.Event()
    _serve_sources(player, {"first": _audio(CHUNKS[:1], started=started)})
    await player.play_media(_media("first"))
    pcm = player.broadcast._pcm_input()

    assert await _read(pcm, 1) == [SILENCE_CHUNK]
    assert player.elapsed_time_last_updated is None
    started.set()

    assert CHUNKS[0] in await _read(pcm, 2)
    await pcm.aclose()


async def test_a_skip_while_a_source_starts_takes_the_new_source() -> None:
    """A source replaced before it gave any audio is dropped for the new one."""
    player = _make_player()
    _serve_sources(
        player,
        {"first": _audio(CHUNKS[:1], started=asyncio.Event()), "second": _audio(CHUNKS[1:2])},
    )
    await player.play_media(_media("first"))
    pcm = player.broadcast._pcm_input()
    assert await _read(pcm, 1) == [SILENCE_CHUNK]

    await player.play_media(_media("second"))

    assert await _read(pcm, 1) == [CHUNKS[1]]
    await pcm.aclose()


# listener presence


async def test_a_listener_starts_the_encoder_and_leaving_starts_the_grace_period() -> None:
    """The first listener starts the encoder; when the last one leaves the grace period starts."""
    player = _make_player()
    broadcast = player.broadcast
    broadcast.__dict__["_stream_to_listener"] = AsyncMock(return_value=web.StreamResponse())

    await broadcast.serve(MagicMock(method="GET", headers={"Icy-MetaData": "1"}))

    mass = _mass(player)
    mass.create_task.assert_called_once()
    listener = broadcast.__dict__["_stream_to_listener"].await_args.args[1]
    assert listener.wants_titles
    mass.call_later.assert_called_once_with(
        LISTENER_GRACE_PERIOD,
        broadcast._on_grace_period_over,
        task_id=f"web_broadcast_grace_{PROTOCOL_ID}",
    )
    assert not broadcast._listeners


async def test_a_station_without_listeners_pauses_after_the_grace_period() -> None:
    """A playing station that nobody listens to pauses, stops reading and stops its encoder."""
    player = _make_player()
    await player.play_media(_media("first"))
    player.report_playing()

    player.broadcast._on_grace_period_over()

    assert player.playback_state == PlaybackState.PAUSED
    assert player.elapsed_time is not None
    assert player.broadcast._source is None
    assert player.broadcast._paused_without_listener
    assert player.broadcast._encoder_stop_requested


async def test_a_listener_back_within_the_grace_period_keeps_the_station_playing() -> None:
    """A station whose listener came back before the grace period ended plays on."""
    player = _make_player()
    await player.play_media(_media("first"))
    player.broadcast._listeners.add(Listener(queue=asyncio.Queue(), wants_titles=False))

    player.broadcast._on_grace_period_over()

    assert player.playback_state == PlaybackState.PLAYING
    assert player.broadcast._source is not None
    assert not player.broadcast._encoder_stop_requested


async def test_an_idle_station_without_listeners_only_stops_its_encoder() -> None:
    """A station that plays nothing does not pause when nobody listens."""
    player = _make_player()

    player.broadcast._on_grace_period_over()

    assert player.playback_state == PlaybackState.IDLE
    assert not player.broadcast._paused_without_listener
    assert player.broadcast._encoder_stop_requested


async def test_the_first_listener_resumes_a_station_that_paused_without_one() -> None:
    """A station that paused because nobody listened plays on when someone tunes in."""
    player = _make_player()
    await player.play_media(_media("first"))
    player.broadcast._on_grace_period_over()

    player.broadcast._on_first_listener()

    _mass(player).player_queues.resume.assert_called_once_with(QUEUE_ID)
    assert not player.broadcast._paused_without_listener


async def test_a_stop_by_the_user_stays_a_stop() -> None:
    """A station stopped while it played sends silence to the next listener."""
    player = _make_player()
    await player.play_media(_media("first"))

    await player.stop()
    player.broadcast._on_first_listener()

    assert player.playback_state == PlaybackState.IDLE
    assert player.broadcast._source is None
    _mass(player).player_queues.resume.assert_not_called()


async def test_a_station_stopped_at_the_pause_timeout_still_resumes_for_a_listener() -> None:
    """The queue's stop of a long pause does not turn a pause without a listener into a stop."""
    player = _make_player()
    await player.play_media(_media("first"))
    player.broadcast._on_grace_period_over()

    await player.stop()
    player.broadcast._on_first_listener()

    assert player.playback_state == PlaybackState.IDLE
    _mass(player).player_queues.resume.assert_called_once_with(QUEUE_ID)


async def test_play_on_a_station_paused_without_a_listener_resumes_the_queue() -> None:
    """Play resumes the queue at once, whose next media waits for a listener to tune in."""
    player = _make_player()
    await player.play_media(_media("first"))
    player.broadcast._on_grace_period_over()

    await player.play()

    assert player.playback_state == PlaybackState.PLAYING
    _mass(player).player_queues.resume.assert_called_once_with(QUEUE_ID)
    assert not player.broadcast._paused_without_listener


async def test_a_closing_station_refuses_listeners_and_starts_no_encoder() -> None:
    """A listener that tunes in while its station closes is refused, and no encoder outlives it."""
    player = _make_player()
    broadcast = player.broadcast
    create_task = _mass(player).create_task
    create_task.side_effect = lambda coroutine, **_: asyncio.ensure_future(coroutine)
    encoder_may_end = asyncio.Event()

    async def encode(**_: Any) -> AsyncGenerator[bytes]:
        await encoder_may_end.wait()
        # a listener that got in just before the station started closing
        broadcast._listeners.add(Listener(queue=asyncio.Queue(), wants_titles=False))
        empty: list[bytes] = []
        for chunk in empty:
            yield chunk

    with patch("web_broadcast.broadcast.get_ffmpeg_stream", encode):
        broadcast._start_encoder()
        closing = asyncio.ensure_future(broadcast.close())
        await asyncio.sleep(0)
        with pytest.raises(web.HTTPServiceUnavailable):
            await broadcast.serve(MagicMock(method="GET", headers={}))
        encoder_may_end.set()
        await closing

    assert create_task.call_count == 1
    assert broadcast._encoder_task is None


async def test_an_encoder_that_ends_in_a_source_pauses_the_station() -> None:
    """A source the encoder read in part pauses the station, for the next listener to resume."""
    player = _make_player()
    _serve_sources(player, {"first": _audio(CHUNKS)})
    await player.play_media(_media("first"))

    async def encode(audio_input: AsyncGenerator[bytes], **_: Any) -> AsyncGenerator[bytes]:
        # the grace period ended while the encoder had just started reading the source
        player.broadcast._encoder_stop_requested = True
        async with aclosing(audio_input):
            yield await anext(audio_input)

    with patch("web_broadcast.broadcast.get_ffmpeg_stream", encode):
        await player.broadcast._run_encoder()

    assert player.playback_state == PlaybackState.PAUSED
    assert player.broadcast._source is None
    assert player.broadcast._paused_without_listener


# the fan-out to listeners and the ICY framing per listener


def test_a_slow_listener_loses_its_oldest_audio_but_stays_connected() -> None:
    """A listener whose backlog is full skips its oldest chunk instead of holding up the others."""
    broadcast = _make_player().broadcast
    keeping_up = Listener(queue=asyncio.Queue(maxsize=2), wants_titles=False)
    falling_behind = Listener(queue=asyncio.Queue(maxsize=2), wants_titles=False)
    falling_behind.queue.put_nowait(CHUNKS[0])
    falling_behind.queue.put_nowait(CHUNKS[1])
    broadcast._listeners = {keeping_up, falling_behind}

    broadcast._fan_out(CHUNKS[2])

    assert broadcast._listeners == {keeping_up, falling_behind}
    assert keeping_up.queue.get_nowait() == CHUNKS[2]
    assert [falling_behind.queue.get_nowait() for _ in range(2)] == CHUNKS[1:]


def test_listeners_are_told_the_title_of_what_plays() -> None:
    """The title is what the stream shows now, else the name of the item, else a fallback."""
    queue = MagicMock()
    queue.current_item.name = "Item name"
    audio_analysis = MagicMock()
    shown = audio_analysis.shown_stream_metadata
    shown.return_value = MagicMock(artist="Artist", title="Now on air")
    assert icy_title_for_queue(queue, audio_analysis) == "Artist - Now on air"
    shown.assert_called_once_with(queue.current_item.streamdetails)

    shown.return_value = MagicMock(artist=None, title="Now on air")
    assert icy_title_for_queue(queue, audio_analysis) == "Now on air"

    shown.return_value = None
    assert icy_title_for_queue(queue, audio_analysis) == "Item name"

    queue.current_item = None
    assert icy_title_for_queue(queue, audio_analysis) == "Music Assistant"


def test_a_title_becomes_one_length_prefixed_metadata_block() -> None:
    """A title is framed in blocks of 16 bytes, its length byte counting them, at most 255."""
    assert format_icy_metadata_frame("T") == METADATA

    frame = format_icy_metadata_frame("x" * 5000)
    assert frame[0] == 255
    assert len(frame) == 1 + 255 * 16
    assert frame.endswith(b"';")


def test_the_artwork_follows_the_title_in_the_metadata_block() -> None:
    """The artwork is sent whole after the title, which is shortened to make room for it."""
    payload = b"StreamTitle='T';StreamUrl='http://ma/1';"
    frame = format_icy_metadata_frame("T", "http://ma/1")
    assert frame == b"\x03" + payload.ljust(48, b"\x00")

    assert b"StreamTitle='T';StreamUrl='';" in format_icy_metadata_frame("T", "")

    frame = format_icy_metadata_frame("x" * 5000, "http://ma/1")
    assert len(frame) == 1 + 255 * 16
    assert frame.endswith(b"x';StreamUrl='http://ma/1';")


def test_a_title_cannot_add_fields_to_the_metadata_block() -> None:
    """A title that holds the end of a field stays one title, a plain apostrophe is kept."""
    frame = format_icy_metadata_frame("a';StreamUrl='http://x/y.jpg", "http://ma/1.jpg")

    payload = frame[1:].rstrip(b"\x00").decode()
    assert payload == (
        "StreamTitle='a\N{RIGHT SINGLE QUOTATION MARK};StreamUrl='http://x/y.jpg';"
        "StreamUrl='http://ma/1.jpg';"
    )
    assert b"StreamTitle='Don't';" in format_icy_metadata_frame("Don't")


def test_the_artwork_is_what_the_stream_shows_else_the_image_of_the_item() -> None:
    """The artwork URL ends in .jpg and is of the song on air, else of the item."""
    queue = MagicMock()
    queue.current_item.image = MagicMock(provider="tidal", path="cover")
    audio_analysis = MagicMock()
    metadata = MagicMock()
    metadata.compute_image_id.side_effect = lambda provider, path: f"{provider}-{path}"
    shown = audio_analysis.shown_stream_metadata

    def url() -> str:
        return artwork_url_for_queue(queue, audio_analysis, metadata, "http://ma")

    shown.return_value = MagicMock(image_url="song")
    assert url() == "http://ma/web_broadcast/artwork/builtin-song.jpg"

    shown.return_value = MagicMock(image_url=None)
    assert url() == "http://ma/web_broadcast/artwork/tidal-cover.jpg"

    queue.current_item.image = None
    assert url() == ""
    queue.current_item = None
    assert url() == ""


@pytest.mark.parametrize("stored", [None, "disabled", "basic", "full"])
def test_artwork_is_only_sent_when_switched_on(stored: str | None) -> None:
    """The metadata has no artwork by default; switched on, silence clears the last one."""
    player = _make_player()
    player._config = MagicMock()
    player._config.get_value.side_effect = lambda _key, default=None: (
        default if stored is None else stored
    )
    is_on = stored == "full"
    broadcast = player.broadcast
    assert broadcast._current_artwork_url() == ("" if is_on else None)

    broadcast.play(_media("a"))
    url = broadcast._current_artwork_url()
    assert url.endswith(".jpg") if url is not None else not is_on


def test_switching_artwork_off_clears_it_for_those_who_have_it() -> None:
    """A listener that got cover art is told once to clear it, a new one gets the title alone."""
    player = _make_player()
    player._config = MagicMock()
    broadcast = player.broadcast
    broadcast.play(_media("a"))
    listener = Listener(queue=asyncio.Queue(), wants_titles=True)

    player._config.get_value.return_value = "full"
    broadcast._update_metadata()
    assert b".jpg';" in broadcast._next_metadata_frame(listener)

    player._config.get_value.return_value = "basic"
    broadcast._update_metadata()
    assert b"StreamUrl='';" in broadcast._next_metadata_frame(listener)
    assert broadcast._next_metadata_frame(listener) == b"\x00"

    new_listener = Listener(queue=asyncio.Queue(), wants_titles=True)
    frame = broadcast._next_metadata_frame(new_listener)
    assert b"StreamTitle=" in frame
    assert b"StreamUrl" not in frame

    # the next title of the first listener has no URL either
    broadcast.stop()
    broadcast._update_metadata()
    frame = broadcast._next_metadata_frame(listener)
    assert b"StreamTitle='Kitchen';" in frame
    assert b"StreamUrl" not in frame


async def _listen(
    request_line: str,
    *,
    chunks: list[bytes] | None = None,
    want_icy: bool = True,
    player_name: str = "Kitchen",
) -> tuple[dict[str, str], bytes]:
    """
    Tune in like a radio that reads the raw response, returning its headers and body.

    :param request_line: The first line of the radio's HTTP request.
    :param chunks: The audio the station sends, three full chunks by default.
    :param want_icy: Whether the radio asks for the titles of what plays.
    :param player_name: The name of the station's player.
    """
    player = _make_player()
    cast("MagicMock", player.player).name = player_name
    broadcast = player.broadcast
    broadcast._current_metadata = METADATA
    listener = Listener(queue=asyncio.Queue(), wants_titles=want_icy)
    for chunk in (*(chunks or CHUNKS), None):
        listener.queue.put_nowait(chunk)

    async def handler(request: web.Request) -> web.StreamResponse:
        with patch("web_broadcast.broadcast.ICY_METADATA_INTERVAL", CHUNK_SIZE):
            return await broadcast._stream_to_listener(request, listener)

    app = web.Application()
    app.router.add_get(URL_PATH, handler)
    server = TestServer(app)
    await server.start_server()
    try:
        reader, writer = await asyncio.open_connection(server.host, server.port)
        try:
            icy_header = "Icy-MetaData: 1\r\n" if want_icy else ""
            writer.write(f"{request_line}\r\nHost: radio\r\n{icy_header}\r\n".encode())
            await writer.drain()
            raw = await asyncio.wait_for(reader.read(-1), timeout=5)
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        await server.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    headers: dict[str, str] = {}
    for line in head.decode().split("\r\n")[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return headers, body


def _dechunk(body: bytes) -> bytes:
    """Return the payload of a chunked transfer encoded body."""
    payload = b""
    while body:
        size, _, body = body.partition(b"\r\n")
        length = int(size, 16)
        payload += body[:length]
        body = body[length + 2 :]
    return payload


def _expected_body() -> bytes:
    """Return the audio with the title after the first chunk and no change after the others."""
    return CHUNKS[0] + METADATA + CHUNKS[1] + b"\x00" + CHUNKS[2] + b"\x00"


async def test_http_10_listener_gets_a_plain_stream() -> None:
    """An HTTP/1.0 radio gets the bare audio and titles, without chunk framing."""
    headers, body = await _listen(f"GET {URL_PATH} HTTP/1.0")

    assert "transfer-encoding" not in headers
    assert headers["icy-metaint"] == str(CHUNK_SIZE)
    assert body == _expected_body()


async def test_listener_is_told_the_name_of_the_player() -> None:
    """The station announces itself under the name its player has in Music Assistant."""
    headers, _ = await _listen(f"GET {URL_PATH} HTTP/1.0", player_name="Garden radio")

    assert headers["icy-name"] == "Garden radio"


async def test_listener_that_asks_for_no_titles_gets_the_audio_alone() -> None:
    """A radio that does not ask for titles gets the bare audio, with no interval announced."""
    headers, body = await _listen(f"GET {URL_PATH} HTTP/1.0", want_icy=False)

    assert "icy-metaint" not in headers
    assert "icy-br" not in headers
    assert headers["icy-name"] == "Kitchen"
    assert body == b"".join(CHUNKS)


async def test_metadata_stays_in_step_after_a_short_chunk() -> None:
    """A short chunk is sent whole, and titles still come every interval."""
    short = CHUNKS[1][:24]

    _, body = await _listen(
        f"GET {URL_PATH} HTTP/1.0", chunks=[CHUNKS[0], short, CHUNKS[2], CHUNKS[2]]
    )

    assert body == (
        CHUNKS[0]
        + METADATA
        + short
        + CHUNKS[2][:40]
        + b"\x00"
        + CHUNKS[2][40:]
        + CHUNKS[2][:40]
        + b"\x00"
        + CHUNKS[2][40:]
    )


async def test_http_11_listener_gets_chunked() -> None:
    """An HTTP/1.1 listener gets chunked transfer encoding."""
    headers, body = await _listen(f"GET {URL_PATH} HTTP/1.1")

    assert headers["transfer-encoding"] == "chunked"
    assert _dechunk(body) == _expected_body()
