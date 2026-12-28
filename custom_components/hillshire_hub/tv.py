"""Starts an exact title on one Apple TV and checks that it is really playing."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import secrets
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import LOGGER
from .emby import Emby, EmbyError
from .library import TitleError, resolve, resolve_episode

BUSY = {"playing", "paused", "buffering"}
ASLEEP = {"off", "standby"}
LOST = {"unavailable", "unknown", None}


@dataclass
class Timing:
    """How long to wait, in seconds. Tests make these short."""

    step: float = 1
    wake: int = 12
    launch: float = 4
    session: int = 12
    confirm: int = 32
    resend: int = 12
    control: int = 12
    settle: float = 0.5


class TvError(Exception):
    """Playback did not happen. The code says which part failed."""

    def __init__(self, code: str, **extra: Any) -> None:
        """Keep the reason."""
        super().__init__(code)
        self.code = code
        self.extra = extra


@dataclass
class Playing:
    """What an opaque control reference stands for."""

    session: str
    item: dict[str, Any]


class Tv:
    """One room: a Home Assistant Apple TV tied to one Emby device and profile."""

    def __init__(self, hass: HomeAssistant, emby: Emby, player: str, remote: str, source: str, device: str, user: str) -> None:
        """Store the fixed pairing for this room."""
        self.hass, self.emby = hass, emby
        self.player, self.remote, self.source = player, remote, source
        self.device, self.user = device, user
        self.timing = Timing()
        self._lock = asyncio.Lock()
        self._refs: dict[str, Playing] = {}

    # ---------- reading ----------
    def state(self) -> str | None:
        """Return the Apple TV's state in Home Assistant."""
        s = self.hass.states.get(self.player)
        return s.state if s else None

    def _attr(self, name: str) -> Any:
        s = self.hass.states.get(self.player)
        return s.attributes.get(name) if s else None

    async def _session(self, active: int | None = 60) -> dict[str, Any] | None:
        """Return this TV's Emby session. Refuses a changed profile or two matches."""
        mine = [s for s in await self.emby.sessions(active) if s.get("DeviceId") == self.device]
        if not mine:
            return None
        owned = [s for s in mine if s.get("UserId") == self.user]
        if not owned:
            raise TvError("profile", name=mine[0].get("UserName") or "")
        if len(owned) > 1:
            raise TvError("sessions")
        return owned[0]

    @staticmethod
    def _now(session: dict[str, Any] | None) -> tuple[str | None, bool, int]:
        """Return the playing item, whether it is paused, and its position."""
        item = (session or {}).get("NowPlayingItem") or {}
        play = (session or {}).get("PlayState") or {}
        return item.get("Id"), bool(play.get("IsPaused")), int(play.get("PositionTicks") or 0)

    @staticmethod
    def _is(session: dict[str, Any] | None, item: dict[str, Any]) -> bool:
        """Is this the item, or another version of the same title?"""
        now = (session or {}).get("NowPlayingItem") or {}
        return bool(now) and (now.get("Id") == item["Id"] or all(now.get(k) == item.get(k) and item.get(k) is not None for k in ("Type", "Name", "ProductionYear")))

    # ---------- sending ----------
    async def _call(self, domain: str, service: str, **data: Any) -> None:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            LOGGER.warning("%s.%s failed: %s", domain, service, err)
            raise TvError("tv") from err

    async def _press(self, key: str) -> None:
        await self._call("remote", "send_command", entity_id=self.remote, command=[key])

    async def _wake(self) -> None:
        """Wake a sleeping Apple TV and wait until it says it is on."""
        remote = self.hass.states.get(self.remote)
        if remote and remote.state == "off":
            await self._call("remote", "turn_on", entity_id=self.remote)
            for _ in range(self.timing.wake):
                if (r := self.hass.states.get(self.remote)) and r.state == "on":
                    break
                await asyncio.sleep(self.timing.step)
        await self._press("wakeup")
        for _ in range(self.timing.wake):
            await asyncio.sleep(self.timing.step)
            if self.state() not in ASLEEP | LOST:
                return
        raise TvError("tv")

    async def _open_emby(self, fresh_after: str | None) -> dict[str, Any] | None:
        """Launch Emby and wait for this TV's session, newer than fresh_after when given."""
        await self._call("media_player", "select_source", entity_id=self.player, source=self.source)
        await asyncio.sleep(self.timing.launch)
        for _ in range(self.timing.session):
            session = await self._session()
            if session and (fresh_after is None or session.get("LastActivityDate") != fresh_after):
                return session
            await asyncio.sleep(self.timing.step)
        return None

    async def _refresh(self, replace: bool) -> None:
        """Leave a stuck screen saver. Stops if somebody starts watching."""
        for key, pause in (("wakeup", 1), ("menu", 1), ("home", 2)):
            if self.state() in BUSY and not replace:
                raise TvError("busy", title=self._attr("media_title"), app=self._attr("app_name"))
            await self._press(key)
            await asyncio.sleep(pause * self.timing.step)

    async def _ready(self, replace: bool, stage: Callable[[str], None]) -> dict[str, Any]:
        """Return a live Emby session on this TV, waking and opening Emby as needed."""
        old = await self._session(None)
        seen = old.get("LastActivityDate") if old else None
        if self.state() in ASLEEP:
            stage("waking")
            await self._wake()
            stage("opening")
            session = await self._open_emby(seen)
        else:
            session = await self._session()
            if session and self._attr("app_name") == self.source:
                return session
            stage("opening")
            session = await self._open_emby(None)
        if session is None:
            now = self._now(await self._session(None))
            if now[0]:
                raise TvError("emby")
            await self._refresh(replace)
            session = await self._open_emby(seen)
        if session is None:
            raise TvError("emby")
        return session

    # ---------- the two things a person can ask for ----------
    async def start(
        self, title: dict[str, Any], *, replace: bool = False, details: bool = False, stage: Callable[[str], None] = lambda _: None,
    ) -> dict[str, Any]:
        """Play a title, or open its details page. One request at a time."""
        if self._lock.locked():
            raise TvError("working")
        async with self._lock:
            try:
                return await self._start(title, replace, details, stage)
            except TitleError as err:
                raise TvError(err.code) from err
            except EmbyError as err:
                LOGGER.warning("%s", err)
                raise TvError("server") from err

    async def _find(self, title: dict[str, Any], details: bool) -> dict[str, Any]:
        item = await resolve(self.emby, self.user, title["type"], title["provider"], title["id"])
        if title["type"] == "show" and not details:
            if title.get("season") is None or title.get("episode") is None:
                raise TvError("episode")
            item = await resolve_episode(self.emby, self.user, item, title["season"], title["episode"])
        return item

    async def _start(self, title: dict[str, Any], replace: bool, details: bool, stage: Callable[[str], None]) -> dict[str, Any]:
        state = self.state()
        if state in LOST and (r := self.hass.states.get(self.remote)) and r.state in ("unavailable", "unknown"):
            raise TvError("tv")
        if self.hass.states.get(self.player) is None or state == "unavailable":
            raise TvError("tv")
        # Find the title first, so a missing title never wakes the TV.
        stage("finding")
        item = await self._find(title, details)
        session = await self._session()
        before = self._now(session)
        if not details and self._is(session, item) and not before[1]:
            return await self._confirm(session, item, None, stage, resend=False)
        if state in BUSY or before[0]:
            if details or not replace:
                raise TvError("busy", title=self._attr("media_title"), app=self._attr("app_name"))
        session = await self._ready(replace, stage)
        # Check the profile's own copy and the session again right before sending.
        item = await self._find(title, details)
        session = await self._session() or session
        if not session.get("SupportsRemoteControl"):
            raise TvError("remote")
        now = self._now(session)
        if now[0] and now[0] != before[0] and not self._is(session, item):
            raise TvError("busy", title=(session.get("NowPlayingItem") or {}).get("Name"), app=self.source)
        if details:
            if "DisplayContent" not in (session.get("SupportedCommands") or []):
                raise TvError("details")
            await self.emby.show(session["Id"], item)
            return {"sent": True}
        stage("starting")
        await self.emby.play(session["Id"], item["Id"])
        return await self._confirm(session, item, now[0], stage, resend=now[0] is None)

    async def _confirm(self, session: dict[str, Any], item: dict[str, Any], old: str | None, stage: Callable[[str], None], resend: bool) -> dict[str, Any]:
        """Watch the same session until the right title is moving forward."""
        stage("checking")
        last: int | None = None
        for n in range(self.timing.confirm):
            await asyncio.sleep(self.timing.step)
            live = await self._session()
            if live is None:
                continue
            # Still this device and profile, but some apps sign in again when a video starts.
            session = live
            now, paused, at = self._now(live)
            if self._is(live, item):
                if not paused and last is not None and at > last:
                    ref = secrets.token_urlsafe(16)
                    self._refs = {ref: Playing(session["Id"], item)}
                    return {"playing": True, "target": ref}
                last = at if last is None or at < last else last
            elif now and now != old:
                raise TvError("playback")
            elif now is None and resend and n + 1 >= self.timing.resend:
                resend = False
                await self.emby.play(session["Id"], item["Id"])
        raise TvError("playback")

    async def control(self, action: str, ref: str) -> dict[str, Any]:
        """Pause, resume or stop what this hub started, and nothing else."""
        target = self._refs.get(ref)
        if target is None:
            raise TvError("stale")
        if self._lock.locked():
            raise TvError("working")
        async with self._lock:
            try:
                live = await self._session()
                if live is None or live["Id"] != target.session or not self._is(live, target.item):
                    self._refs.pop(ref, None)
                    raise TvError("stale")
                await self.emby.control(target.session, {"pause": "Pause", "resume": "Unpause", "stop": "Stop"}[action])
                for _ in range(self.timing.control):
                    await asyncio.sleep(self.timing.settle)
                    live = await self._session()
                    now, paused, _at = self._now(live)
                    if (action == "stop" and now is None) or (self._is(live, target.item) and action != "stop" and paused == (action == "pause")):
                        if action == "stop":
                            self._refs.pop(ref, None)
                        return {"state": action}
            except EmbyError as err:
                raise TvError("server") from err
        raise TvError("playback")

    async def current(self) -> dict[str, Any]:
        """Return what this TV is doing, for the dashboard."""
        try:
            live = await self._session()
        except TvError, EmbyError:
            live = None
        now, paused, at = self._now(live)
        ref = next((k for k, v in self._refs.items() if live and v.session == live["Id"] and self._is(live, v.item)), None)
        return {"state": self.state(), "app": self._attr("app_name"), "player": self.source, "title": self._attr("media_title"), "target": ref, "paused": paused, "position": at // 10_000_000 if now else None}
