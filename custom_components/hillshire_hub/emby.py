"""A small client for the parts of the Emby server API the hub needs."""

from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

FIELDS = "ProviderIds,Overview,ProductionYear,PremiereDate,DateCreated,Genres,OfficialRating,CommunityRating"
TICKS = 10_000_000


class EmbyError(Exception):
    """Emby could not be reached or answered with an error."""


class EmbyAuthError(EmbyError):
    """Emby refused the API key."""


class Emby:
    """Talks to one Emby server. The key only ever travels in a header."""

    def __init__(self, session: ClientSession, url: str, key: str, verify_ssl: bool) -> None:
        """Store where Emby is."""
        self._session = session
        base = URL(url.rstrip("/"))
        self._base = base if base.path.rstrip("/").endswith("/emby") else base / "emby"
        self._headers = {"X-Emby-Token": key, "Accept": "application/json"}
        self._ssl = verify_ssl

    async def _ask(self, method: str, path: str, params: dict[str, Any] | None = None, raw: bool = False) -> Any:
        query = {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in (params or {}).items() if v is not None}
        try:
            async with self._session.request(
                method, self._base / path, params=query, headers=self._headers, ssl=self._ssl,
                timeout=ClientTimeout(total=12), allow_redirects=False,
            ) as r:
                if r.status in (401, 403):
                    raise EmbyAuthError("Emby refused the API key")
                if r.status >= 300:
                    raise EmbyError(f"Emby answered with error {r.status}")
                if raw:
                    return await r.read(), r.content_type
                return await r.json(content_type=None) if method == "GET" else None
        except (ClientError, TimeoutError, ValueError) as err:
            raise EmbyError("Emby did not answer") from err

    async def info(self) -> dict[str, Any]:
        """Return server details. Needs a valid key."""
        return await self._ask("GET", "System/Info")

    async def sessions(self, active: int | None = None) -> list[dict[str, Any]]:
        """Return app sessions, optionally only those active in the last seconds."""
        return await self._ask("GET", "Sessions", {"ActiveWithinSeconds": active}) or []

    async def items(self, user: str, **params: Any) -> list[dict[str, Any]]:
        """Return real (not placeholder) items this profile may see."""
        out = await self._ask("GET", f"Users/{user}/Items", {"Recursive": True, "Fields": FIELDS, "IsVirtualItem": False, **params})
        return [i for i in out.get("Items", []) if i.get("LocationType") != "Virtual"]

    async def libraries(self, user: str) -> list[dict[str, Any]]:
        """Return the libraries this profile may open."""
        return (await self._ask("GET", f"Users/{user}/Views")).get("Items", [])

    async def item(self, user: str, item: str) -> dict[str, Any]:
        """Return one item as this profile sees it."""
        return await self._ask("GET", f"Users/{user}/Items/{item}")

    async def episodes(self, user: str, series: str, season: int | None = None) -> list[dict[str, Any]]:
        """Return a show's real episodes."""
        out = await self._ask("GET", f"Shows/{series}/Episodes", {"UserId": user, "Season": season, "IsVirtualItem": False, "Fields": FIELDS})
        return [e for e in out.get("Items", []) if e.get("LocationType") != "Virtual"]

    async def play(self, session: str, item: str, start: int | None = None) -> None:
        """Start an item in a session."""
        await self._ask("POST", f"Sessions/{session}/Playing", {"ItemIds": item, "PlayCommand": "PlayNow", "StartPositionTicks": start})

    async def control(self, session: str, command: str) -> None:
        """Send Pause, Unpause or Stop."""
        await self._ask("POST", f"Sessions/{session}/Playing/{command}")

    async def show(self, session: str, item: dict[str, Any]) -> None:
        """Open an item's details page."""
        await self._ask("POST", f"Sessions/{session}/Viewing", {"ItemId": item["Id"], "ItemType": item["Type"], "ItemName": item["Name"]})

    async def image(self, item: str, kind: str, width: int) -> tuple[bytes, str]:
        """Return a picture and its type."""
        return await self._ask("GET", f"Items/{item}/Images/{kind}", {"maxWidth": width, "quality": 85}, raw=True)
