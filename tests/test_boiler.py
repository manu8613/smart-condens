"""Boiler changes: nothing is sent without a prepared and confirmed change."""

from __future__ import annotations

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

from custom_components.smart_condens import const as c
from custom_components.smart_condens.boiler import (
    PARAMS,
    normalize,
    parse_payload,
    plausible,
)

from .conftest import make_entry
from .test_init import _entity, _setup


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT test client keeps a periodic timer of its own."""
    return True


def test_payloads():
    assert parse_payload("65.00") == "65"
    assert parse_payload('{"value": {"value": 65}}') == "65"
    assert parse_payload('{"0": {"name": "", "value": "_70"}}') == "70"
    assert parse_payload("auto") == "auto"
    assert parse_payload('{"value": {"value": null}}') is None
    assert parse_payload("") is None
    assert normalize("-") is None
    assert not plausible(PARAMS["flow_max"], "2")
    assert not plausible(PARAMS["pump"], "33")


async def _press(hass, entry, key, user):
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity(hass, entry, "button", key)},
        blocking=True,
        context=Context(user_id=user.id if user else None),
    )


async def _propose(hass, entry, value):
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _entity(hass, entry, "number", "new_flow_max"), "value": value},
        blocking=True,
    )


async def test_change_needs_prepare_and_confirm(hass, ebusd, hass_admin_user):
    entry = make_entry()
    manager = await _setup(hass, entry)
    pending = _entity(hass, entry, "sensor", "boiler_pending")

    with pytest.raises(HomeAssistantError):  # nothing prepared
        await _press(hass, entry, "confirm_change", hass_admin_user)
    await _propose(hass, entry, 60)
    assert ebusd.sent == []  # choosing a value talks to nobody

    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    assert ebusd.writes() == []
    warning = hass.states.get(pending).attributes["warning"]
    assert "**65 °C** a **60 °C**" in warning and "d.71" in warning

    await _press(hass, entry, "confirm_change", hass_admin_user)
    assert ebusd.writes() == [("ebusd/bai/FlowsetHcMax/set", "60")]
    assert manager.boiler.status.startswith("Aplicado y comprobado")
    assert hass.states.get(pending).state == "none"

    with pytest.raises(HomeAssistantError):  # a confirmation is used once
        await _press(hass, entry, "confirm_change", hass_admin_user)
    await _propose(hass, entry, 55)
    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    with pytest.raises(HomeAssistantError, match="Espera"):
        await _press(hass, entry, "confirm_change", hass_admin_user)
    assert len(ebusd.writes()) == 1


async def test_echo_is_not_proof(hass, ebusd, hass_admin_user):
    entry = make_entry()
    manager = await _setup(hass, entry)
    ebusd.ignore_writes = True
    await _propose(hass, entry, 60)
    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    await _press(hass, entry, "confirm_change", hass_admin_user)
    assert manager.boiler.status.startswith("NO aplicado")


async def test_only_an_administrator_by_hand(
    hass, ebusd, hass_admin_user, hass_read_only_user
):
    entry = make_entry()
    await _setup(hass, entry)
    await _propose(hass, entry, 60)
    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    for user in (None, hass_read_only_user):
        with pytest.raises(HomeAssistantError):
            await _press(hass, entry, "confirm_change", user)
    assert ebusd.writes() == []


async def test_aborts(hass, ebusd, hass_admin_user):
    entry = make_entry()
    manager = await _setup(hass, entry)

    ebusd.silent = True
    await _propose(hass, entry, 60)
    with pytest.raises(HomeAssistantError, match="No se puede leer"):
        await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    ebusd.silent = False

    with pytest.raises(HomeAssistantError, match="ya está"):
        await _propose(hass, entry, 65)
        await _press(hass, entry, "prepare_flow_max", hass_admin_user)

    # The boiler changed between prepare and confirm: nothing is sent.
    await _propose(hass, entry, 60)
    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    ebusd.registers["FlowsetHcMax"] = "55"
    await _press(hass, entry, "confirm_change", hass_admin_user)
    assert manager.boiler.status.startswith("No enviado")

    # Expired, then cancelled.
    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    manager.boiler.pending.expires = 0
    with pytest.raises(HomeAssistantError, match="caducado"):
        await _press(hass, entry, "confirm_change", hass_admin_user)
    await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    await _press(hass, entry, "cancel_change", hass_admin_user)
    assert manager.boiler.pending is None
    assert ebusd.writes() == []


async def test_pump_and_read(hass, ebusd, hass_admin_user):
    entry = make_entry()
    manager = await _setup(hass, entry)
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert manager.boiler.values == {"flow_max": "65", "pump": "70"}
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _entity(hass, entry, "select", "new_pump"), "option": "auto"},
        blocking=True,
    )
    await _press(hass, entry, "prepare_pump", hass_admin_user)
    await _press(hass, entry, "confirm_change", hass_admin_user)
    assert ebusd.writes() == [("ebusd/bai/PumpPowerDesired/set", "auto")]


async def test_writing_disabled(hass, ebusd, hass_admin_user):
    entry = make_entry(**{c.CONF_ALLOW_WRITE: False})
    await _setup(hass, entry)
    await _propose(hass, entry, 60)
    with pytest.raises(HomeAssistantError, match="desactivada"):
        await _press(hass, entry, "prepare_flow_max", hass_admin_user)
    assert ebusd.sent == []


async def test_pump_under_its_other_name_uses_codes(hass, ebusd, hass_admin_user):
    """bai.0010011701 (HW 5502) names d.14 PumpspeedDesired and stores 0-5."""
    ebusd.registers = {"FlowsetHcMax": "75", "PumpspeedDesired": "5"}
    entry = make_entry()
    manager = await _setup(hass, entry)
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert manager.boiler.values == {"flow_max": "75", "pump": "100"}
    assert manager.boiler.source["pump"] == "PumpspeedDesired"
    assert not manager.boiler.read_only("pump")
    # the next read goes straight to the name that answered
    ebusd.sent.clear()
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert [t for t, _ in ebusd.sent if "Pump" in t] == [
        "ebusd/bai/PumpspeedDesired/get"
    ]
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _entity(hass, entry, "select", "new_pump"), "option": "60"},
        blocking=True,
    )
    await _press(hass, entry, "prepare_pump", hass_admin_user)
    assert "PumpspeedDesired" in manager.boiler.warning
    await _press(hass, entry, "confirm_change", hass_admin_user)
    assert ebusd.writes() == [("ebusd/bai/PumpspeedDesired/set", "2")]
    assert ebusd.registers["PumpspeedDesired"] == "2"
    assert manager.boiler.values["pump"] == "60"
    assert "Aplicado y comprobado" in manager.boiler.status


async def test_unrecognised_answer_is_shown(hass, ebusd, hass_admin_user):
    ebusd.registers = {"FlowsetHcMax": "75", "PumpspeedDesired": "9"}
    entry = make_entry()
    manager = await _setup(hass, entry)
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert manager.boiler.values["pump"] is None
    assert "PumpspeedDesired = 9" in manager.boiler.status


def _age_candidate(manager):
    applied, since = manager.boiler._candidate
    manager.boiler._candidate = (applied, since - 91)


async def test_ramp_is_not_a_limit(hass, ebusd):
    """Going up, the boiler is one message behind: that must not touch the note."""
    manager = await _setup(hass, make_entry())
    manager.flow_set = 52
    for asked, applied in ((36, 30.5), (42, 35.5), (47, 42), (52, 47)):
        manager.sniffer._last["SetMode"] = {"flowtempdesired": str(asked)}
        manager.sniffer._last["FlowTempDesired"] = {"value": str(applied)}
        manager.boiler.check_limit()
        if manager.boiler._candidate:
            manager.boiler._candidate = (
                manager.boiler._candidate[0], manager.boiler._candidate[1] - 25
            )
    assert manager.boiler.measured is None and manager.flow_set == 52
    # a silent bus is not compared at all
    manager.sniffer._summary["FlowTempDesired"] = {"seen": 1.0}
    assert manager._flow_orders() == (None, None)


async def test_measured_limit_below_d71(hass, ebusd, hass_admin_user):
    """The boiler applies 55 while asked 75 with d.71 at 75: another limit, measured."""
    ebusd.registers["FlowsetHcMax"] = "75"
    ebusd.registers["FlowSetPotmeter"] = "49.25"  # as seen on a real boiler
    entry = make_entry()
    manager = await _setup(hass, entry)
    manager.flow_set = 55
    manager.sniffer._last["SetMode"] = {"hcmode": "auto", "flowtempdesired": "75.0"}
    manager.sniffer._last["FlowTempDesired"] = {"value": "55.00"}
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert manager.boiler.measured is None  # seen once: not a limit yet
    _age_candidate(manager)
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert manager.boiler.knob == 49.25  # shown, never used
    assert manager.boiler.measured == 55
    assert manager.boiler.limit == 55 and manager.boiler.hidden_limit == 55
    assert manager.flow_set == 55
    assert "otro límite" in manager.boiler.status
    state = hass.states.get(_entity(hass, entry, "sensor", "boiler_limit"))
    assert float(state.state) == 55 and state.attributes["note"]
    # asked for less than the limit: nothing learned, nothing lost
    manager.sniffer._last["SetMode"]["flowtempdesired"] = "45.0"
    manager.sniffer._last["FlowTempDesired"] = {"value": "45.00"}
    manager.boiler.check_limit()
    assert manager.boiler.measured == 55
    # the boiler goes above it: it was not a limit any more
    manager.sniffer._last["SetMode"]["flowtempdesired"] = "70.0"
    manager.sniffer._last["FlowTempDesired"] = {"value": "70.00"}
    manager.boiler.check_limit()
    assert manager.boiler.measured is None and manager.boiler.limit == 75


async def test_without_measure_the_note_is_kept(hass, ebusd, hass_admin_user):
    entry = make_entry()
    manager = await _setup(hass, entry)
    manager.flow_set = 52
    manager.boiler.set_knob("abc")
    manager.boiler.set_knob(150)
    assert manager.boiler.knob is None
    await _press(hass, entry, "read_boiler", hass_admin_user)
    assert manager.boiler.measured is None
    assert manager.boiler.limit == 65  # d.71 alone
    assert manager.flow_set == 52  # a hand-written note is not overwritten
    assert manager.boiler.limit_note == ""
