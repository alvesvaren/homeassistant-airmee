from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.const import ATTR_GPS_ACCURACY, ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN

# Airmee reports CAR. Other vehicle types fall back to the generic icon.
VEHICLE_ICONS = {"CAR": "mdi:car"}


class CourierTracker(CoordinatorEntity, TrackerEntity):
    """Position of the courier carrying the next package."""

    # The position belongs to the courier, so keep it out of the history.
    _unrecorded_attributes = frozenset({ATTR_LATITUDE, ATTR_LONGITUDE, ATTR_GPS_ACCURACY})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._entry = entry
        self._attr_name = "Airmee Courier"
        self._attr_unique_id = f"{entry.entry_id}_courier"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.courier is not None

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        courier = self.coordinator.data.courier
        return courier.latitude if courier else None

    @property
    def longitude(self) -> float | None:
        courier = self.coordinator.data.courier
        return courier.longitude if courier else None

    @property
    def icon(self) -> str:
        courier = self.coordinator.data.courier
        vehicle = courier.vehicle if courier else None
        return VEHICLE_ICONS.get(vehicle or "", "mdi:truck-delivery")

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name="Airmee Account",
            manufacturer="Airmee",
        )


async def async_setup_entry(hass, config_entry, async_add_entities):
    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([CourierTracker(coordinator, config_entry)])
