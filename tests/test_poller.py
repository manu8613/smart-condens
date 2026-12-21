"""Polling on demand: only reads, one at a time, skipping what the controller refreshed."""

from __future__ import annotations

import ast
import inspect
import time
from types import SimpleNamespace

import pytest

from custom_components.smart_condens import poller as pl

from .conftest import make_entry
from .test_init import _entity, _setup


def _poller(summary=None, last=None, counters_running=False):
    manager = SimpleNamespace(
        boiler=SimpleNamespace(base="ebusd/bai"),
        sniffer=SimpleNamespace(_summary=summary or {}, _last=last or {}),
        counters=SimpleNamespace(running=counters_running),
        async_notify=lambda: None,
        async_schedule_save=lambda: None,
    )
    p = pl.Poller(manager)
    p.enabled = True
    return p


async def _run(p, now, answers):
    asked = []

    async def ask(name):
        asked.append(name)
        return answers.get(name, True)

    p._ask = ask
    await p.async_step(now)
    return asked


def test_off_by_default_and_storage_keeps_limits():
    p = pl.Poller(SimpleNamespace())
    assert not p.enabled
    p.load({"enabled": True, "intervals": {"fast": 1, "temps": "45", "pressure": 99999}})
    assert p.enabled
    assert p.intervals == {
        "fast": 10, "temps": 45, "pressure": 3600, "pump": 30, "knob": 600
    }
    assert p.as_dict()["intervals"]["temps"] == 45
    p.load({})  # an old installation without this section
    assert not p.enabled and p.intervals["fast"] == 30


async def test_skips_what_the_controller_just_refreshed():
    now = 10_000.0
    summary = {
        "Status01": {"seen": now - 5},
        "HwcWaterflow": {"seen": now - 5},
        "Flame": {"seen": now - 5},
        "Statenumber": {"seen": now - 5},
        "WaterPressure": {"seen": now - 500},  # 120 s interval: overdue
        "FlowSetPotmeter": {"seen": now - 5},
        "WPPWMPower": {"seen": now - 5},
        "ModulationDesired": {"seen": now - 5},
    }
    p = _poller(summary)
    assert await _run(p, now, {}) == ["WaterPressure"]


async def test_one_question_at_a_time_and_a_gap_between():
    now = 10_000.0
    p = _poller()
    assert len(await _run(p, now, {})) == 1
    assert await _run(p, now + 1, {}) == []  # GAP
    assert len(await _run(p, now + pl.GAP, {})) == 1


async def test_most_overdue_first():
    now = 10_000.0
    summary = {name: {"seen": now - 40} for name in pl.GROUP_OF}
    summary["Flame"] = {"seen": now - 300}
    p = _poller(summary)
    assert await _run(p, now, {}) == ["Flame"]


async def test_brake_after_silence_and_longer_each_time():
    now = 10_000.0
    p = _poller()
    t = now
    for _ in range(pl.FAILS_TO_BRAKE):
        await _run(p, t, {n: False for n in pl.GROUP_OF})
        t += pl.GAP
    assert p.brake_until > t
    assert p.can_ask(t) == "frenado"
    assert await _run(p, t, {}) == []
    first = p.brake_until - (t - pl.GAP)
    t = p.brake_until + 1
    for _ in range(pl.FAILS_TO_BRAKE):
        await _run(p, t, {n: False for n in pl.GROUP_OF})
        t += pl.GAP
    second = p.brake_until - (t - pl.GAP)
    assert second > first
    # an answer releases the brake for good
    t = p.brake_until + 1
    await _run(p, t, {})
    assert p.fails_in_row == 0 and p.brake_seconds == pl.BRAKE_FIRST


async def test_waits_for_weekly_counters_and_when_off():
    p = _poller(counters_running=True)
    assert await _run(p, 10_000.0, {}) == []
    p = _poller()
    p.enabled = False
    assert await _run(p, 10_000.0, {}) == []


async def test_gives_up_a_message_only_while_others_answer():
    """Misses count only with a healthy bus; a given-up message comes back later."""
    p = _poller()
    t = 10_000.0
    # bad link: nothing answers, nothing is given up (the brake handles it)
    for name in ("Flame",) * 6:
        p.record(name, False, t)
    assert "Flame" not in p.given_up
    # healthy bus: others answer, Flame never does
    for _ in range(pl.GIVE_UP_AFTER):
        p.record("Statenumber", True, t)
        p.record("Flame", False, t)
        t += 10
    assert "Flame" in p.given_up
    assert any(r["nota"] for r in p.table() if r["mensaje"] == "Flame")
    asked = set()
    for _ in range(6):
        asked |= set(await _run(p, t, {}))
        t += pl.GAP
    assert "Flame" not in asked
    # half an hour later it is tried again, and an answer brings it back
    t += pl.RETRY_GIVEN_UP
    p.asked.clear()
    p.manager.sniffer._summary = {n: {"seen": t} for n in pl.GROUP_OF if n != "Flame"}
    assert await _run(p, t, {}) == ["Flame"]
    assert "Flame" not in p.given_up


