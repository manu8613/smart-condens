"""Safety stop when the Tado Bridge is disconnected. Nothing here touches a bus."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.smart_condens import const as c
from custom_components.smart_condens import safestop as s

SETMODE = {
    "hcmode": {"value": "auto"},
    "flowtempdesired": {"value": 55.0},
    "hwctempdesired": {"value": 48.0},
    "hwcflowtempdesired": {"value": 0.0},
    "ign": {"value": None},
    "disablehc": {"value": 0},
    "disablehwctapping": {"value": 0},
    "disablehwcload": {"value": 0},
    "ign_1": {"value": None},
    "remoteControlHcPump": {"value": 0},
    "releaseBackup": {"value": 0},
    "releaseCooling": {"value": 0},
}


def _fields(**changes):
    data = json.loads(json.dumps(SETMODE))
    data = {k: v for k, v in data.items() if not k.startswith("ign")}
    for key, value in changes.items():
        data[key] = {"value": value}
    return s.parse_fields(json.dumps(data))


def test_states():
    assert s.is_down("off") and s.is_down("disconnected")
    assert not s.is_down("unavailable") and not s.is_down("unknown")  # HA restart
    assert not s.is_down(None) and not s.is_down("on")
    assert s.is_up("on") and not s.is_up("off")


def test_only_disablehc_changes():
    fields = _fields()
    stop = s.build_payload(fields, True)
    assert stop == "auto;55.0;48.0;0.0;1;0;0;0;0;0"
    assert s.build_payload(fields, False) == "auto;55.0;48.0;0.0;0;0;0;0;0;0"


def test_flag_follows_how_ebusd_shows_it():
    fields = _fields(disablehc="no")
    assert s.build_payload(fields, True).split(";")[4] == "yes"


@pytest.mark.parametrize(
    "payload", ["", "not json", json.dumps({"hcmode": {"value": "auto"}}), "[]"]
)
def test_unrecognised_message_sends_nothing(payload):
    fields = s.parse_fields(payload)
    assert fields is None or s.build_payload(fields, True) is None


def test_stopped_reads_the_flag():
    assert s.stopped(_fields(disablehc=1)) is True
    assert s.stopped(_fields(disablehc=0)) is False
    assert s.stopped(_fields(disablehc="yes")) is True
    assert s.stopped(None) is None


def _manager(hass, bridge="binary_sensor.bridge", allow_write=True):
    sent = []

    async def send(text):
        sent.append(text)

    manager = SimpleNamespace(
        hass=hass,
        cfg={c.CONF_BRIDGE: bridge},
        boiler=SimpleNamespace(base="ebusd/bai", allow_write=allow_write),
        async_notify=lambda: None,
        async_schedule_save=lambda: None,
        async_send=send,
    )
    manager.is_on = lambda key: (
        bool(manager.cfg.get(key)) and hass.states.is_state(manager.cfg[key], "on")
    )
    manager.sent = sent
    return manager


def _stop(hass, **kw):
    manager = _manager(hass, **kw)
    stop = s.SafeStop(manager)
    stop.sets: list[bool] = []

    async def fake_set(on):
        stop.sets.append(on)
        return ("comprobado", True)

    stop._set = fake_set
    stop._start_timer = lambda: None
    stop._stop_timer = lambda: None
    return manager, stop


async def test_off_by_default_never_stops(hass):
    _, stop = _stop(hass)
    hass.states.async_set("binary_sensor.bridge", "off")
    stop._down_since = time.time() - 20 * 60
    await stop.async_check()
    assert stop.sets == [] and not stop.held


async def test_waits_two_minutes_then_stops_then_releases(hass):
    manager, stop = _stop(hass)
    stop.enabled = True
    hass.states.async_set("binary_sensor.bridge", "off")
    await stop.async_check()
    assert stop.sets == [] and "se parará" in stop.status and "15 min" in stop.status
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert stop.sets == [True] and stop.held
    assert len(manager.sent) == 1
    await stop.async_check()  # still down: says it again, quietly
    assert stop.sets == [True, True] and len(manager.sent) == 1
    hass.states.async_set("binary_sensor.bridge", "on")
    await stop.async_check()
    assert stop.held  # not yet a minute connected
    stop._up_since = time.time() - 70
    await stop.async_check()
    assert stop.sets[-1] is False and not stop.held
    assert len(manager.sent) == 2


async def test_unavailable_bridge_never_stops(hass):
    _, stop = _stop(hass)
    stop.enabled = True
    hass.states.async_set("binary_sensor.bridge", "unavailable")
    stop._down_since = time.time() - 20 * 60
    await stop.async_check()
    assert stop.sets == []


async def test_held_stop_is_kept_if_bridge_goes_unclear(hass):
    _, stop = _stop(hass)
    stop.enabled, stop.held, stop._held_since = True, True, time.time()
    hass.states.async_set("binary_sensor.bridge", "unavailable")
    await stop.async_check()
    assert stop.held and stop.sets == []


async def test_gives_up_after_six_hours(hass):
    _, stop = _stop(hass)
    stop.enabled, stop.held = True, True
    stop._held_since = time.time() - 7 * 3600
    hass.states.async_set("binary_sensor.bridge", "off")
    stop._down_since = time.time() - 7 * 3600
    await stop.async_check()
    assert stop.sets == [False] and not stop.held


async def test_turning_it_off_releases(hass):
    _, stop = _stop(hass)
    stop.enabled, stop.held, stop._held_since = False, True, time.time()
    hass.states.async_set("binary_sensor.bridge", "off")
    await stop.async_check()
    assert stop.sets == [False] and not stop.held


async def test_failure_is_reported_not_hidden(hass):
    manager, stop = _stop(hass)
    stop.enabled = True

    async def broken(on):
        raise HomeAssistantError("No se envía nada: sin SetMode")

    stop._set = broken
    hass.states.async_set("binary_sensor.bridge", "off")
    stop._down_since = time.time() - 20 * 60
    await stop.async_check()
    assert not stop.held and "No se pudo parar" in stop.status
    assert manager.sent


async def test_write_disabled_sends_nothing(hass):
    stop = s.SafeStop(_manager(hass, allow_write=False))
    with pytest.raises(HomeAssistantError):
        await stop._set(True)


async def test_the_wait_can_be_chosen(hass):
    _, stop = _stop(hass)
    stop.enabled, stop.delay_minutes = True, 20
    hass.states.async_set("binary_sensor.bridge", "off")
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert stop.sets == [] and not stop.held
    stop._down_since = time.time() - 21 * 60
    await stop.async_check()
    assert stop.sets == [True]


def test_delay_is_kept_within_limits_when_loaded(hass):
    stop = s.SafeStop(_manager(hass))
    stop.load({"enabled": True, "delay_minutes": 5000})
    assert stop.delay_minutes == s.DELAY_MAX
    stop.load({"delay_minutes": 0})
    assert stop.delay_minutes == s.DELAY_MIN
    stop.load({})
    assert stop.delay_minutes == s.DELAY_DEFAULT


def test_assemble_from_one_json_message():
    whole = json.dumps({k: v for k, v in SETMODE.items() if not k.startswith("ign")})
    fields = s.assemble({"": whole})
    assert s.build_payload(fields, True) == "auto;55.0;48.0;0.0;1;0;0;0;0;0"


def test_assemble_from_one_topic_per_field():
    topics = {
        "hcmode": "auto",
        "flowtempdesired": "55",
        "hwctempdesired": "48",
        "hwcflowtempdesired": "0",
        "disablehc": "no",
        "disablehwctapping": "no",
        "disablehwcload": "no",
        "remotecontrolhcpump": "no",
        "releasebackup": "no",
        "releasecooling": "no",
    }
    fields = s.assemble(topics)
    assert fields is not None and list(fields) == list(s.ORDER)
    assert s.build_payload(fields, True) == "auto;55;48;0;yes;no;no;no;no;no"
    assert s.stopped(fields) is False


def test_assemble_needs_every_field():
    topics = {"hcmode": "auto", "flowtempdesired": "55", "disablehc": "no"}
    assert s.assemble(topics) is None
    assert s.assemble({}) is None
    assert s.assemble({"": "no es json"}) is None


def test_diagnosis_says_what_is_missing():
    text = s.SafeStop._diagnose("ebusd/bai/SetMode", {})
    assert "no ha publicado nada" in text
    text = s.SafeStop._diagnose("ebusd/bai/SetMode", {"hcmode": "auto"})
    assert "Faltan" in text and "disablehc" in text


async def test_a_failed_stop_is_not_repeated_every_check(hass):
    manager, stop = _stop(hass)
    stop.enabled = True
    calls = []

    async def broken(on):
        calls.append(on)
        raise HomeAssistantError("No se envía nada: sin datos")

    stop._set = broken
    hass.states.async_set("binary_sensor.bridge", "off")
    stop._down_since = time.time() - 20 * 60
    await stop.async_check()
    await stop.async_check()
    await stop.async_check()
    assert len(calls) == 1 and len(manager.sent) == 1
    stop._failed_at = time.time() - 6 * 60  # five minutes passed: try once more
    await stop.async_check()
    assert len(calls) == 2 and len(manager.sent) == 1  # told only once


def test_null_hwcflowtempdesired_is_accepted_and_written_back_as_dash():
    raw = {
        "hcmode": {"value": "auto"},
        "flowtempdesired": {"value": 67.5},
        "hwctempdesired": {"value": 47.0},
        "hwcflowtempdesired": {"value": None},
        "disablehc": {"value": 0},
        "disablehwctapping": {"value": 0},
        "disablehwcload": {"value": 0},
        "remoteControlHcPump": {"value": 0},
        "releaseBackup": {"value": 0},
        "releaseCooling": {"value": 0},
    }
    fields = s.parse_fields(json.dumps(raw))
    assert fields is not None
    assert s.build_payload(fields, True) == "auto;67.5;47.0;-;1;0;0;0;0;0"
    assert s.stopped(fields) is False


def test_null_in_a_core_field_is_still_refused():
    raw = {"hcmode": {"value": None}, "disablehc": {"value": 0}}
    assert s.parse_fields(json.dumps(raw)) is None


async def test_overwritten_stop_is_not_shown_as_stopped(hass):
    _manager, stop = _stop(hass)

    async def pisada(on):
        return ("la caldera lo ha pisado (el Tado sigue mandando)", False)

    stop._set = pisada
    await stop._stop("prueba")
    assert stop.held is True  # keeps trying while the Bridge is down
    assert stop.result == "pisada"
    assert stop.status.startswith("Calefacción NO parada")


async def test_unconfirmed_stop_says_so(hass):
    _, stop = _stop(hass)

    async def sin(on):
        return ("enviado sin comprobar", None)

    stop._set = sin
    await stop._stop("prueba")
    assert stop.result == "sin comprobar"
    assert "sin poder comprobarla" in stop.status


async def test_release_that_does_not_take_keeps_holding(hass):
    _, stop = _stop(hass)
    await stop._stop("prueba")
    assert stop.result == "confirmada"

    async def sigue(on):
        return ("la caldera lo ha pisado (el Tado sigue mandando)", False)

    stop._set = sigue
    await stop._release("prueba")
    assert stop.held is True
    assert stop.status.startswith("No se ha podido soltar")


def test_retained_messages_are_ignored():
    with open(s.__file__) as f:
        assert '"retain", False' in f.read()


PLUG = "switch.receptor"


def _plug_stop(hass, monkeypatch):
    monkeypatch.setattr(s, "CYCLE_OFF_SECONDS", 0)
    manager, stop = _stop(hass)
    manager.cfg[c.CONF_RECEIVER_PLUG] = PLUG
    stop.enabled = True
    calls: list[str] = []

    async def turn(call):
        on = call.service == "turn_on"
        calls.append("on" if on else "off")
        hass.states.async_set(PLUG, "on" if on else "off")

    hass.services.async_register("switch", "turn_on", turn)
    hass.services.async_register("switch", "turn_off", turn)
    hass.states.async_set(PLUG, "on")
    hass.states.async_set("binary_sensor.bridge", "off")
    return manager, stop, calls


async def test_plug_restart_then_cut_then_retry_then_release(hass, monkeypatch):
    _, stop, calls = _plug_stop(hass, monkeypatch)
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert calls == ["off", "on"] and stop.sets == []  # restart first
    assert "esperando" in stop.status
    await stop.async_check()
    assert calls == ["off", "on"] and stop.sets == []  # waiting 10 min
    stop._episode_cycle = time.time() - 11 * 60
    await stop.async_check()
    assert calls[-1] == "off" and stop.receiver_cut and stop.held
    assert stop.sets == [True]
    await stop.async_check()  # still down: keeps saying it, plug stays off
    assert stop.sets == [True, True] and calls[-1] == "off"
    stop._cut_at = time.time() - 61 * 60  # an hour later: try the receiver again
    await stop.async_check()
    assert calls[-1] == "on" and not stop.receiver_cut and stop.held
    assert stop.sets == [True, True]  # no stop while it has its chance
    stop._powered_at = time.time() - 11 * 60  # did not come back
    await stop.async_check()
    assert calls[-1] == "off" and stop.receiver_cut and stop.sets[-1] is True
    stop._cut_at = time.time() - 61 * 60
    await stop.async_check()
    hass.states.async_set("binary_sensor.bridge", "on")  # comes back this time
    await stop.async_check()
    stop._up_since = time.time() - 70
    await stop.async_check()
    assert not stop.held and stop.sets[-1] is False
    assert hass.states.get(PLUG).state == "on"


async def test_plug_restart_at_most_once_an_hour(hass, monkeypatch):
    _, stop, calls = _plug_stop(hass, monkeypatch)
    stop._cycle_at = time.time() - 20 * 60
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert calls == ["off"] and stop.receiver_cut and stop.sets == [True]


async def test_plug_power_comes_back_if_the_stop_fails(hass, monkeypatch):
    _, stop, calls = _plug_stop(hass, monkeypatch)

    async def broken(on):
        raise HomeAssistantError("No se envía nada: sin SetMode")

    stop._set = broken
    stop._cycle_at = time.time()
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert calls == ["off", "on"] and not stop.receiver_cut


async def test_turning_off_gives_power_back(hass, monkeypatch):
    _, stop, calls = _plug_stop(hass, monkeypatch)
    stop._cycle_at = time.time()
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert stop.receiver_cut
    stop.enabled = False
    await stop.async_check()
    assert calls[-1] == "on" and not stop.receiver_cut and not stop.held


async def test_cut_survives_a_restart_of_home_assistant(hass, monkeypatch):
    _, stop, _calls = _plug_stop(hass, monkeypatch)
    stop.load({"enabled": True, "cut": True, "cut_at": time.time()})
    hass.states.async_set(PLUG, "off")
    await stop.async_check()
    assert stop.held and stop.receiver_cut and stop.sets == [True]


async def test_restart_button_needs_a_plug(hass):
    _, stop = _stop(hass)
    with pytest.raises(HomeAssistantError):
        await stop.async_cycle_now()


async def test_burner_still_heating_is_reported(hass):
    manager, stop = _stop(hass)
    manager.cfg[c.CONF_BURNER_HEATING] = "binary_sensor.burner"
    stop.enabled = True
    hass.states.async_set("binary_sensor.bridge", "off")
    hass.states.async_set("binary_sensor.burner", "on")
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert stop.held and stop.burner == "esperando"
    stop._stopped_at = time.time() - 6 * 60
    await stop.async_check()
    assert stop.burner == "encendido" and "SIGUE CALENTANDO" in stop.status
    assert any("SIGUE CALENTANDO" in t for t in manager.sent)
    told = len(manager.sent)
    await stop.async_check()
    assert len(manager.sent) == told  # said once
    hass.states.async_set("binary_sensor.burner", "off")
    await stop.async_check()
    assert stop.burner == "apagado" and "quemador apagado" in stop.status


async def test_hot_water_burn_is_not_a_failure(hass):
    manager, stop = _stop(hass)
    manager.cfg[c.CONF_BURNER_HEATING] = "binary_sensor.burner"
    manager.cfg[c.CONF_BURNER_DHW] = "binary_sensor.dhw"
    stop.enabled = True
    hass.states.async_set("binary_sensor.bridge", "off")
    hass.states.async_set("binary_sensor.burner", "on")
    hass.states.async_set("binary_sensor.dhw", "on")
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    stop._stopped_at = time.time() - 6 * 60
    await stop.async_check()
    assert stop.burner == "apagado"


async def test_without_burner_entity_says_no_data(hass):
    _, stop = _stop(hass)
    stop.enabled = True
    hass.states.async_set("binary_sensor.bridge", "off")
    stop._down_since = time.time() - 16 * 60
    await stop.async_check()
    assert stop.burner == "sin dato"


def _slow_plug(hass, monkeypatch, delay=1.0):
    """A plug that reports its new state a moment after the order, like Zigbee."""
    monkeypatch.setattr(s, "CYCLE_OFF_SECONDS", 0)
    manager, stop = _stop(hass)
    manager.cfg[c.CONF_RECEIVER_PLUG] = PLUG
    calls: list[str] = []
    stop.pending = []

    async def turn(call):
        on = call.service == "turn_on"
        calls.append("on" if on else "off")
        stop.pending.append(
            hass.loop.call_later(delay, hass.states.async_set, PLUG, "on" if on else "off")
        )

    hass.services.async_register("switch", "turn_on", turn)
    hass.services.async_register("switch", "turn_off", turn)
    hass.states.async_set(PLUG, "on")
    return stop, calls


async def test_slow_plug_restart_is_confirmed(hass, monkeypatch):
    stop, calls = _slow_plug(hass, monkeypatch)
    assert await stop._cycle("prueba") is True
    assert calls == ["off", "on"]
    assert hass.states.get(PLUG).state == "on"


async def test_plug_that_never_reports_still_gets_power_back(hass, monkeypatch):
    monkeypatch.setattr(s, "POWER_CONFIRM_SECONDS", 1)
    stop, calls = _slow_plug(hass, monkeypatch, delay=5.0)
    before = time.time()
    assert await stop._cycle("prueba") is False
    assert calls[-1] == "on"  # never left without power
    assert stop._cycle_at >= before  # and it counts for the hourly limit
    for handle in stop.pending:
        handle.cancel()
