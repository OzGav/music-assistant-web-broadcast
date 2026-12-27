"""The Web Broadcast player provider: its stations and their URLs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from aiohttp import web
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from music_assistant.models.player_provider import PlayerProvider

from .constants import (
    ARTWORK_EXTENSION,
    ARTWORK_PATH_PREFIX,
    ARTWORK_SIZE,
    CONF_STATION_URL_LABEL,
    CONF_STATIONS,
    OUTPUT_FORMAT,
    PLAYER_ID_PREFIX,
    URL_PATH_PREFIX,
)
from .helpers import slugify_station_name
from .player import WebBroadcastPlayer

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant


@dataclass
class Station:
    """A configured station and, while its player is attached, the URL it is served on."""

    slug: str
    player: WebBroadcastPlayer
    url_path: str = ""
    unregister_route: Callable[[], None] | None = None


class WebBroadcastProvider(PlayerProvider):
    """Player provider that serves each configured station as a stream on a fixed URL."""

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature] | None = None,
    ) -> None:
        """
        Initialize the provider.

        :param mass: The Music Assistant server.
        :param manifest: The manifest of the provider.
        :param config: The config of this provider instance.
        :param supported_features: The features of the provider.
        """
        super().__init__(mass, manifest, config, supported_features)
        self.stations: dict[str, Station] = {}
        self._unregister_artwork_route: Callable[[], None] | None = None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the config entries of the provider: its list of stations and their URLs."""
        return (
            ConfigEntry(
                key=CONF_STATIONS,
                type=ConfigEntryType.STRING,
                default_value=[],
                required=False,
                multi_value=True,
            ),
            *(
                ConfigEntry(
                    key=f"{CONF_STATION_URL_LABEL}_{slug}",
                    type=ConfigEntryType.LABEL,
                    translation_key=CONF_STATION_URL_LABEL,
                    translation_params=[
                        name,
                        f"{self.mass.streams.base_url}{self._station_url_path(slug)}",
                    ],
                )
                for slug, name in self._configured_stations().items()
            ),
        )

    async def loaded_in_mass(self) -> None:
        """Serve the cover art and bring the stored stations in order once loaded."""
        self._unregister_artwork_route = self.mass.streams.register_dynamic_route(
            f"{ARTWORK_PATH_PREFIX}*", self._handle_artwork_request
        )
        await self._sync_stations()

    @override
    async def update_config(self, config: ProviderConfig, changed_keys: set[str]) -> None:
        """
        Add and remove stations in place when only the list of stations changed.

        :param config: The updated config of the provider.
        :param changed_keys: The keys of the config that changed.
        """
        if not changed_keys or changed_keys - {f"values/{CONF_STATIONS}"}:
            await super().update_config(config, changed_keys)
            return
        # Skips the reload, so the listeners of the other stations stay tuned in.
        self.config = config
        await self._sync_stations()
        await self.discover_players()

    async def discover_players(self) -> None:
        """Register the player of every configured station that is not attached."""
        for slug, name in self._configured_stations().items():
            protocol_id = f"{PLAYER_ID_PREFIX}{slug}"
            if self.get_protocol(protocol_id):
                continue
            if (station := self.stations.get(slug)) is None:
                station = Station(
                    slug=slug,
                    player=WebBroadcastPlayer(
                        provider=self,
                        protocol_id=protocol_id,
                        station_slug=slug,
                        display_name=name,
                    ),
                )
                self.stations[slug] = station
            await self.mass.players.register(station.player)

    async def on_protocol_removed(self, protocol_id: str) -> None:
        """
        Take the station of a removed player out of the stations config.

        :param protocol_id: The protocol id of the removed station.
        """
        slug = protocol_id.removeprefix(PLAYER_ID_PREFIX)
        self.stations.pop(slug, None)
        raw_names = self._raw_station_names()
        new_names = [name for name in raw_names if slugify_station_name(name) != slug]
        if new_names != raw_names:
            self._update_config_value(CONF_STATIONS, new_names)

    @override
    async def unload(self, is_removed: bool = False) -> None:
        """
        Stop every station.

        :param is_removed: Whether the provider instance is being removed.
        """
        for slug in list(self.stations):
            await self.close_station(slug)
        self.stations.clear()
        if self._unregister_artwork_route is not None:
            self._unregister_artwork_route()
            self._unregister_artwork_route = None

    def open_station(self, slug: str) -> None:
        """
        Start serving a station on its URL.

        :param slug: The slug of the station.
        """
        station = self.stations.get(slug)
        if station is None or station.unregister_route is not None:
            return
        station.url_path = self._station_url_path(slug)
        station.unregister_route = self.mass.streams.register_dynamic_route(
            station.url_path, self._handle_stream_request, "*"
        )
        station.player.set_stream_url(f"{self.mass.streams.base_url}{station.url_path}")

    async def close_station(self, slug: str) -> None:
        """
        End the stream of a station and stop serving its URL.

        :param slug: The slug of the station.
        """
        station = self.stations.get(slug)
        if station is None:
            return
        await station.player.broadcast.close()
        if station.unregister_route is None:
            return
        station.unregister_route()
        station.unregister_route = None
        station.url_path = ""
        station.player.set_stream_url(None)

    async def _handle_stream_request(self, request: web.Request) -> web.StreamResponse:
        """Answer a request for the stream of the station on the requested URL."""
        for station in self.stations.values():
            if station.url_path == request.path:
                return await station.player.broadcast.serve(request)
        raise web.HTTPNotFound(reason=f"Unknown web broadcast station: {request.path}")

    async def _handle_artwork_request(self, request: web.Request) -> web.Response:
        """Answer a request for cover art with a small JPEG from the server's image proxy."""
        name = request.path.removeprefix(ARTWORK_PATH_PREFIX)
        image_id = name.removesuffix(ARTWORK_EXTENSION)
        if image_id == name or not image_id.isalnum():
            raise web.HTTPNotFound(reason=f"Unknown cover art: {request.path}")
        response = await self.mass.metadata.handle_imageproxy(
            request.clone(rel_url=f"/imageproxy/{image_id}?size={ARTWORK_SIZE}&fmt=jpeg")
        )
        # Tells a device that never asks for the cover art from one that cannot show it.
        self.logger.debug(
            "Cover art requested by %s (%r): status %s, %s",
            request.remote,
            request.headers.get("User-Agent", ""),
            response.status,
            response.content_type,
        )
        if response.status == 200 and response.content_type != "image/jpeg":
            # The image proxy passes an SVG on as it is, which a radio cannot show.
            raise web.HTTPNotFound(reason="The cover art is not available as JPEG")
        return response

    def _station_url_path(self, slug: str) -> str:
        """Return the path a station is served on."""
        return f"{URL_PATH_PREFIX}{slug}.{OUTPUT_FORMAT.output_format_str}"

    async def _sync_stations(self) -> None:
        """Rename stations sharing a URL, warn about names without one, forget removed ones."""
        self._rename_stations_sharing_a_url()
        for name in self._raw_station_names():
            if not slugify_station_name(name):
                self.logger.warning("Ignoring station %r: its name has no letters or digits", name)
        configured = {f"{PLAYER_ID_PREFIX}{slug}" for slug in self._configured_stations()}
        for protocol_id in self.mass.config.get_protocol_ids_of_provider(self.instance_id):
            if protocol_id not in configured:
                await self.mass.players.remove_protocol(protocol_id)
                self.stations.pop(protocol_id.removeprefix(PLAYER_ID_PREFIX), None)

    def _raw_station_names(self) -> list[str]:
        """Return the station names of the provider config."""
        value = self.config.get_value(CONF_STATIONS)
        if not isinstance(value, list):
            return []
        return [str(name) for name in value if str(name).strip()]

    def _configured_stations(self) -> dict[str, str]:
        """Return the name of each configured station by its slug."""
        return {
            slug: name for name in self._raw_station_names() if (slug := slugify_station_name(name))
        }

    def _rename_stations_sharing_a_url(self) -> None:
        """Give a station whose name yields the URL of an earlier one a numbered name."""
        raw_names = self._raw_station_names()
        names: list[str] = []
        taken: set[str] = set()
        for raw_name in raw_names:
            name, number = raw_name, 1
            while (slug := slugify_station_name(name)) in taken:
                number += 1
                name = f"{raw_name} ({number})"
            if slug:
                taken.add(slug)
            names.append(name)
        if names != raw_names:
            # Stored, so the name in the settings, the player and the URL all agree.
            self._update_config_value(CONF_STATIONS, names)
