"""Setup pages for Hillshire Hub."""

from collections.abc import Mapping
from typing import Any

import probatio as vol
from yarl import URL

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL
from homeassistant.helpers import entity_registry as er, selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_DEVICE, CONF_DEVICE_NAME, CONF_PLAYER, CONF_REMOTE, CONF_ROOM, CONF_SOURCE, CONF_USER, CONF_USER_NAME, DOMAIN
from .emby import Emby, EmbyAuthError, EmbyError


class HubFlow(ConfigFlow, domain=DOMAIN):
    """Asks for Emby, then the Apple TV, then which Emby app is that TV."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, Any] = {}
        self._found: dict[str, dict[str, Any]] = {}

    def _emby(self) -> Emby:
        d = self._data
        return Emby(async_get_clientsession(self.hass, d[CONF_VERIFY_SSL]), d[CONF_URL], d[CONF_API_KEY], d[CONF_VERIFY_SSL])

    async def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        url = user_input[CONF_URL].strip().rstrip("/")
        try:
            parsed = URL(url)
            ok = parsed.scheme in ("http", "https") and parsed.host and not parsed.user and not parsed.query_string
        except ValueError:
            ok = False
        if not ok:
            return {CONF_URL: "bad_address"}
        self._data |= {**user_input, CONF_URL: url, CONF_API_KEY: user_input[CONF_API_KEY].strip()}
        try:
            await self._emby().info()
        except EmbyAuthError:
            return {CONF_API_KEY: "bad_key"}
        except EmbyError:
            return {CONF_URL: "no_answer"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask where Emby is."""
        errors: dict[str, str] = {}
        if user_input is not None and not (errors := await self._check(user_input)):
            if self.source == SOURCE_REAUTH:
                return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=self._data)
            return await self.async_step_tv()
        old = user_input or self._data
        return self.async_show_form(step_id="user", errors=errors, data_schema=vol.Schema({
            vol.Required(CONF_URL, default=old.get(CONF_URL, vol.UNDEFINED)): str,
            vol.Required(CONF_API_KEY): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            vol.Required(CONF_VERIFY_SSL, default=old.get(CONF_VERIFY_SSL, True)): bool,
        }))

    async def async_step_tv(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask which Apple TV to use. Its remote is found from the same device."""
        errors: dict[str, str] = {}
        if user_input is not None:
            reg = er.async_get(self.hass)
            player = reg.async_get(user_input[CONF_PLAYER])
            remotes = [e.entity_id for e in er.async_entries_for_device(reg, player.device_id) if e.domain == "remote"] if player and player.device_id else []
            state = self.hass.states.get(user_input[CONF_PLAYER])
            apps = (state.attributes.get("source_list") or []) if state else []
            if len(remotes) != 1:
                errors[CONF_PLAYER] = "no_remote"
            elif user_input[CONF_SOURCE] not in apps:
                errors[CONF_SOURCE] = "no_app"
            else:
                self._data |= {**user_input, CONF_REMOTE: remotes[0], CONF_ROOM: state.name}
                return await self.async_step_link()
        return self.async_show_form(step_id="tv", errors=errors, data_schema=vol.Schema({
            vol.Required(CONF_PLAYER, default=(user_input or self._data).get(CONF_PLAYER, vol.UNDEFINED)): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="media_player", integration="apple_tv")),
            vol.Required(CONF_SOURCE, default=(user_input or self._data).get(CONF_SOURCE, "Emby")): str,
        }))

    async def async_step_link(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask which running Emby app is this TV. That also fixes the profile."""
        errors: dict[str, str] = {}
        if user_input is not None and (s := self._found.get(user_input.get(CONF_DEVICE, ""))):
            data = self._data | {
                CONF_DEVICE: s["DeviceId"], CONF_DEVICE_NAME: s.get("DeviceName") or "", CONF_USER: s["UserId"], CONF_USER_NAME: s.get("UserName") or "",
            }
            if self.source == SOURCE_RECONFIGURE:
                return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=data)
            return self.async_create_entry(title=f"Hillshire Hub · {data[CONF_ROOM]}", data=data)
        try:
            live = await self._emby().sessions(300)
        except EmbyError:
            live, errors = [], {"base": "no_answer"}
        self._found = {
            f"{n}": s for n, s in enumerate(live)
            if s.get("DeviceId") and s.get("UserId") and s.get("SupportsRemoteControl")
            and ("apple tv" in f"{s.get('Client')} {s.get('DeviceName')}".lower() or "tvos" in str(s.get("Client")).lower())
        }
        if not self._found:
            errors = errors or ({"base": "not_open"} if user_input is not None else {})
            return self.async_show_form(step_id="link", errors=errors, data_schema=vol.Schema({}), description_placeholders={"room": self._data[CONF_ROOM]})
        options = [selector.SelectOptionDict(value=k, label=f"{s.get('DeviceName') or 'Apple TV'} · profile {s.get('UserName')}") for k, s in self._found.items()]
        return self.async_show_form(step_id="link", errors=errors, description_placeholders={"room": self._data[CONF_ROOM]}, data_schema=vol.Schema({
            vol.Required(CONF_DEVICE): selector.SelectSelector(selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.LIST)),
        }))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Go through the pages again, for example after reinstalling Emby on the TV."""
        self._data = {k: v for k, v in self._get_reconfigure_entry().data.items()}
        return await self.async_step_user()

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Ask for the key again."""
        self._data = {k: entry_data[k] for k in (CONF_URL, CONF_VERIFY_SSL)}
        return await self.async_step_user()
