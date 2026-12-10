"""Amane film source for the Blender Foundation's Sintel acceptance sample."""

from amane.plugin import (
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    SourceCapability,
    SourceDescriptor,
)


POSTER_URL = "http://127.0.0.1:18653/avbd-sintel-poster.jpg"
PUBLISHER_URL = "https://durian.blender.org/about/"


class SintelSource(FilmSourceProvider):
    async def fetch(self, query, options=None):
        if query.number.strip().upper() != "SINTEL":
            return None

        return MediaMetadata(
            number="SINTEL",
            title="Sintel",
            studio="Blender Institute",
            publisher="Blender Foundation",
            release="2010-09-27",
            runtime=15,
            directors=["Colin Levy"],
            tags=["Animation", "Short"],
            plot="A young traveler searches for the dragon she once rescued.",
            poster_urls=[POSTER_URL],
            source_url=PUBLISHER_URL,
        )


class Plugin(FilmSourcePlugin):
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(
            id="avbd.sintel-local",
            name="AVBD Sintel local reference",
            version="1.0.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"western"}),
        )

    def build(self, context, config):
        return SintelSource()
