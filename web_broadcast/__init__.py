"""
Web Broadcast player provider for Music Assistant.

Each configured station is a player with its own queue, served as an MP3 stream on a fixed
URL. Any device that plays a stream URL tunes in. The stream never closes: it carries silence
while nothing plays, and audio is only read from a source while someone listens.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import WebBroadcastProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES: set[ProviderFeature] = set()


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize the provider for one settings entry."""
    return WebBroadcastProvider(mass, manifest, config, SUPPORTED_FEATURES)
