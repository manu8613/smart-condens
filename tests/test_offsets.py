"""Automatic correction of the valve offsets."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smart_condens import const as c
from custom_components.smart_condens import offsets as o

from .conftest import HOUSE, set_house

TADO = "climate.tado_valve"
ZIG = "climate.zig_valve"
CAL = "number.zig_valve_local_temperature_calibration"


def valve(applied=0.0, step=0.1, low=-10.0, high=10.0, kind=o.TADO):
    return o.Valve(kind, "climate.x", applied, step, low, high)


# --- the calculation -----------------------------------------------------------
def test_no_change_inside_the_deadband():
    result = o.plan(0, 20.4, 20.0, 21, valve(), None)
    assert (result.value, result.status) == (None, o.ADJUSTED)


def test_small_difference_moves_one_degree_at_most():
    result = o.plan(0, 22.4, 20.8, 19, valve(), None)
    assert (result.value, result.due) == (-1.0, True)


def test_wrong_decision_is_corrected_faster():
    # The valve is satisfied while the room is short of heat.
    result = o.plan(0, 20.0, 18.2, 20, valve(), None)
    assert result.value == -1.8
    recent = o.plan(11 * 60, 20.0, 18.2, 20, valve(), 0)
    assert recent.due
    calm = o.plan(11 * 60, 22.4, 20.8, 19, valve(), 0)
    assert (calm.due, calm.status) == (False, o.WAITING)


def test_bounds_and_steps():
    assert o.plan(0, 28, 18, 20, valve(-4.5), None).value == -5.0
    full = o.plan(0, 28, 18, 20, valve(-5.0), None)
    assert (full.value, full.status) == (None, o.AT_LIMIT)
    # Set by hand beyond our limit: it walks back.
    assert o.plan(0, 20, 20, 20, valve(-7.0), None).value == -5.0
    coarse = valve(0.0, 1.0, -9, 9, o.NUMBER)
    assert o.plan(0, 23.1, 20.0, 20, coarse, None).value == -2.0
    assert o.plan(0, 20.7, 20.0, 20, coarse, None).value is None  # would hunt


def test_effect_is_checked():
    mem = o.Memory(written=-1.0, previous=0.0, reading=22.0, written_at=0)
    mem.cold_since = mem.steady = -3600
    assert not o.check_effect(mem, -1.0, 0.1, 22.0, 5 * 60)  # too soon
    assert not o.check_effect(mem, -1.0, 0.1, 22.0, 15 * 60)  # nothing yet
    assert o.check_effect(mem, -1.0, 0.1, 22.0, 41 * 60) and mem.misses == 1
    mem.reading, mem.written_at = 22.0, 0
    assert o.check_effect(mem, -1.0, 0.1, 21.0, 15 * 60) and mem.misses == 0
    mem.reading = 22.0
    assert o.check_effect(mem, 0.0, 0.1, 22.0, 41 * 60) and mem.misses == 1


def test_a_valve_that_starts_heating_is_not_judged():
    # Lowering the offset opened it: the radiator now hides the change.
    mem = o.Memory(written=-2.0, previous=0.0, reading=22.0, written_at=0)
    mem.steady = -3600
    o.learn(mem, None, True, 5 * 60)
    assert o.check_effect(mem, -2.0, 0.1, 23.0, 41 * 60) and mem.misses == 0


def test_stuck_at_the_limit_with_a_cold_radiator():
    mem = o.Memory(cold_since=1000, written_at=1000)
    later = 1000 + 46 * 60
    assert o.stuck(mem, o.AT_LIMIT, 3.0, later)
    assert not o.stuck(mem, o.AT_LIMIT, 1.0, later)
    assert not o.stuck(o.Memory(hot_since=1000), o.AT_LIMIT, 3.0, later)


def test_averages_wait_for_a_stable_state():
    mem = o.Memory()
    o.learn(mem, 4.0, True, 1000)
    assert mem.bias_hot is None
    o.learn(mem, 4.0, True, 1000 + 21 * 60)
    o.learn(mem, 3.0, True, 1000 + 26 * 60)
    assert mem.bias_hot == 3.5
    o.learn(mem, 1.0, False, 5000)
    o.learn(mem, 1.0, False, 5000 + 46 * 60)
    assert (mem.bias_cold, mem.hot_since) == (1.0, None)


def test_timers_do_not_survive_a_restart():
    mem = o.Memory.from_dict({"lost_since": 5, "managed": True, "unknown": 1})
    assert mem.lost_since is None and mem.managed


# --- inside Home Assistant -----------------------------------------------------
class House:
    """A Tado valve and a Zigbee one that react to their offset."""

    def __init__(self, hass):
        self.hass = hass
        self.raw = {TADO: 21.8, ZIG: 23.0}
        self.offset = {TADO: 0.0, ZIG: 0.0}
        self.probe = {"sensor.probe_a": 18.2, "sensor.probe_b": 20.0}
        self.writes: list[tuple[str, float]] = []
        self.responds = True
        self.fail = False

    def publish(self):
        for entity, raw in self.raw.items():
            shown = raw + (self.offset[entity] if self.responds else 0)
            attrs = {"current_temperature": round(shown, 1), "temperature": 20}
            attrs["hvac_action"] = "idle"
            if entity == TADO:
                attrs["offset_celsius"] = self.offset[TADO]
            self.hass.states.async_set(entity, "auto", attrs)
        self.hass.states.async_set(
            CAL, str(self.offset[ZIG]), {"min": -9, "max": 9, "step": 1}
        )
        for entity, value in self.probe.items():
            self.hass.states.async_set(entity, str(value), force_update=True)

    async def tado(self, call):
        if self.fail:
            raise HomeAssistantError("quota")
        self.writes.append((call.data["entity_id"], call.data["offset"]))
        self.offset[TADO] = call.data["offset"]
        self.publish()

    async def number(self, call):
        self.writes.append((call.data["entity_id"], call.data["value"]))
        self.offset[ZIG] = call.data["value"]
        self.publish()


async def _setup(hass, freezer):
    freezer.move_to("2026-12-01 08:00:00+00:00")  # no midnight during a test
    assert await async_setup_component(hass, "lovelace", {})
    registry = er.async_get(hass)
    other = MockConfigEntry(domain="mqtt")
    other.add_to_hass(hass)
    registry.async_get_or_create(
        "climate", "tado", "z1", suggested_object_id="tado_valve"
    )
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("mqtt", "zig")}
    )
    for domain, uid, name in (
        ("climate", "zig_climate", "zig_valve"),
        ("number", "0x1_local_temperature_calibration_z2m", CAL.split(".")[1]),
    ):
        registry.async_get_or_create(
            domain, "mqtt", uid, suggested_object_id=name, device_id=device.id
        )
    set_house(hass)
    house = House(hass)
    house.publish()
    entry = MockConfigEntry(
        domain=c.DOMAIN,
        title="Smart Condens",
        data=HOUSE,
        subentries_data=[
            {
                "subentry_type": c.SUBENTRY_ROOM,
                "title": name,
                "unique_id": None,
                "data": {c.CONF_NAME: name, c.CONF_CLIMATE: climate, **extra},
            }
            for name, climate, extra in (
                ("Tado", TADO, {c.CONF_TEMP: "sensor.probe_a"}),
                ("Zigbee", ZIG, {c.CONF_TEMP: "sensor.probe_b"}),
                ("Bare", "climate.valve_b", {}),
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Registered after loading so that they replace any real service.
    hass.services.async_register("tado", "set_climate_temperature_offset", house.tado)
    hass.services.async_register("number", "set_value", house.number)
    manager = entry.runtime_data
    rooms = {r[c.CONF_NAME]: sid for sid, r in manager.rooms.items()}

    async def later(minutes=5):
        freezer.tick(timedelta(minutes=minutes))
        house.publish()
        await manager.offsets.async_step()
        await hass.async_block_till_done()

    return entry, manager, house, rooms, later


async def _select(hass, entry, mode):
    entity = er.async_get(hass).async_get_entity_id(
        "select", c.DOMAIN, f"{entry.entry_id}_offset_mode"
    )
    await hass.services.async_call(
        "select", "select_option", {"entity_id": entity, "option": mode}, blocking=True
    )
    return entity


async def _switch(hass, sid, on):
    entity = er.async_get(hass).async_get_entity_id(
        "switch", c.DOMAIN, f"{sid}_offset_auto"
    )
    await hass.services.async_call(
        "switch", f"turn_{'on' if on else 'off'}", {"entity_id": entity}, blocking=True
    )


async def test_observe_never_writes(hass, freezer):
    _, manager, house, rooms, later = await _setup(hass, freezer)
    assert manager.offsets.mode == o.MODE_OBSERVE  # writing is opt-in
    for _ in range(12):
        await later()
    assert house.writes == []
    assert manager.offsets.status[rooms["Tado"]] == o.PROPOSAL
    assert manager.offsets.proposed[rooms["Tado"]] == -2.0
    assert manager.offsets.proposed[rooms["Zigbee"]] == -2.0
    assert manager.offsets.status[rooms["Bare"]] == o.NO_PROBE
    assert manager.offsets.details(rooms["Tado"])["bias_cold"] == 3.6


async def test_auto_corrects_and_leaving_it_restores(hass, freezer):
    entry, manager, house, rooms, later = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    assert house.writes == []  # only on the periodic tick
    await later()
    assert house.writes == [(TADO, -2.0), (CAL, -2.0)]
    await later()
    assert len(house.writes) == 2  # waits before judging
    assert manager.offsets.status[rooms["Tado"]] == o.WAITING
    for _ in range(24):
        await later()
    assert house.offset == {TADO: -3.6, ZIG: -3.0}
    assert manager.offsets.status[rooms["Tado"]] == o.ADJUSTED
    done = len(house.writes)
    for _ in range(24):
        await later()
    assert len(house.writes) == done  # stable: nothing else to do
    await _select(hass, entry, "observe")
    assert house.offset == {TADO: 0.0, ZIG: 0.0}


async def test_room_switch_restores_its_own_valve(hass, freezer):
    entry, _, house, rooms, later = await _setup(hass, freezer)
    house.offset[TADO] = -0.5  # what the user had
    await _select(hass, entry, "auto")
    await later()
    assert house.offset[TADO] != -0.5
    await _switch(hass, rooms["Tado"], False)
    assert house.offset == {TADO: -0.5, ZIG: -2.0}
    await later(30)
    assert house.offset[TADO] == -0.5


async def test_valve_that_does_not_respond_is_left_alone(hass, freezer):
    entry, manager, house, rooms, later = await _setup(hass, freezer)
    house.responds = False
    await _select(hass, entry, "auto")
    for _ in range(80):
        await later()
    assert manager.offsets.status[rooms["Tado"]] == o.BLOCKED
    assert house.offset[TADO] == 0.0
    await _switch(hass, rooms["Tado"], False)
    await _switch(hass, rooms["Tado"], True)
    assert manager.offsets.memory[rooms["Tado"]].blocked is False


async def test_lost_probe_goes_to_a_safe_value(hass, freezer):
    entry, manager, house, rooms, later = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    for _ in range(6):
        await later()
    assert house.offset[TADO] < 0
    house.probe["sensor.probe_a"] = "unavailable"
    before = house.offset[TADO]
    await later()
    assert house.offset[TADO] == before  # a short gap changes nothing
    for _ in range(8):
        await later()
    assert house.offset[TADO] == 0.0  # no average yet: the original value
    assert manager.offsets.status[rooms["Tado"]] == o.SAFE_VALUE


async def test_stale_probe_is_not_used(hass, freezer):
    entry, manager, house, rooms, _ = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    freezer.tick(timedelta(hours=4))
    await manager.offsets.async_step()
    assert house.writes == []
    assert manager.offsets.status[rooms["Tado"]] == o.PROBE_MISSING


async def test_write_errors_are_limited(hass, freezer):
    entry, manager, house, rooms, later = await _setup(hass, freezer)
    house.fail = True
    await _select(hass, entry, "auto")
    for _ in range(60):
        await later()
    mem = manager.offsets.memory[rooms["Tado"]]
    assert 0 < mem.writes <= o.DAILY_WRITES and not mem.blocked
    assert mem.writes <= 60 * 5 / 10 + 1  # spaced even when failing


async def test_removing_the_integration_restores(hass, freezer):
    entry, _, house, _, later = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    await later()
    assert house.offset[TADO] != 0
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert house.offset == {TADO: 0.0, ZIG: 0.0}


async def test_disabling_the_integration_restores(hass, freezer):
    entry, _, house, _, later = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    await later()
    assert house.offset[TADO] != 0
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert house.offset == {TADO: 0.0, ZIG: 0.0}


async def test_unchanged_temperature_is_fresh_if_the_device_reports(hass, freezer):
    entry, manager, house, rooms, _ = await _setup(hass, freezer)
    registry = er.async_get(hass)
    other = MockConfigEntry(domain="mqtt")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("mqtt", "probe")}
    )
    hass.states.async_remove("sensor.probe_a")  # or the registry avoids its id
    for name in ("probe_a", "probe_a_battery"):
        registry.async_get_or_create(
            "sensor", "mqtt", name, suggested_object_id=name, device_id=device.id
        )
    house.publish()
    await _select(hass, entry, "auto")
    freezer.tick(timedelta(hours=5))
    hass.states.async_set("sensor.probe_a_battery", "80")
    await manager.offsets.async_step(tick=False)
    assert manager.offsets.status[rooms["Tado"]] != o.PROBE_MISSING
    freezer.tick(timedelta(hours=4))
    await manager.offsets.async_step(tick=False)
    assert manager.offsets.status[rooms["Tado"]] == o.PROBE_MISSING


async def test_valve_temperature_as_probe_is_ignored(hass, freezer):
    _, manager, _, rooms, _ = await _setup(hass, freezer)
    sid = rooms["Zigbee"]
    registry = er.async_get(hass)
    device = registry.async_get(ZIG).device_id
    registry.async_get_or_create(
        "sensor", "mqtt", "own", suggested_object_id="own", device_id=device
    )
    manager.rooms[sid][c.CONF_TEMP] = "sensor.own"
    await manager.offsets.async_step()
    assert manager.offsets.status[sid] == o.NO_PROBE


async def test_reload_keeps_mode_and_original(hass, freezer):
    entry, _, house, rooms, later = await _setup(hass, freezer)
    house.offset[TADO] = -0.5
    await _select(hass, entry, "auto")
    await later()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager = entry.runtime_data
    assert manager.offsets.mode == o.MODE_AUTO
    assert manager.offsets.memory[rooms["Tado"]].baseline == -0.5


async def test_deleted_room_restores_its_valve(hass, freezer):
    entry, _, house, rooms, later = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    await later()
    assert house.offset[TADO] != 0
    hass.config_entries.async_remove_subentry(entry, rooms["Tado"])
    await hass.async_block_till_done()
    await entry.runtime_data.offsets.async_step()
    assert house.offset[TADO] == 0.0


async def test_blocked_valve_is_tried_again_next_day(hass, freezer):
    entry, manager, house, rooms, later = await _setup(hass, freezer)
    house.responds = False
    await _select(hass, entry, "auto")
    for _ in range(80):
        await later()
    assert manager.offsets.status[rooms["Tado"]] == o.BLOCKED
    house.responds = True
    done = len(house.writes)
    await later(24 * 60)
    assert len(house.writes) > done
    assert not manager.offsets.memory[rooms["Tado"]].blocked


async def _press_now(hass, entry):
    entity = er.async_get(hass).async_get_entity_id(
        "button", c.DOMAIN, f"{entry.entry_id}_offset_now"
    )
    await hass.services.async_call(
        "button", "press", {"entity_id": entity}, blocking=True
    )


async def test_adjust_now_writes_at_once_and_keeps_the_other_guards(hass, freezer):
    entry, manager, house, rooms, _later = await _setup(hass, freezer)
    await _select(hass, entry, "auto")
    assert house.writes == []  # waiting for the periodic tick
    await _press_now(hass, entry)
    assert house.writes == [(TADO, -2.0), (CAL, -2.0)]
    await _press_now(hass, entry)  # the last change is not judged yet
    assert len(house.writes) == 2
    assert manager.offsets.status[rooms["Tado"]] == o.WAITING


async def test_adjust_now_needs_automatic_mode(hass, freezer):
    entry, _manager, house, _rooms, _later = await _setup(hass, freezer)
    with pytest.raises(HomeAssistantError):
        await _press_now(hass, entry)
    assert house.writes == []
