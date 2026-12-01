"""Selects: the proposed pump setting and the mode of the valve offsets."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .boiler import PARAMS
from .entity import SmartCondensEntity
from .manager import Manager, SmartCondensConfigEntry
from .offsets import MODES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartCondensConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities([NewPumpSelect(manager), OffsetModeSelect(manager)])


class NewPumpSelect(SmartCondensEntity, SelectEntity):
    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "new_pump")
        self._attr_options = list(PARAMS["pump"].options)

    @property
    def current_option(self) -> str | None:
        return self.manager.boiler.proposed["pump"]

    async def async_select_option(self, option: str) -> None:
        self.manager.boiler.proposed["pump"] = option
        self.manager.boiler.async_cancel()


class OffsetModeSelect(SmartCondensEntity, SelectEntity):
    """Off, observe only, or correct the valve offsets automatically."""

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "offset_mode")
        self._attr_options = list(MODES)

    @property
    def current_option(self) -> str:
        return self.manager.offsets.mode

    async def async_select_option(self, option: str) -> None:
        await self.manager.offsets.async_set_mode(option)
