"""Tests of the provider, loaded by a real server."""

import asyncio
import importlib
import logging
import re
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from music_assistant_models.enums import EventType, ImageType, PlaybackState, ProviderTier
from music_assistant_models.media_items import MediaItemImage

from music_assistant.constants import PlaybackMethod, PlaybackQuality
from music_assistant.mass import MusicAssistant
from music_assistant.models.player_protocol import PlayerProtocol
from tests import DOMAIN

PROTOCOL_ID = "web_broadcast_kitchen"
# An MPEG audio frame starts with 11 set bits.
MP3_FRAME_SYNC = b"\xff"


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_a_configured_station_becomes_an_mp3_only_continuous_player(
    mass: MusicAssistant,
) -> None:
    """A station is an available player that only streams MP3 as one continuous stream."""
    await _add_station(mass)

    protocol = mass.players.get_protocol(PROTOCOL_ID)
    assert protocol is not None
    assert protocol.available
    assert protocol.playback_quality_codecs.keys() == {PlaybackQuality.COMPRESSED}
    assert protocol.playback_methods == {PlaybackMethod.CONTINUOUS}
    assert protocol.flow_mode


async def test_a_station_offers_no_live_source_quality_setting(mass: MusicAssistant) -> None:
    """A station plays no live sources, so it has no playback quality setting for them."""
    await _add_station(mass)
    protocol = mass.players.get_protocol(PROTOCOL_ID)
    assert protocol is not None
    assert protocol.player is not None

    entries = await mass.config.get_player_config_entries(protocol.player.player_id)

    assert not any(entry.key.endswith("live_source_playback_quality") for entry in entries)


