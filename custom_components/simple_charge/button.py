"""Button: copy the car's own charging time into the fixed charging time."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_CAR_DURATION_ENTITY, DOMAIN
from .coordinator import SimpleChargeConfigEntry, SimpleChargeCoordinator
from .entity import SimpleChargeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SimpleChargeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.options.get(CONF_CAR_DURATION_ENTITY):
        async_add_entities([SyncFromCarButton(coordinator)])


class SyncFromCarButton(SimpleChargeEntity, ButtonEntity):
    _attr_icon = "mdi:car-arrow-left"

    def __init__(self, coordinator: SimpleChargeCoordinator) -> None:
        super().__init__(coordinator, "sync_from_car")

    async def async_press(self) -> None:
        if not await self.coordinator.async_sync_duration_from_car():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_car_time")
