"""Numbers: the flow temperature the user has set, and the proposed new limit."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .boiler import PARAMS
from .demand import MINUTES_MAX, MINUTES_MIN
from .poller import GROUPS, Group
from .entity import SmartCondensEntity
from .manager import Manager, SmartCondensConfigEntry
from .safestop import DELAY_MAX, DELAY_MIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartCondensConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            FlowSetNumber(manager),
            NewFlowMaxNumber(manager),
            SafeFlowNumber(manager),
            SafeStopDelayNumber(manager),
            DemandMinutesNumber(manager),
            *(PollIntervalNumber(manager, g) for g in GROUPS),
        ]
    )


class FlowSetNumber(SmartCondensEntity, NumberEntity):
    """A note of what is set on the boiler. Changing it sends nothing."""

    _attr_native_min_value = 30
    _attr_native_max_value = 80
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "flow_set")

    @property
    def native_value(self) -> float:
        return self.manager.flow_set

    async def async_set_native_value(self, value: float) -> None:
        self.manager.flow_set = value
        self.manager.async_notify()
        self.manager.async_schedule_save()


class NewFlowMaxNumber(SmartCondensEntity, NumberEntity):
    """Proposed value only: it is not sent until prepared and confirmed."""

    _attr_native_min_value = PARAMS["flow_max"].minimum
    _attr_native_max_value = PARAMS["flow_max"].maximum
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "new_flow_max")

    @property
    def native_value(self) -> float | None:
        value = self.manager.boiler.proposed["flow_max"]
        return None if value is None else float(value)

    async def async_set_native_value(self, value: float) -> None:
        self.manager.boiler.proposed["flow_max"] = f"{value:g}"
        # A different proposal invalidates what was prepared.
        self.manager.boiler.async_cancel()


class SafeFlowNumber(SmartCondensEntity, NumberEntity):
    """Max flow the menu proposes when communication is lost. Sends nothing."""

    _attr_native_min_value = PARAMS["flow_max"].minimum
    _attr_native_max_value = PARAMS["flow_max"].maximum
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "safe_flow")

    @property
    def native_value(self) -> float:
        return float(self.manager.comms.safe_flow)

    async def async_set_native_value(self, value: float) -> None:
        self.manager.comms.safe_flow = int(value)
        self.manager.async_notify()
        self.manager.async_schedule_save()


class SafeStopDelayNumber(SmartCondensEntity, NumberEntity):
    """Minutes the Tado Bridge must stay disconnected before the heating is stopped."""

    _attr_native_min_value = DELAY_MIN
    _attr_native_max_value = DELAY_MAX
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "safestop_delay")

    @property
    def native_value(self) -> float:
        return float(self.manager.safestop.delay_minutes)

    async def async_set_native_value(self, value: float) -> None:
        self.manager.safestop.delay_minutes = int(value)
        self.manager.async_schedule_save()
        await self.manager.safestop.async_check()


class PollIntervalNumber(SmartCondensEntity, NumberEntity):
    """Seconds between two reads of a group of messages (polling on demand)."""

    _attr_native_step = 5
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    def __init__(self, manager: Manager, group: Group) -> None:
        super().__init__(manager, f"poll_{group.key}")
        self.group = group
        self._attr_native_min_value = group.minimum
        self._attr_native_max_value = group.maximum

    @property
    def native_value(self) -> float:
        return float(self.manager.poller.intervals[self.group.key])

    async def async_set_native_value(self, value: float) -> None:
        self.manager.poller.set_interval(self.group.key, int(value))
        self.manager.async_notify()
        self.manager.async_schedule_save()


class DemandMinutesNumber(SmartCondensEntity, NumberEntity):
    """Minutes heating with no Tado room asking before restarting the receiver."""

    _attr_native_min_value = MINUTES_MIN
    _attr_native_max_value = MINUTES_MAX
    _attr_native_step = 5
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, manager: Manager) -> None:
        super().__init__(manager, "demand_minutes")

    @property
    def native_value(self) -> float:
        return float(self.manager.demand.minutes)

    async def async_set_native_value(self, value: float) -> None:
        self.manager.demand.minutes = int(value)
        self.manager.async_schedule_save()
        self.manager.async_notify()
