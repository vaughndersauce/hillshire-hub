"""Hillshire Hub: exact titles from Emby on an Apple TV."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import async_setup_api
from .const import CONF_DEVICE, CONF_PLAYER, CONF_REMOTE, CONF_ROOM, CONF_SOURCE, CONF_USER, CONF_USER_NAME, DOMAIN
from .emby import Emby, EmbyAuthError, EmbyError
from .tv import Tv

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
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Connect to Emby and tie it to the TV."""
    d = entry.data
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
