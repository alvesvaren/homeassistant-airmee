"""The courier device tracker that shows the delivery vehicle on the map."""

import time

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.airmee.const import (
    CONF_ACCESS_TOKEN,
    CONF_COUNTRY_CODE,
    CONF_EXPIRES_AT,
    CONF_PHONE_NUMBER,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)

from .conftest import DELIVERIES_URL, make_jwt

DELIVERY_ID = "c8751ee6-f28b-11f1-a415-df7772f5661d"
DETAIL_URL = f"{DELIVERIES_URL}/{DELIVERY_ID}"
TRACKER = "device_tracker.airmee_courier"


@pytest.fixture
def entry(hass) -> MockConfigEntry:
    exp = int(time.time()) + 86400
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Airmee 701234567",
        unique_id="46_701234567",
        data={
            CONF_PHONE_NUMBER: "701234567",
            CONF_COUNTRY_CODE: 46,
            CONF_ACCESS_TOKEN: make_jwt(exp),
            CONF_REFRESH_TOKEN: "refresh",
            CONF_EXPIRES_AT: exp,
        },
    )
    entry.add_to_hass(hass)
    return entry


def summary(eta: int) -> dict:
    return {
        "id": DELIVERY_ID,
        "tracking_url": "27177A",
        "product_name": "Nuts",
        "sender_name": "Amazon",
        "dropoff_eta": eta,
        "courier_status_formatted": "Your product has been picked up",
    }


def detail(
    statuses: list[str],
    lat: float | None = 57.6905,
    lon: float | None = 11.9745,
    vehicle: str = "CAR",
) -> dict:
    return {
        "latitude_of_courier": lat,
        "longitude_of_courier": lon,
        "courier_type_of_vehicle": vehicle,
        "new_timeline": [
            {"time_of_event": 1796681760 + i, "courier_status": status}
            for i, status in enumerate(statuses)
        ],
    }


async def setup(hass, aioclient_mock, entry, detail_json=None, detail_status=200):
    eta = int(time.time()) + 3600
    aioclient_mock.get(DELIVERIES_URL, json=[summary(eta)])
    aioclient_mock.get(DETAIL_URL, json=detail_json, status=detail_status)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_picked_up_package_shows_courier_position(
    hass, aioclient_mock, entry
):
    await setup(
        hass, aioclient_mock, entry, detail(["UNASSIGNED", "SCAN", "PICKUP_CONFIRMED"])
    )

    state = hass.states.get(TRACKER)
    assert state is not None
    assert state.state == "not_home"
    assert state.attributes["latitude"] == 57.6905
    assert state.attributes["longitude"] == 11.9745
    assert state.attributes["source_type"] == "gps"
    assert state.attributes["icon"] == "mdi:car"


async def test_package_not_picked_up_hides_courier(hass, aioclient_mock, entry):
    await setup(hass, aioclient_mock, entry, detail(["UNASSIGNED", "SCAN"]))

    assert hass.states.get(TRACKER).state == "unavailable"


async def test_picked_up_package_without_position_hides_courier(
    hass, aioclient_mock, entry
):
    await setup(
        hass,
        aioclient_mock,
        entry,
        detail(["PICKUP_CONFIRMED"], lat=None, lon=None),
    )

    assert hass.states.get(TRACKER).state == "unavailable"


async def test_no_pending_package_skips_detail_request(hass, aioclient_mock, entry):
    aioclient_mock.get(DELIVERIES_URL, json=[])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(TRACKER).state == "unavailable"
    assert [c for c in aioclient_mock.mock_calls if str(c[1]) == DETAIL_URL] == []


async def test_failed_detail_request_keeps_package_sensors(
    hass, aioclient_mock, entry
):
    await setup(hass, aioclient_mock, entry, detail_status=500)

    assert hass.states.get(TRACKER).state == "unavailable"
    assert hass.states.get("sensor.airmee_package_count").state == "1"


async def test_courier_on_the_way_polls_every_30_seconds(
    hass, aioclient_mock, entry
):
    await setup(hass, aioclient_mock, entry, detail(["PICKUP_CONFIRMED"]))

    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.update_interval.total_seconds() == 30


async def test_package_not_picked_up_polls_every_5_minutes(
    hass, aioclient_mock, entry
):
    await setup(hass, aioclient_mock, entry, detail(["SCAN"]))

    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.update_interval.total_seconds() == 300
