import logging
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import base64, json

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.exceptions import ConfigEntryAuthFailed

from .const import (
    DEFAULT_POLL_INTERVAL, SHORT_POLL_INTERVAL, SOON_THRESHOLD,
    CONF_ACCESS_TOKEN, CONF_REFRESH_TOKEN, CONF_EXPIRES_AT,
)

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api.airmee.com"

# Last timeline status while the courier carries the package to the receiver.
STATUS_ON_THE_WAY = "PICKUP_CONFIRMED"


@dataclass(frozen=True)
class Courier:
    latitude: float
    longitude: float
    vehicle: str | None


@dataclass(frozen=True)
class AirmeeData:
    deliveries: list[dict]
    courier: Courier | None


def find_next_package(deliveries: list[dict]) -> dict | None:
    """Return the package with the earliest dropoff ETA that has not passed."""
    now_ts = int(datetime.now(tz=timezone.utc).timestamp())
    valid = [
        d for d in deliveries if d.get("dropoff_eta") and int(d["dropoff_eta"]) >= now_ts
    ]
    if not valid:
        return None
    return min(valid, key=lambda d: int(d["dropoff_eta"]))


def parse_courier(detail: dict) -> Courier | None:
    """Return the courier only when the package is picked up and has a position."""
    timeline = detail.get("new_timeline") or []
    if not timeline:
        return None
    latest = max(timeline, key=lambda event: event.get("time_of_event") or 0)
    if latest.get("courier_status") != STATUS_ON_THE_WAY:
        return None

    lat = detail.get("latitude_of_courier")
    lon = detail.get("longitude_of_courier")
    if lat is None or lon is None:
        return None
    return Courier(
        latitude=float(lat),
        longitude=float(lon),
        vehicle=detail.get("courier_type_of_vehicle"),
    )


def _parse_exp_from_jwt(token: str) -> int | None:
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload_bytes = base64.urlsafe_b64decode(padded)
        payload_json = json.loads(payload_bytes)
        return payload_json.get("exp")
    except Exception:
        _LOGGER.debug("Failed to parse exp from JWT", exc_info=True)
        return None


class AirmeeDataUpdateCoordinator(DataUpdateCoordinator):
    REFRESH_URL = f"{API_URL}/customer/register/refreshToken"

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self._access_token = entry.data[CONF_ACCESS_TOKEN]
        self._refresh_token = entry.data[CONF_REFRESH_TOKEN]
        self._expires_at = entry.data.get(CONF_EXPIRES_AT)
        super().__init__(
            hass, _LOGGER, name="airmee",
            update_interval=timedelta(seconds=DEFAULT_POLL_INTERVAL),
        )

    async def _async_setup(self):
        return

    async def _async_update_data(self) -> AirmeeData:
        await self._ensure_token_valid()

        deliveries = await self._get_json(f"{API_URL}/customer/deliveries")
        if not isinstance(deliveries, list):
            deliveries = []

        next_pkg = find_next_package(deliveries)
        courier = None
        if next_pkg and next_pkg.get("id"):
            courier = await self._fetch_courier(next_pkg["id"])

        now_ts = int(datetime.now(tz=timezone.utc).timestamp())
        eta_soon = next_pkg is not None and int(next_pkg["dropoff_eta"]) - now_ts < SOON_THRESHOLD
        self.update_interval = (
            timedelta(seconds=SHORT_POLL_INTERVAL)
            if eta_soon or courier is not None
            else timedelta(seconds=DEFAULT_POLL_INTERVAL)
        )

        return AirmeeData(deliveries=deliveries, courier=courier)

    async def _fetch_courier(self, delivery_id: str) -> Courier | None:
        """Return the courier position while the package is on its way.

        A failed detail request only hides the courier, so the package sensors
        keep working.
        """
        try:
            detail = await self._get_json(f"{API_URL}/customer/deliveries/{delivery_id}")
        except UpdateFailed as err:
            _LOGGER.warning("Could not fetch courier position: %s", err)
            return None
        return parse_courier(detail)

    async def _get_json(self, url: str):
        headers = {"Authorization": self._access_token}
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(url, headers=headers, timeout=30) as resp:
                if resp.status == 401:
                    raise ConfigEntryAuthFailed(f"Unauthorized fetching {url}")
                if resp.status != 200:
                    text = await resp.text()
                    raise UpdateFailed(f"Failed fetching {url}: {resp.status} {text}")
                return await resp.json()
        except (ConfigEntryAuthFailed, UpdateFailed):
            raise
        except Exception as err:
            raise UpdateFailed(f"Error fetching {url}: {err}") from err

    async def _ensure_token_valid(self):
        if not self._expires_at:
            return
        now = int(datetime.now(tz=timezone.utc).timestamp())
        if self._expires_at - now < 60:
            await self.async_refresh_token()

    async def async_refresh_token(self):
        _LOGGER.debug("Refreshing Airmee tokens using refresh endpoint")
        session = async_get_clientsession(self.hass)
        headers = {"Content-Type": "application/json", "Authorization": "TEMP_TOKEN"}
        payload = {"refresh_token": self._refresh_token}
        try:
            async with session.post(self.REFRESH_URL, json=payload, headers=headers, timeout=30) as resp:
                text = await resp.text()
                # Airmee answers 400 "Jwt is expired" once the refresh token is too old.
                if resp.status in (400, 401):
                    _LOGGER.warning("Refresh token rejected, need reauth: %s %s", resp.status, text)
                    raise ConfigEntryAuthFailed("Refresh token expired")
                if resp.status != 200:
                    _LOGGER.error("Failed to refresh token: %s %s", resp.status, text)
                    return
                data = await resp.json()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            _LOGGER.error("Exception refreshing token: %s", err)
            return

        new_access = data.get("access_token")
        new_refresh = data.get("refresh_token")
        if not new_access or not new_refresh:
            _LOGGER.error("Refresh endpoint returned incomplete token payload: %s", data)
            return

        new_expires_at = _parse_exp_from_jwt(new_access)

        # update in-memory
        self._access_token = new_access
        self._refresh_token = new_refresh
        self._expires_at = new_expires_at

        # persist to the config entry (correct API, do not await)
        updated = {**self.entry.data,
                   CONF_ACCESS_TOKEN: new_access,
                   CONF_REFRESH_TOKEN: new_refresh,
                   CONF_EXPIRES_AT: new_expires_at}
        self.hass.config_entries.async_update_entry(self.entry, data=updated)
