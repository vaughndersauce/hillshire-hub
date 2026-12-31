"""What the dashboard can ask for. Every request comes over Home Assistant's own signed-in connection."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import wraps
import re
import time
from typing import Any

from aiohttp import web
import probatio as vol

from homeassistant.components import websocket_api
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.http import HomeAssistantView

from .const import DOMAIN, LOGGER
from .emby import TICKS, EmbyAuthError, EmbyError
from .library import TitleError, reference, resolve
from .tv import TvError

TITLE = {
    vol.Required("title_type"): vol.In(["movie", "show"]),
    vol.Required("provider"): vol.In(["tmdb", "tvdb", "imdb"]),
    vol.Required("title_id"): vol.All(str, vol.Match(r"^[A-Za-z0-9]{1,20}$")),
}
IMAGES = {"poster": ("Primary", 342), "backdrop": ("Backdrop", 1280)}
SIGNED: dict[tuple[str, str], tuple[float, str]] = {}


def _hub(hass: HomeAssistant):
    return next((e.runtime_data for e in hass.config_entries.async_loaded_entries(DOMAIN) if hasattr(e.runtime_data, "emby")), None)


def _picture(hass: HomeAssistant, connection: websocket_api.ActiveConnection, item: str, kind: str) -> str:
    """Return a picture link that works for this sign-in only. Reused for hours so the app can cache it."""
    path = f"/api/{DOMAIN}/image/{item}/{kind}"
    key = (connection.refresh_token_id or "", path)
    if (old := SIGNED.get(key)) and old[0] > time.monotonic():
        return old[1]
    if len(SIGNED) > 5000:
        SIGNED.clear()
    signed = async_sign_path(hass, path, timedelta(hours=24))
    SIGNED[key] = (time.monotonic() + 12 * 3600, signed)
    return signed


def _card(hass: HomeAssistant, connection: websocket_api.ActiveConnection, item: dict[str, Any]) -> dict[str, Any]:
    """Return a title as the dashboard shows it. Emby's own item ID appears only inside picture links."""
    tags = item.get("ImageTags") or {}
    user = item.get("UserData") or {}
    return {
        "ref": reference(item),
        "type": "movie" if item["Type"] == "Movie" else "show",
        "title": item.get("Name"),
        "year": item.get("ProductionYear"),
        "about": item.get("Overview"),
        "rating": item.get("OfficialRating"),
        "genres": (item.get("Genres") or [])[:3],
        "minutes": round(item["RunTimeTicks"] / TICKS / 60) if item.get("RunTimeTicks") else None,
        "added": item.get("DateCreated"),
        "seen": bool(user.get("Played")),
        "poster": _picture(hass, connection, item["Id"], "poster") if tags.get("Primary") else None,
        "backdrop": _picture(hass, connection, item["Id"], "backdrop") if item.get("BackdropImageTags") else None,
    }


