"""Tado ↔ boiler communication monitor. It warns and prepares; it never writes."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.smart_condens import comms
from custom_components.smart_condens import const as c

R = comms.Reading


@pytest.mark.parametrize(
    ("reading", "issue"),
    [
        (R(55, 55, 30, 55), comms.OK),
        (R(72.5, 55, 30, 55), comms.OK),  # the boiler caps at d.71: expected
        (R(40, 40, 30, 55), comms.OK),
        (R(55, 55, 16 * 60, 55), comms.SILENT),
        (R(None, 55, None, 55), comms.SILENT),
        (R(None, None, None, 55), comms.EBUSD),
        (R(60, 40, 30, 70), comms.NOT_FOLLOWED),
        (R(10, 40, 30, 55), comms.OK),  # not asking for heat: nothing to compare
    ],
)
def test_classify(reading, issue):
    assert comms.classify(reading, True) == issue


def test_unconfigured_wins():
    assert comms.classify(R(None, None, None, None), False) == comms.UNCONFIGURED


def test_expected_is_never_above_the_cap():
    assert comms.expected(72.5, 55) == 55
    assert comms.expected(50, 55) == 50
    assert comms.expected(50, None) == 50


class FakeBoiler:
    def __init__(self, flow_max="55", pump="auto", allow_write=True):
        self.allow_write = allow_write
        self.values = {"flow_max": flow_max, "pump": pump}
        self.proposed = {"flow_max": None, "pump": None}
        self.prepared: list[str] = []
        self.status = ""

    async def async_refresh(self):
        pass

    async def async_prepare(self, key):
        self.prepared.append(f"{key}={self.proposed[key]}")


def _manager(hass, boiler=None, **cfg):
    sent = []

    async def send(text):
        sent.append(text)

    manager = SimpleNamespace(
        hass=hass,
        cfg={c.CONF_FLOW_REQUESTED: "sensor.asked", c.CONF_FLOW_APPLIED: "sensor.used"}
        | cfg,
        boiler=boiler or FakeBoiler(),
        async_notify=lambda: None,
        async_send=send,
    )
    manager.sent = sent
    return manager


async def test_silence_warns_once_and_says_when_back(hass):
    manager = _manager(hass)
    watch = comms.Comms(manager)
    hass.states.async_set("sensor.asked", "55")
    hass.states.async_set("sensor.used", "55")
    await watch.async_check()
    assert watch.issue == comms.OK and not manager.sent
    # The Tado stops talking: the last report is 20 minutes old.
    old = time.time() - 20 * 60
    watch._read = lambda: (comms.Reading(55, 55, time.time() - old, 55), True)
    await watch.async_check()
    await watch.async_check()
    assert watch.issue == comms.SILENT
    assert len(manager.sent) == 1 and "ninguna orden" in manager.sent[0]
    # Back to normal, and fine for five minutes.
    watch._read = lambda: (comms.Reading(55, 55, 30, 55), True)
    await watch.async_check()
    assert len(manager.sent) == 1
    watch._ok_since = time.time() - 6 * 60
    await watch.async_check()
    assert len(manager.sent) == 2 and "correcta" in manager.sent[1]


async def test_mismatch_needs_ten_minutes(hass):
    manager = _manager(hass)
    watch = comms.Comms(manager)
    watch._read = lambda: (comms.Reading(60, 40, 30, 70), True)
    await watch.async_check()
    assert watch.issue == comms.NOT_FOLLOWED and not manager.sent
    watch._since = time.time() - 11 * 60
    await watch.async_check()
    assert len(manager.sent) == 1 and "no aplica" in manager.sent[0]


async def test_menu_only_warns_by_default(hass):
    manager = _manager(hass)
    watch = comms.Comms(manager)
    with pytest.raises(HomeAssistantError):
        await watch.async_apply()
    assert manager.boiler.prepared == []


async def test_safe_values_are_prepared_one_at_a_time(hass):
    manager = _manager(hass, FakeBoiler(flow_max="55", pump="auto"))
    watch = comms.Comms(manager)
    watch.action, watch.safe_flow, watch.safe_pump = "safe", 50, "70"
    await watch.async_apply()
    assert manager.boiler.prepared == ["flow_max=50"]
    manager.boiler.values["flow_max"] = "50"
    await watch.async_apply()
    assert manager.boiler.prepared[-1] == "pump=70"
    manager.boiler.values["pump"] = "70"
    await watch.async_apply()
    assert len(manager.boiler.prepared) == 2


async def test_safe_values_need_write_and_a_readable_boiler(hass):
    watch = comms.Comms(_manager(hass, FakeBoiler(allow_write=False)))
    watch.action = "safe"
    with pytest.raises(HomeAssistantError):
        await watch.async_apply()
    manager = _manager(hass, FakeBoiler(flow_max=None, pump=None))
    watch = comms.Comms(manager)
    watch.action = "safe"
    with pytest.raises(HomeAssistantError):
        await watch.async_apply()
    assert manager.boiler.prepared == []


def test_panel_has_the_comunication_section():
    from collections import defaultdict

    from custom_components.smart_condens.panel import HOUSE_KEYS, build_panel

    house = {k: f"{p}.sc_{k}" for k, p in HOUSE_KEYS.items()}
    sources = {"flow": "sensor.f", "flow_requested": "sensor.a"}
    for write in (True, False):
        panel = build_panel(house, [], sources, defaultdict(lambda: "sc:x"), write)
        view = next(v for v in panel["views"] if v["path"] == "caldera")
        titles = [s["cards"][0]["heading"] for s in view["sections"]]
        assert "Comunicación" in titles


async def test_repeated_order_heard_on_the_bus_is_not_silence(hass):
    """Home Assistant does not record a repeated order; the sniffer hears it."""
    manager = _manager(hass)
    watch = comms.Comms(manager)
    manager.sniffer = SimpleNamespace(_summary={"SetMode": {"seen": time.time() - 20}})
    assert watch._heard("SetMode") < 60
    manager.sniffer = SimpleNamespace(_summary={})
    assert watch._heard("SetMode") is None


def test_display_setting_caps_what_is_expected():
    """Asked 68.5 with d.71 at 75 and the display at 55: applying 55 is right."""
    manager = SimpleNamespace(
        boiler=SimpleNamespace(values={"flow_max": "75"}, hidden_limit=None),
        flow_set=55.0,
    )
    watch = comms.Comms(manager)
    assert watch._cap() == 55
    assert not comms.mismatch(comms.Reading(68.5, 55, 20, watch._cap()))
    manager.boiler.hidden_limit = 55.0
    manager.flow_set = 70.0
    assert watch._cap() == 55
    manager.boiler = SimpleNamespace(values={"flow_max": None}, hidden_limit=None)
    assert watch._cap() is None
    # d.71 not read since the restart, but the limit was measured on the bus
    manager.boiler.measured = 52.0
    assert watch._cap() == 52
