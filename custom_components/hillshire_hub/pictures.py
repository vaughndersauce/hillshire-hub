"""Copies the dashboard's pictures from a private GitHub repository into Home Assistant's own media folder.

Only files named hillshire-*.webp are ever read, written or removed, and only files this put there are removed.
"""

import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER

GITHUB = "https://api.github.com"
EVERY = timedelta(minutes=15)
NAME = re.compile(r"hillshire-[a-z0-9_]{1,60}\.webp")
REPO = re.compile(r"(?:https://github\.com/)?([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?")
FOLDER = re.compile(r"[A-Za-z0-9_-]{1,40}")
BIGGEST = 4_000_000
MOST = 900  # GitHub lists at most 1000 files in a folder


class PictureError(HomeAssistantError):
    """Something went wrong. The code matches a message on the setup page."""

    def __init__(self, code: str, text: str) -> None:
        """Keep the code."""
        super().__init__(text)
        self.code = code


def blob(body: bytes) -> str:
    """Return the ID git gives this content."""
    return hashlib.sha1(b"blob %d\0" % len(body) + body, usedforsecurity=False).hexdigest()


class GitHub:
    """Reads one repository. The key is only ever sent to api.github.com, and redirects are not followed."""

    def __init__(self, session: aiohttp.ClientSession, repo: str, token: str, folder: str) -> None:
        """Remember where to look."""
        self._session, self._repo, self._token, self._folder = session, repo, token, folder

    async def _get(self, path: str, kind: str = "application/vnd.github+json", tag: str | None = None) -> tuple[bytes | None, str | None]:
        headers = {"Authorization": f"Bearer {self._token}", "Accept": kind, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hillshire-hub"}
        if tag:
            headers["If-None-Match"] = tag
        try:
            async with self._session.get(f"{GITHUB}/repos/{self._repo}{path}", headers=headers, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status == 304:
                    return None, tag
                if r.status == 401:
                    raise PictureError("bad_token", "GitHub refused the key")
                if r.status in (301, 302, 307, 308):
                    raise PictureError("moved", "The repository was renamed or moved")
                if r.status == 404:
                    raise PictureError("not_found", "GitHub could not find it with this key")
                if r.status in (403, 429):
                    raise PictureError("limited", "GitHub is limiting requests or the key may not read this")
                if r.status != 200:
                    raise PictureError("no_answer", f"GitHub answered with {r.status}")
                body = bytearray()
                async for part in r.content.iter_chunked(65536):
                    body += part
                    if len(body) > BIGGEST:
                        raise PictureError("too_big", "A file is too big")
                return bytes(body), r.headers.get("ETag")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PictureError("no_answer", "GitHub did not answer") from err

    async def check(self) -> None:
        """Make sure the key works, the repository is private and the folder has pictures."""
        body, _ = await self._get("")
        if not json.loads(body or b"{}").get("private"):
            raise PictureError("public", "This repository is public")
        try:
            files, _ = await self.files(None)
        except PictureError as err:
            if err.code == "not_found":
                raise PictureError("no_folder", "The folder is missing, or the key may not read files") from err
            raise
        if not files:
            raise PictureError("no_folder", "The folder has no pictures")

    async def files(self, tag: str | None) -> tuple[dict[str, str] | None, str | None]:
        """Return picture names with their git IDs, or None when nothing changed."""
        body, tag = await self._get(f"/contents/{self._folder}", tag=tag)
        if body is None:
            return None, tag
        listing: Any = json.loads(body)
        if not isinstance(listing, list) or len(listing) > MOST:
            raise PictureError("no_folder", "That is not a folder of pictures")
        return {f["name"]: f["sha"] for f in listing if f.get("type") == "file" and NAME.fullmatch(f.get("name", "")) and 0 < f.get("size", 0) <= BIGGEST}, tag

    async def picture(self, sha: str) -> bytes:
        """Return one picture, checked to be exactly what git holds and really a WebP picture."""
        body, _ = await self._get(f"/git/blobs/{sha}", "application/vnd.github.raw+json")
        if not body or blob(body) != sha or body[:4] != b"RIFF" or body[8:12] != b"WEBP":
            raise PictureError("bad_file", "A picture arrived damaged")
        return body


def _have(folder: Path) -> dict[str, str]:
    """Return what is in the media folder now."""
    if not folder.is_dir():
        return {}
    return {f.name: blob(f.read_bytes()) for f in folder.iterdir() if NAME.fullmatch(f.name) and f.is_file() and not f.is_symlink()}


def _write(folder: Path, name: str, body: bytes) -> None:
    """Swap the picture in whole, so nobody ever sees half a file."""
    folder.mkdir(parents=True, exist_ok=True)
    target, part = folder / name, folder / f".{name}.part"
    try:
        part.write_bytes(body)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


class Pictures:
    """Keeps the media folder the same as the repository."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, github: GitHub) -> None:
        """Start with nothing known."""
        self._hass, self._entry, self._github = hass, entry, github
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.pictures")
        self._lock = asyncio.Lock()
        self._tag: str | None = None
        self._told = ""
        self.last: dict[str, Any] = {}

    def _folder(self) -> Path:
        dirs = self._hass.config.media_dirs
        if "local" not in dirs:
            raise PictureError("no_media", "Home Assistant has no local media folder")
        return Path(dirs["local"])

    async def sync(self, now: datetime | None = None, *, full: bool = False) -> dict[str, Any]:
        """Fetch what is new or changed. Remove what was taken out of the repository, if it came from there."""
        async with self._lock:
            folder = self._folder()
            files, tag = await self._github.files(None if full else self._tag)
            if files is None:
                return {**self.last, "changed": 0, "removed": 0, "checked": dt_util.utcnow().isoformat()}
            if not files:
                raise PictureError("no_folder", "The folder has no pictures, so nothing was touched")
            here = await self._hass.async_add_executor_job(_have, folder)
            mine = set((await self._store.async_load() or {}).get("files", []))
            new = [n for n, sha in files.items() if here.get(n) != sha]
            gate = asyncio.Semaphore(4)

            async def one(name: str) -> None:
                async with gate:
                    body = await self._github.picture(files[name])
                    await self._hass.async_add_executor_job(_write, folder, name, body)

            done = await asyncio.gather(*(one(n) for n in new), return_exceptions=True)
            bad = [e for e in done if isinstance(e, BaseException)]
            gone = [] if bad else [n for n in mine if n in here and n not in files]
            for name in gone:
                await self._hass.async_add_executor_job(lambda n=name: (folder / n).unlink(missing_ok=True))
            arrived = {n for n, e in zip(new, done, strict=True) if e is None}
            await self._store.async_save({"files": sorted((mine | arrived | {n for n, s in files.items() if here.get(n) == s}) - set(gone))})
            if bad:
                raise next((e for e in bad if isinstance(e, PictureError)), PictureError("write", "A picture could not be saved")) from bad[0]
            self._tag = tag
            self.last = {"pictures": len(files), "changed": len(new), "removed": len(gone), "checked": dt_util.utcnow().isoformat()}
            if new or gone:
                LOGGER.info("Dashboard pictures: %s new or changed, %s removed", len(new), len(gone))
            return self.last

    async def quiet(self, now: datetime | None = None) -> None:
        """Sync on a schedule. A problem is logged once, and a refused key asks for a new one."""
        try:
            await self.sync()
            self._told = ""
        except PictureError as err:
            if err.code == "bad_token":
                self._entry.async_start_reauth(self._hass)
            if self._told != err.code:
                self._told = err.code
                LOGGER.warning("Dashboard pictures were not checked: %s", err)