def _command(func: Callable[..., Awaitable[Any]]):
    """Turn hub errors into short codes the dashboard can explain."""

    @wraps(func)
    async def run(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        if (hub := _hub(hass)) is None:
            connection.send_error(msg["id"], "not_ready", "Hillshire Hub is not set up yet")
            return
        try:
            connection.send_result(msg["id"], await func(hass, connection, msg, hub))
        except (TvError, TitleError) as err:
            connection.send_error(msg["id"], err.code, err.code)
        except EmbyAuthError:
            connection.send_error(msg["id"], "key", "Emby refused the API key")
        except EmbyError as err:
            connection.send_error(msg["id"], "server", str(err))

    return run


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/status"})
@websocket_api.async_response
@_command
async def ws_status(hass, connection, msg, hub):
    """Return the room and what it is doing."""
    return {"room": hub.room, "profile": hub.profile, "tv": await hub.tv.current()}


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/recent",
    vol.Optional("limit", default=48): vol.All(int, vol.Range(min=1, max=120)),
})
@websocket_api.async_response
@_command
async def ws_recent(hass, connection, msg, hub):
    """Return the newest arrivals. A new episode brings its show back to the front, once."""
    new = await hub.emby.items(hub.tv.user, IncludeItemTypes="Movie,Episode", SortBy="DateCreated", SortOrder="Descending", Limit=msg["limit"] * 5)
    ids = list(dict.fromkeys(i["SeriesId"] for i in new if i["Type"] == "Episode" and i.get("SeriesId")))[:80]
    shows = {s["Id"]: s for s in await hub.emby.items(hub.tv.user, Ids=",".join(ids))} if ids else {}
    out, used = [], set()
    for i in new:
        item = i if i["Type"] == "Movie" else shows.get(i.get("SeriesId"))
        if item is None or item["Id"] in used:
            continue
        used.add(item["Id"])
        card = _card(hass, connection, item)
        if item is not i:
            card["added"] = i.get("DateCreated")
            card["episode"] = {"season": i.get("ParentIndexNumber"), "episode": i.get("IndexNumber"), "title": i.get("Name")}
        out.append(card)
    return {"items": out[: msg["limit"]]}


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/search",
    vol.Required("query"): vol.All(str, vol.Length(min=2, max=80)),
})
@websocket_api.async_response
@_command
async def ws_search(hass, connection, msg, hub):
    """Search the library this TV can play."""
    found = await hub.emby.items(hub.tv.user, IncludeItemTypes="Movie,Series", SearchTerm=msg["query"], Limit=60)
    return {"items": [_card(hass, connection, i) for i in found]}


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/library",
    vol.Required("name"): vol.All(str, vol.Length(min=2, max=40)),
    vol.Optional("limit", default=1000): vol.All(int, vol.Range(min=1, max=2000)),
})
@websocket_api.async_response
@_command
async def ws_library(hass, connection, msg, hub):
    """Return every movie and show in the libraries whose name contains this word, by title."""
    word, views = msg["name"].casefold(), await hub.emby.libraries(hub.tv.user)
    match = [v for v in views if word in (v.get("Name") or "").casefold()]
    found: dict[str, dict[str, Any]] = {}
    for view in match:
        for item in await hub.emby.items(hub.tv.user, ParentId=view["Id"], IncludeItemTypes="Movie,Series", SortBy="SortName", SortOrder="Ascending", Limit=msg["limit"]):
            if item.get("Type") in ("Movie", "Series"):
                found.setdefault(item["Id"], item)
    return {
        "libraries": [v["Name"] for v in match],
        "others": [v.get("Name") for v in views if v not in match],
        "items": [_card(hass, connection, i) for i in found.values()],
    }


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/title", **TITLE})
@websocket_api.async_response
@_command
async def ws_title(hass, connection, msg, hub):
    """Return a title, with its seasons and episodes if it is a show."""
    item = await resolve(hub.emby, hub.tv.user, msg["title_type"], msg["provider"], msg["title_id"])
    card = _card(hass, connection, await hub.emby.item(hub.tv.user, item["Id"]))
    if msg["title_type"] == "show":
        card["episodes"] = [
            {"season": e["ParentIndexNumber"], "episode": e["IndexNumber"], "title": e.get("Name"), "date": e.get("PremiereDate"), "about": e.get("Overview"), "seen": bool((e.get("UserData") or {}).get("Played"))}
            for e in await hub.emby.episodes(hub.tv.user, item["Id"])
            if (e.get("ParentIndexNumber") or 0) > 0 and e.get("IndexNumber") is not None
        ]
    return card


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/play", **TITLE,
    vol.Optional("season"): vol.All(int, vol.Range(min=0, max=500)),
    vol.Optional("episode"): vol.All(int, vol.Range(min=0, max=5000)),
    vol.Optional("replace", default=False): bool,
    vol.Optional("details", default=False): bool,
})
@callback
def ws_play(hass, connection, msg):
    """Start a title and report each stage. Keeps going if the dashboard is closed."""
    if (hub := _hub(hass)) is None:
        connection.send_error(msg["id"], "not_ready", "Hillshire Hub is not set up yet")
        return

    def tell(data: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], data))

    async def run() -> None:
        title = {"type": msg["title_type"], "provider": msg["provider"], "id": msg["title_id"], "season": msg.get("season"), "episode": msg.get("episode")}
        try:
            tell({"done": True, "ok": True, **await hub.tv.start(title, replace=msg["replace"], details=msg["details"], stage=lambda s: tell({"stage": s}))})
        except TvError as err:
            tell({"done": True, "ok": False, "error": err.code, **err.extra})
        except Exception:
            LOGGER.exception("Unexpected problem starting a title")
            tell({"done": True, "ok": False, "error": "unexpected"})

    connection.subscriptions[msg["id"]] = lambda: None
    connection.send_result(msg["id"])
    hub.entry.async_create_background_task(hass, run(), f"{DOMAIN} play")


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/control",
    vol.Required("action"): vol.In(["pause", "resume", "stop"]),
    vol.Required("target"): vol.All(str, vol.Length(max=64)),
})
@websocket_api.async_response
@_command
async def ws_control(hass, connection, msg, hub):
    """Pause, resume or stop what the hub started."""
    return await hub.tv.control(msg["action"], msg["target"])


class ImageView(HomeAssistantView):
    """Passes posters through, so the Emby address and key stay on the server."""

    url = f"/api/{DOMAIN}/image/{{item}}/{{kind}}"
    name = f"api:{DOMAIN}:image"

    async def get(self, request: web.Request, item: str, kind: str) -> web.Response:
        """Return one picture."""
        hub = _hub(request.app["hass"])
        if hub is None or kind not in IMAGES or not re.fullmatch(r"[A-Za-z0-9]{1,64}", item):
            return web.Response(status=404)
        try:
            body, kind_ = await hub.emby.image(item, *IMAGES[kind])
        except EmbyError:
            return web.Response(status=404)
        if kind_ not in ("image/jpeg", "image/png", "image/webp"):
            return web.Response(status=404)
        return web.Response(body=body, content_type=kind_, headers={"Cache-Control": "private, max-age=43200", "X-Content-Type-Options": "nosniff"})


@callback
def async_setup_api(hass: HomeAssistant) -> None:
    """Register everything once."""
    for command in (ws_status, ws_recent, ws_library, ws_search, ws_title, ws_play, ws_control):
        websocket_api.async_register_command(hass, command)
    hass.http.register_view(ImageView())
