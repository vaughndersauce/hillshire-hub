"""Hillshire Hub: exact titles from Emby on an Apple TV."""

from dataclasses import dataclass
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .api import async_setup_api
from .const import CONF_DEVICE, CONF_FOLDER, CONF_PLAYER, CONF_REMOTE, CONF_REPO, CONF_ROOM, CONF_SOURCE, CONF_TOKEN, CONF_USER, CONF_USER_NAME, DOMAIN, LOGGER
from .emby import Emby, EmbyAuthError, EmbyError
from .pictures import EVERY, GitHub, Pictures
from .tv import Tv

FIRST = "0.2.0"  # change with first.js, so browsers fetch the new one
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class Hub:
    """Everything one setup needs while it runs."""

    entry: ConfigEntry
    emby: Emby
    tv: Tv
    room: str
    profile: str


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register what the dashboard can ask for."""
    async_setup_api(hass)

    async def sync(call: ServiceCall) -> ServiceResponse:
        """Fetch the dashboard's pictures now."""
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            if isinstance(entry.runtime_data, Pictures):
                return await entry.runtime_data.sync(full=True)
        raise ServiceValidationError("Picture syncing is not set up in Hillshire Hub")

    async_register_admin_service(hass, DOMAIN, "sync_pictures", sync, supports_response=SupportsResponse.OPTIONAL)
    # A small script that shows the dashboard's saved picture while the page is still starting.
    # The dashboard works the same without it, so a problem here must never stop the hub.
    try:
        await hass.http.async_register_static_paths([StaticPathConfig(f"/{DOMAIN}_files", str(Path(__file__).parent / "www"), True)])
        add_extra_js_url(hass, f"/{DOMAIN}_files/first.js?v={FIRST}")
    except (KeyError, RuntimeError, ValueError) as err:
        LOGGER.warning("The quick first picture is off: %s", err)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start picture syncing, or connect to Emby and tie it to the TV."""
    d = entry.data
    if CONF_REPO in d:
        pictures = entry.runtime_data = Pictures(hass, entry, GitHub(async_get_clientsession(hass), d[CONF_REPO], d[CONF_TOKEN], d[CONF_FOLDER]))
        entry.async_on_unload(async_track_time_interval(hass, pictures.quiet, EVERY, cancel_on_shutdown=True))
        entry.async_create_background_task(hass, pictures.quiet(), "hillshire_hub pictures")
        return True
    emby = Emby(async_get_clientsession(hass, d[CONF_VERIFY_SSL]), d[CONF_URL], d[CONF_API_KEY], d[CONF_VERIFY_SSL])
    try:
        await emby.info()
    except EmbyAuthError as err:
        raise ConfigEntryAuthFailed("Emby refused the API key") from err
    except EmbyError as err:
        raise ConfigEntryNotReady(str(err)) from err
    tv = Tv(hass, emby, d[CONF_PLAYER], d[CONF_REMOTE], d[CONF_SOURCE], d[CONF_DEVICE], d[CONF_USER])
    entry.runtime_data = Hub(entry, emby, tv, d[CONF_ROOM], d[CONF_USER_NAME])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Nothing to take down; running requests end with the entry."""
    return True
