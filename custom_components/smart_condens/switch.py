"""One switch per room: include it in the automatic offset correction."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import const as c
from .entity import SmartCondensEntity
from .manager import Manager, SmartCondensConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartCondensConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities([SafeStopSwitch(manager)])
    for room, data in manager.rooms.items():
        if data.get(c.CONF_TEMP):
            async_add_entities(
                [RoomOffsetSwitch(manager, room)], config_subentry_id=room
            )


class RoomOffsetSwitch(SmartCondensEntity, SwitchEntity):
    def __init__(self, manager: Manager, room: str) -> None:
        super().__init__(manager, "offset_auto", room)

    @property
    def is_on(self) -> bool:
        return self.manager.offsets.memory[self.room_id].enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.manager.offsets.async_set_enabled(self.room_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.manager.offsets.async_set_enabled(self.room_id, False)


class SafeStopSwitch(SmartCondensEntity, SwitchEntity):
    """Stop the heating by itself while the Tado Bridge is disconnected."""

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "safestop")

    @property
    def is_on(self) -> bool:
        return self.manager.safestop.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.manager.safestop.enabled = True
        self.manager.async_schedule_save()
        await self.manager.safestop.async_check()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.manager.safestop.enabled = False
        self.manager.async_schedule_save()
        await self.manager.safestop.async_check()
