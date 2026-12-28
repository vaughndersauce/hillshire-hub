"""Finding titles. Clients name a title by type and provider ID, never by an Emby item ID."""

from typing import Any

from .emby import Emby

PROVIDERS = {"tmdb": "Tmdb", "tvdb": "Tvdb", "imdb": "Imdb"}
ORDER = {"movie": ("tmdb", "imdb", "tvdb"), "show": ("tvdb", "tmdb", "imdb")}
KIND = {"movie": "Movie", "show": "Series"}


class TitleError(Exception):
    """The title cannot be used. The code says why."""

    def __init__(self, code: str) -> None:
        """Keep the reason."""
        super().__init__(code)
        self.code = code


def provider_ids(item: dict[str, Any]) -> dict[str, str]:
    """Return an item's external IDs with lower-case names."""
    return {k.lower(): str(v) for k, v in (item.get("ProviderIds") or {}).items() if v}


def reference(item: dict[str, Any]) -> dict[str, str] | None:
    """Return how a client should name this movie or show."""
    kind = {v: k for k, v in KIND.items()}.get(item.get("Type"))
    ids = provider_ids(item)
    for name in ORDER.get(kind, ()):
        if ids.get(name):
            return {"type": kind, "provider": name, "id": ids[name]}
    return None


async def resolve(emby: Emby, user: str, kind: str, provider: str, ident: str) -> dict[str, Any]:
    """Find exactly one movie or show by its provider ID."""
    found = await emby.items(user, IncludeItemTypes=KIND[kind], AnyProviderIdEquals=f"{provider}.{ident}", Limit=20)
    # The server's filter is a hint. Check every answer against the exact type and ID.
    exact = {i["Id"]: i for i in found if i.get("Type") == KIND[kind] and provider_ids(i).get(provider) == ident}
    if not exact:
        raise TitleError("missing")
    if len(exact) > 1:
        raise TitleError("ambiguous")
    return next(iter(exact.values()))


async def resolve_episode(emby: Emby, user: str, series: dict[str, Any], season: int, episode: int) -> dict[str, Any]:
    """Find exactly one real episode of a show."""
    match = [
        e for e in await emby.episodes(user, series["Id"], season)
        if e.get("SeriesId") == series["Id"] and e.get("ParentIndexNumber") == season and e.get("IndexNumber") == episode
    ]
    if not match:
        raise TitleError("missing")
    if len(match) > 1:
        raise TitleError("ambiguous")
    return match[0]
