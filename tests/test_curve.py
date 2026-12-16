"""Weather curve and Bridge warning. The curve only proposes; nothing is written."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from custom_components.smart_condens import bridge, curve
from custom_components.smart_condens import const as c

NOW = 1_800_000_000.0
HOUR = 3600.0


def _samples(value: float, hours: float = 6, step: float = 300) -> list[list[float]]:
    count = int(hours * HOUR / step)
    return [[NOW - i * step, value] for i in range(count)]


@pytest.mark.parametrize(
    ("outdoor", "flow"),
    [(5, 55), (0, 60), (-3, 63), (-10, 65), (10, 50), (15, 45), (25, 45)],
)
def test_target_flow(outdoor, flow):
    assert curve.target_flow(outdoor) == flow


def test_mean_needs_fresh_and_enough_data():
    assert curve.outdoor_mean([], NOW) is None
    assert curve.outdoor_mean(_samples(4, hours=1), NOW) is None  # too short
    old = [[t - 2 * HOUR, v] for t, v in _samples(4)]
    assert curve.outdoor_mean(old, NOW) is None  # stale
    assert curve.outdoor_mean(_samples(4), NOW) == pytest.approx(4)


def test_decide_proposes_only_with_real_difference():
    assert curve.decide(55, 4.0, [], NOW).value is None  # 55 vs 56: too close
    assert curve.decide(55, -3.0, [], NOW).value == 63
    assert curve.decide(55, 14.0, [], NOW).value == 46


def test_decide_never_without_data_or_current_value():
    assert curve.decide(55, None, [], NOW).value is None
    assert curve.decide(None, -3.0, [], NOW).value is None


def test_decide_respects_spacing_and_daily_limit():
    assert curve.decide(55, -3.0, [NOW - 2 * HOUR], NOW).value is None
    assert curve.decide(55, -3.0, [NOW - 7 * HOUR], NOW).value == 63
    busy = [NOW - 7 * HOUR, NOW - 13 * HOUR, NOW - 20 * HOUR]
    assert curve.decide(55, -3.0, busy, NOW).value is None


@pytest.mark.parametrize(
    ("state", "down"),
    [
        ("on", False),
        ("connected", False),
        ("off", True),
        ("unavailable", True),
        ("unknown", True),
        (None, True),
    ],
)
def test_bridge_states(state, down):
    assert bridge.is_down(state) is down


# --- the classes, with a stand-in manager (no full Home Assistant setup) -------
class FakeBoiler:
    allow_write = True

    def __init__(self):
        self.values = {"flow_max": "55"}
        self.proposed = {"flow_max": None}
        self.on_applied = None
        self.reads = 0
        self.knob = None

    async def async_refresh(self):
        self.reads += 1


def _manager(hass, **cfg):
    sent = []

    async def send(text):
        sent.append(text)

    manager = SimpleNamespace(
        hass=hass,
        cfg=cfg,
        boiler=FakeBoiler(),
        async_notify=lambda: None,
        async_schedule_save=lambda: None,
        async_send=send,
    )
    manager.sent = sent
    return manager


async def test_curve_proposes_but_never_writes(hass):
    manager = _manager(hass, **{c.CONF_CURVE: True})
    cur = curve.Curve(manager)
    now = time.time()
    cur.samples = [[now - i * 300, -3.0] for i in range(72)]
    await cur.async_step()
    assert manager.boiler.reads == 1  # asked the boiler, did not write
    assert manager.boiler.proposed["flow_max"] == "63"
    assert cur.proposal["value"] == 63
    # The same proposal is not repeated.
    await cur.async_step()
    assert manager.boiler.reads == 2
    assert cur.status.startswith("Exterior medio")
    # Only after the boiler confirmed the value does the change count.
    manager.boiler.on_applied("flow_max", "63")
    assert len(cur.changes) == 1
    assert cur.proposal is None


async def test_curve_off_or_write_disabled_does_nothing(hass):
    manager = _manager(hass)
    cur = curve.Curve(manager)
    cur.samples = [[time.time() - i * 300, -3.0] for i in range(72)]
    await cur.async_step()
    assert manager.boiler.proposed["flow_max"] is None
    manager.cfg[c.CONF_CURVE] = True
    manager.boiler.allow_write = False
    await cur.async_step()
    assert manager.boiler.proposed["flow_max"] is None
    assert manager.boiler.reads == 0


async def test_bridge_warns_once_and_says_when_back(hass):
    manager = _manager(hass, **{c.CONF_BRIDGE: "binary_sensor.bridge"})
    watch = bridge.BridgeWatch(manager)
    hass.states.async_set("binary_sensor.bridge", "on")
    await watch.async_check()
    assert not manager.sent
    hass.states.async_set("binary_sensor.bridge", "unavailable")
    await watch.async_check()
    assert not manager.sent  # not yet ten minutes
    watch.down_since = time.time() - 700
    await watch.async_check()
    await watch.async_check()
    assert len(manager.sent) == 1 and "Bridge de Tado" in manager.sent[0]
    hass.states.async_set("binary_sensor.bridge", "on")
    await watch.async_check()
    assert len(manager.sent) == 2 and "vuelve a comunicar" in manager.sent[1]


def test_outdoor_sensor_must_have_reported_recently():
    now = 100_000.0
    assert curve.sensor_fresh(now - 600, now)
    assert not curve.sensor_fresh(now - curve.SENSOR_MAX_AGE - 1, now)
    assert not curve.sensor_fresh(None, now)


async def test_curve_does_not_propose_above_the_display_setting(hass):
    """With the boiler's display lower than the proposal, d.71 would change nothing."""
    manager = _manager(hass, **{c.CONF_CURVE: True})
    manager.boiler.knob = 55.0
    cur = curve.Curve(manager)
    now = time.time()
    cur.samples = [[now - i * 300, -3.0] for i in range(72)]
    await cur.async_step()
    assert manager.boiler.proposed["flow_max"] is None
    assert cur.proposal is None
    assert "pantalla" in cur.status and "55" in cur.status