def test_activity_codes():
    assert pl.status_code({"value": "4"}) == 4
    assert pl.status_code({"": "S.14"}) == 14
    assert pl.status_code({"x": "abc"}) is None
    assert pl.activity(4) == "heating"
    assert pl.activity(14) == "dhw"
    assert pl.activity(0) == "idle"
    assert pl.activity(31) == "blocked"
    assert pl.activity(None) == "unknown"
    p = _poller(last={"Statenumber": {"value": "4"}})
    assert pl.current_activity(p.manager) == ("heating", 4)


def test_only_reads_never_writes():
    """The module may only publish to …/get with an empty payload."""
    tree = ast.parse(inspect.getsource(pl))
    publishes = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "async_publish"
    ]
    assert len(publishes) == 1
    topic, payload = publishes[0].args[1], publishes[0].args[2]
    assert isinstance(topic, ast.JoinedStr) and topic.values[-1].value == "/get"
    assert isinstance(payload, ast.Constant) and payload.value == ""
    assert "/set" not in inspect.getsource(pl)


# -- with Home Assistant and a fake ebusd over MQTT ----------------------------


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT test client keeps a periodic timer of its own."""
    return True


async def test_switch_numbers_and_a_real_read(hass, ebusd):
    ebusd.registers.update(
        {"Flame": "on", "Statenumber": "4", "Status01": "55", "HwcWaterflow": "0",
         "WaterPressure": "1.6"}
    )
    entry = make_entry()
    manager = await _setup(hass, entry)
    switch = _entity(hass, entry, "switch", "poller")
    assert hass.states.get(switch).state == "off"  # nothing changes on update
    await manager.poller.async_step(10_000.0)
    assert ebusd.sent == []

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    number = _entity(hass, entry, "number", "poll_pressure")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 60}, blocking=True
    )
    assert manager.poller.intervals["pressure"] == 60

    asked = await manager.poller.async_step(time.time())
    await hass.async_block_till_done()
    assert asked and ebusd.sent == [(f"ebusd/bai/{asked}/get", "")]
    assert manager.poller.history[-1][2] is True  # answered
    assert manager.poller.seen(asked) > 0  # the sniffer saw the answer
    assert all(not t.endswith("/set") for t, _ in ebusd.sent)

    # Statenumber answered: the boiler activity sensor follows it
    manager.sniffer._last["Statenumber"] = {"value": "14"}
    manager.async_notify()
    await hass.async_block_till_done()
    activity = _entity(hass, entry, "sensor", "boiler_activity")
    assert hass.states.get(activity).state == "dhw"
    assert hass.states.get(_entity(hass, entry, "sensor", "poll_status")).attributes[
        "table"
    ]

    # survives a reload with its settings
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.poller.enabled
    assert entry.runtime_data.poller.intervals["pressure"] == 60


async def test_display_setting_is_passed_to_the_boiler():
    p = _poller(last={"FlowSetPotmeter": {"value": "55.0"}})
    seen = []
    p.manager.boiler.set_knob = seen.append
    p.record("FlowSetPotmeter", True, 10_000.0)
    assert seen == ["55.0"]


def test_pump_speed_and_burner_power():
    p = _poller(last={"WPPWMPower": {"value": "70"}, "ModulationDesired": {"value": "-1.0"}})
    assert pl.pump_speed(p.manager) == 70
    assert pl.burner_power(p.manager) == 0  # burner off reads below zero
    p.manager.sniffer._last["ModulationDesired"] = {"value": "43.5"}
    assert pl.burner_power(p.manager) == 43.5
    p.manager.sniffer._last = {}
    assert pl.pump_speed(p.manager) is None and pl.burner_power(p.manager) is None


async def test_gauges_follow_the_bus(hass, ebusd):
    entry = make_entry()
    manager = await _setup(hass, entry)
    manager.sniffer._last["WPPWMPower"] = {"value": "70"}
    manager.sniffer._last["ModulationDesired"] = {"value": "38.0"}
    await manager.poller._tick()
    await hass.async_block_till_done()
    assert hass.states.get(_entity(hass, entry, "sensor", "pump_speed")).state == "70.0"
    assert hass.states.get(_entity(hass, entry, "sensor", "burner_power")).state == "38.0"
