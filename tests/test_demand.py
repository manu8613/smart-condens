"""Demand watchdog: restart the Tado receiver when the boiler heats with no room asking."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.smart_condens import const as c
from custom_components.smart_condens import demand as d

from .conftest import make_entry
from .test_init import _entity, _setup


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT test client keeps a periodic timer of its own."""
    return True


class FakeSafeStop:
    def __init__(self, plug="switch.receptor"):
        self.plug = plug
        self.receiver_cut = False
        self._cycle_at = 0.0
        self._lock = asyncio.Lock()
        self.cycles = []

    async def _cycle(self, why):
        self.cycles.append(why)
        return True


def _watch(hass, zones, requested="75.0", plug="switch.receptor"):
    sent = []

    async def send(text):
        sent.append(text)

    manager = SimpleNamespace(
        hass=hass,
        cfg={c.CONF_FLOW_REQUESTED: "sensor.asked"},
        rooms={},
        safestop=FakeSafeStop(plug),
        async_notify=lambda: None,
        async_schedule_save=lambda: None,
        async_send=send,
    )
    manager.sent = sent
    hass.states.async_set("sensor.asked", requested)
    for eid, action in zones.items():
        if action is None:
            hass.states.async_set(eid, "unavailable")
        else:
            hass.states.async_set(eid, "auto", {"hvac_action": action})
    watch = d.DemandWatch(manager)
    watch.tado_climates = lambda: sorted(zones)
    watch.enabled = True
    return watch, manager


def test_judge():
    assert d.judge(None, {"a": False})[0] is False
    assert d.judge(0.0, {"a": False})[0] is False
    assert d.judge(75.0, {"a": True, "b": False})[0] is False
    assert d.judge(75.0, {})[0] is False
    assert d.judge(75.0, {"a": None})[0] is False  # nothing to compare with
    assert d.judge(75.0, {"a": False, "b": None})[0] is True
    assert d.judge(45.0, {"a": False, "b": False})[0] is True


async def test_restarts_after_the_minutes_and_says_who_is_offline(hass):
    zones = {"climate.salon": "idle", "climate.cuarto": None}
    watch, manager = _watch(hass, zones)
    t = 100_000.0
    await watch.async_check(t)
    assert manager.safestop.cycles == []
    await watch.async_check(t + (watch.minutes - 1) * 60)
    assert manager.safestop.cycles == []
    assert "ninguna estancia" in watch.status
    await watch.async_check(t + watch.minutes * 60)
    assert manager.safestop.cycles == ["Caldera calentando sin demanda"]
    assert watch.restarts == [t + watch.minutes * 60]
    assert "climate.cuarto" in manager.sent[0] or "cuarto" in manager.sent[0].lower()


async def test_no_restart_while_a_room_asks_or_tado_asks_nothing(hass):
    watch, manager = _watch(hass, {"climate.salon": "heating", "climate.cuarto": "idle"})
    for i in range(40):
        await watch.async_check(100_000.0 + i * 60)
    assert manager.safestop.cycles == []
    watch, manager = _watch(hass, {"climate.salon": "idle"}, requested="0.0")
    for i in range(40):
        await watch.async_check(100_000.0 + i * 60)
    assert manager.safestop.cycles == []


async def test_limits(hass):
    watch, manager = _watch(hass, {"climate.salon": "idle"})
    t = 100_000.0
    manager.safestop._cycle_at = t  # the safety stop restarted it just now
    await watch.async_check(t)
    await watch.async_check(t + 30 * 60)
    assert manager.safestop.cycles == []
    assert "próximo reinicio" in watch.status
    manager.safestop._cycle_at = 0.0
    manager.safestop.receiver_cut = True
    await watch.async_check(t + 31 * 60)
    assert manager.safestop.cycles == []
    manager.safestop.receiver_cut = False
    watch.restarts = [t - 3600 * i for i in range(d.MAX_PER_DAY)]
    await watch.async_check(t + 32 * 60)
    assert manager.safestop.cycles == []
    assert "no reinicio más" in watch.status


async def test_needs_the_plug_and_starts_off(hass):
    watch, manager = _watch(hass, {"climate.salon": "idle"}, plug=None)
    await watch.async_check(100_000.0)
    await watch.async_check(200_000.0)
    assert "enchufe" in watch.status
    fresh = d.DemandWatch(manager)
    assert not fresh.enabled
    fresh.load({"enabled": True, "minutes": 1})
    assert fresh.minutes == d.MINUTES_MIN
    assert fresh.as_dict()["enabled"] is True


async def test_only_tado_climates(hass):
    registry = er.async_get(hass)
    registry.async_get_or_create("climate", "tado", "zone1", suggested_object_id="salon")
    registry.async_get_or_create("climate", "mqtt", "trv1", suggested_object_id="cocina")
    manager = SimpleNamespace(hass=hass, rooms={})
    assert d.DemandWatch(manager).tado_climates() == ["climate.salon"]
    manager.rooms = {"r1": {c.CONF_CLIMATE: "climate.cocina"}, "r2": {c.CONF_CLIMATE: "climate.salon"}}
    assert d.DemandWatch(manager).tado_climates() == ["climate.salon"]


async def test_entities_exist(hass, ebusd):
    entry = make_entry()
    manager = await _setup(hass, entry)
    switch = _entity(hass, entry, "switch", "demand_watch")
    assert hass.states.get(switch).state == "off"
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    assert manager.demand.enabled
    number = _entity(hass, entry, "number", "demand_minutes")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 30}, blocking=True
    )
    assert manager.demand.minutes == 30
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.demand.enabled and entry.runtime_data.demand.minutes == 30


async def test_waits_for_rooms_read_after_the_order(hass):
    """HA may take 30 min to learn that a room asked: old idles prove nothing."""
    watch, manager = _watch(hass, {"climate.salon": "idle"})
    read = hass.states.get("climate.salon").last_reported.timestamp()
    await watch.async_check(read + 120)  # the order starts after the last reading
    await watch.async_check(read + 120 + 25 * 60)
    assert manager.safestop.cycles == []
    assert "actualice las estancias" in watch.status
    watch.rooms_read = lambda zones: read + 120 + 26 * 60  # new data, still idle
    await watch.async_check(read + 120 + 27 * 60)
    assert len(manager.safestop.cycles) == 1


async def test_old_order_is_not_judged(hass):
    watch, manager = _watch(hass, {"climate.salon": "idle"})
    watch.order_age = lambda: 1800.0
    await watch.async_check(100_000.0)
    await watch.async_check(100_000.0 + 3600)
    assert manager.safestop.cycles == []
    assert "Sin órdenes del Tado" in watch.status


async def test_offline_room_does_not_count_as_read(hass):
    watch, _ = _watch(hass, {"climate.cuarto": None})
    assert watch.rooms_read({"climate.cuarto": None}) == 0.0