async def test_the_provider_settings_list_the_url_of_each_station(mass: MusicAssistant) -> None:
    """The settings of the provider show each station with the URL it is served on."""
    url = await _add_station(mass)
    provider = mass.get_provider(DOMAIN)
    assert provider is not None

    entries = await mass.config.get_provider_config_entries(provider.instance_id)

    station_url = next(entry for entry in entries if entry.key == "station_url_kitchen")
    assert station_url.translation_params == ["Kitchen", url]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_a_listener_of_an_idle_station_hears_silence(mass: MusicAssistant) -> None:
    """A station that plays nothing answers a probe and streams MP3 silence that keeps going."""
    url = await _add_station(mass)

    async with aiohttp.ClientSession() as session:
        async with session.head(url) as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "audio/mpeg"
        async with session.get(url, headers={"Icy-MetaData": "1"}) as response:
            assert response.status == 200
            assert response.headers["icy-metaint"] == "16384"
            audio = await asyncio.wait_for(response.content.readexactly(32_000), timeout=20)

    assert audio.startswith(MP3_FRAME_SYNC)
    protocol = mass.players.get_protocol(PROTOCOL_ID)
    assert protocol is not None
    assert protocol.playback_state == PlaybackState.IDLE


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_editing_the_stations_keeps_the_listeners_of_the_others(mass: MusicAssistant) -> None:
    """Adding and removing a station leaves the listeners of the other stations tuned in."""
    url = await _add_station(mass)
    provider = mass.get_provider(DOMAIN)
    assert provider is not None
    kitchen = mass.players.get_protocol(PROTOCOL_ID)
    assert kitchen is not None
    garden_id = "web_broadcast_garden"

    async with aiohttp.ClientSession() as session, session.get(url) as response:
        await asyncio.wait_for(response.content.readexactly(16_384), timeout=20)

        await _save_stations(
            mass, provider.instance_id, ["Kitchen", "Garden"], EventType.PLAYER_ADDED
        )
        assert mass.players.get_protocol(garden_id) is not None
        await asyncio.wait_for(response.content.readexactly(16_384), timeout=5)

        await _save_stations(mass, provider.instance_id, ["Kitchen"], EventType.PLAYER_REMOVED)
        assert mass.players.get_protocol(garden_id) is None
        await asyncio.wait_for(response.content.readexactly(16_384), timeout=5)

        # the listener is still tuned in to the same station, not to one a reload made anew
        assert mass.players.get_protocol(PROTOCOL_ID) is kitchen
        # the server loads the provider as a package of its own, so the class is not importable
        assert len(cast("Any", kitchen).broadcast._listeners) == 1


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_a_station_plays_for_its_listeners_only(
    mass: MusicAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    A station starts on its first listener, pauses without one and resumes on the next.

    A stop by the user stays a stop when someone tunes in again.
    """
    url = await _add_station(mass)
    protocol = mass.players.get_protocol(PROTOCOL_ID)
    assert isinstance(protocol, PlayerProtocol)
    assert protocol.player is not None
    queue_id = protocol.player.player_id
    # the server loads the provider as a package of its own
    package = type(protocol).__module__.rpartition(".")[0]
    broadcast_module = importlib.import_module(f"{package}.broadcast")
    monkeypatch.setattr(broadcast_module, "LISTENER_GRACE_PERIOD", 0.5)

    states: list[PlaybackState] = []
    async with _tone_server(tmp_path) as tone_url:
        await mass.player_queues.play_media(queue_id, tone_url)
        # the position only runs once someone listens
        assert protocol.corrected_elapsed_time is None

        await _listen(url, seconds=2)
        states.append(protocol.playback_state)
        await asyncio.sleep(1.5)
        states.append(protocol.playback_state)
        paused_at = protocol.corrected_elapsed_time or 0

        await _listen(url, seconds=2)
        states.append(protocol.playback_state)
        queue = mass.player_queues.get(queue_id)
        assert queue is not None
        resumed_at = queue.elapsed_time

        await mass.player_queues.stop(queue_id)
        await _listen(url, seconds=1)
        states.append(protocol.playback_state)

    assert states == [
        PlaybackState.PLAYING,
        PlaybackState.PAUSED,
        PlaybackState.PLAYING,
        PlaybackState.IDLE,
    ]
    assert paused_at > 1
    assert resumed_at > paused_at


async def test_cover_art_is_served_as_jpeg_under_a_jpg_url(
    mass: MusicAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """The server's image proxy answers the cover art URLs, other names are not found."""
    await _add_station(mass)
    provider = mass.get_provider(DOMAIN)
    assert provider is not None
    caplog.set_level(logging.DEBUG, logger=provider.logger.name)
    base_url = f"{mass.streams.base_url}/web_broadcast/artwork/"
    image_id = mass.metadata.compute_image_id("builtin", "logo.png")
    # the image proxy cannot turn an SVG into a JPEG
    svg_id = mass.metadata.compute_image_id("builtin", "genres/punk.svg")

    async with aiohttp.ClientSession() as session:
        async with session.get(f"{base_url}{image_id}.jpg") as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "image/jpeg"
            assert (await response.read()).startswith(b"\xff\xd8")
        assert "Cover art requested by 127.0.0.1" in caplog.text
        for name in (image_id, f"{image_id}.png", f"{'0' * 64}.jpg", f"{svg_id}.jpg", ".jpg"):
            async with session.get(f"{base_url}{name}") as response:
                assert response.status == 404, name


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_a_listener_can_load_the_cover_art_it_is_told(
    mass: MusicAssistant, tmp_path: Path
) -> None:
    """With cover art switched on, the stream names a URL that serves the image."""
    url = await _add_station(mass)
    protocol = mass.players.get_protocol(PROTOCOL_ID)
    assert protocol is not None
    assert protocol.player is not None
    queue_id = protocol.player.player_id
    entries = await mass.config.get_player_config_entries(queue_id)
    key = next(entry.key for entry in entries if entry.key.endswith("enable_icy_metadata"))
    await mass.config.save_player_config(queue_id, {key: "full"})

    async with _tone_server(tmp_path) as tone_url, aiohttp.ClientSession() as session:
        await mass.player_queues.play_media(queue_id, tone_url)
        queue = mass.player_queues.get(queue_id)
        assert queue is not None
        assert queue.current_item is not None
        queue.current_item.image = MediaItemImage(
            type=ImageType.THUMB, path="logo.png", provider="builtin"
        )
        async with session.get(url, headers={"Icy-MetaData": "1"}) as response:
            received = b""
            while not (found := re.search(rb"StreamUrl='(http[^']+\.jpg)';", received)):
                received += await asyncio.wait_for(response.content.read(16_384), timeout=10)
                assert len(received) < 500_000
        async with session.get(found.group(1).decode()) as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "image/jpeg"


async def _add_station(mass: MusicAssistant) -> str:
    """Add the provider with the station Kitchen and return the URL of the station."""
    player_added = asyncio.Event()
    unsubscribe = mass.subscribe(lambda _: player_added.set(), EventType.PLAYER_ADDED)
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    await mass.config.save_provider_config(
        DOMAIN, {"stations": ["Kitchen"]}, instance_id=step.result["instance_id"]
    )
    try:
        await asyncio.wait_for(player_added.wait(), timeout=10)
    finally:
        unsubscribe()
    protocol = mass.players.get_protocol(PROTOCOL_ID)
    assert protocol is not None
    assert protocol.player is not None
    return f"{mass.streams.base_url}/web_broadcast/kitchen.mp3"


async def _save_stations(
    mass: MusicAssistant, instance_id: str, stations: list[str], event: EventType
) -> None:
    """Save the list of stations and wait for the player event the change causes."""
    happened = asyncio.Event()
    unsubscribe = mass.subscribe(lambda _: happened.set(), event)
    try:
        await mass.config.save_provider_config(
            DOMAIN, {"stations": stations}, instance_id=instance_id
        )
        await asyncio.wait_for(happened.wait(), timeout=10)
    finally:
        unsubscribe()


async def _listen(url: str, seconds: float) -> None:
    """Tune in to a station for the given time."""
    loop = asyncio.get_running_loop()
    async with aiohttp.ClientSession() as session, session.get(url) as response:
        started = loop.time()
        while loop.time() - started < seconds:
            assert await asyncio.wait_for(response.content.read(16_384), timeout=5)


@asynccontextmanager
async def _tone_server(tmp_path: Path) -> AsyncIterator[str]:
    """Serve a tone of 20 seconds over HTTP and yield its URL."""
    tone = tmp_path / "tone.mp3"
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=20", str(tone)
    )
    assert await process.wait() == 0
    app = web.Application()

    async def serve_tone(_: web.Request) -> web.FileResponse:
        return web.FileResponse(tone)

    app.router.add_get("/tone.mp3", serve_tone)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}/tone.mp3"
    finally:
        await server.close()
