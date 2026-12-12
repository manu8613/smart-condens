"""Selects: the proposed pump setting and the mode of the valve offsets."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .boiler import PARAMS
from .comms import ACTIONS
from .entity import SmartCondensEntity
from .manager import Manager, SmartCondensConfigEntry
from .offsets import MODES
from .sniffer import FILTERS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartCondensConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            NewPumpSelect(manager),
            OffsetModeSelect(manager),
            CommsActionSelect(manager),
            SafePumpSelect(manager),
            SnifferFilterSelect(manager),
        ]
    )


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


class CommsActionSelect(SmartCondensEntity, SelectEntity):
    """What to do if the Tado stops reaching the boiler."""

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "comms_action")
        self._attr_options = list(ACTIONS)

    @property
    def current_option(self) -> str:
        return self.manager.comms.action

    async def async_select_option(self, option: str) -> None:
        self.manager.comms.action = option
        self.manager.async_notify()
        self.manager.async_schedule_save()


class SafePumpSelect(SmartCondensEntity, SelectEntity):
    """Pump setting the menu proposes when communication is lost."""

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "safe_pump")
        self._attr_options = list(PARAMS["pump"].options)

    @property
    def current_option(self) -> str:
        return self.manager.comms.safe_pump

    async def async_select_option(self, option: str) -> None:
        self.manager.comms.safe_pump = option
        self.manager.async_notify()
        self.manager.async_schedule_save()


class SnifferFilterSelect(SmartCondensEntity, SelectEntity):
    """Which rows the sniffer table shows."""

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "sniffer_filter")
        self._attr_options = list(FILTERS)

    @property
    def current_option(self) -> str:
        return self.manager.sniffer.filter

    async def async_select_option(self, option: str) -> None:
        self.manager.sniffer.filter = option
        self.manager.async_notify()
        self.manager.async_schedule_save()
