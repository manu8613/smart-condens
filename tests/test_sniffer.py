"""Sniffer: only listens. These tests never touch a bus or a network."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from custom_components.smart_condens import sniffer as sn


def _sniffer():
    manager = SimpleNamespace(
        cfg={},
        hass=None,
        boiler=SimpleNamespace(base="ebusd/bai"),
        async_notify=lambda: None,
    )
    s = sn.Sniffer(manager)
    s._poke = lambda: None  # no timers in unit tests
    return s


def _msg(topic, payload):
    return SimpleNamespace(topic=topic, payload=payload)


def test_values_of_json_and_plain():
    data = json.dumps({"hcmode": {"value": "auto"}, "flowtempdesired": {"value": 55}})
    assert sn.values_of(data) == {"hcmode": "auto", "flowtempdesired": "55"}
    assert sn.values_of("21.5") == {"": "21.5"}
    wrapped = json.dumps({"fields": {"a": {"value": 1}}})
    assert sn.values_of(wrapped) == {"a": "1"}


def test_changes_text():
    assert sn.changes({"a": "1"}, {"a": "2"}) == "a 1→2"
    assert sn.changes({"a": "1"}, {"a": "1"}) == ""
    assert sn.changes(None, {"a": "1"}).startswith("primer valor")


def test_controller_changes_make_rows_and_heartbeat_does_not_repeat():
    s = _sniffer()
    topic = "ebusd/bai/SetMode"
    s._on_message(_msg(topic, json.dumps({"flowtempdesired": {"value": 55}})))
    s._on_message(_msg(topic, json.dumps({"flowtempdesired": {"value": 55}})))
    s._on_message(_msg(topic, json.dumps({"flowtempdesired": {"value": 50}})))
    rows = [r for r in s.rows if r.kind == "ebus"]
    assert len(rows) == 2
    assert "55→50" in rows[1].detail
    assert s._summary["SetMode"]["count"] == 3


def test_set_and_get_topics_and_other_messages_are_not_rows():
    s = _sniffer()
    s._on_message(_msg("ebusd/bai/SetMode/set", "x"))
    s._on_message(_msg("ebusd/bai/SetMode/get", ""))
    s._on_message(_msg("ebusd/bai/FlowTemp", "45"))
    assert not s.rows
    assert s._summary["FlowTemp"]["count"] == 1


def test_per_field_topics_are_merged():
    s = _sniffer()
    s._on_message(_msg("ebusd/bai/SetMode/hcmode", "auto"))
    s._on_message(_msg("ebusd/bai/SetMode/flowtempdesired", "55"))
    assert "hcmode=auto" in s._summary["SetMode"]["value"]
    assert "flowtempdesired=55" in s._summary["SetMode"]["value"]


def test_signal_loss_and_ebusd_restart():
    s = _sniffer()
    s._on_message(_msg("ebusd/global/signal", "true"))
    s._on_message(_msg("ebusd/global/signal", "false"))
    s._on_message(_msg("ebusd/global/signal", "true"))
    s._on_message(_msg("ebusd/global/uptime", "5000"))
    s._on_message(_msg("ebusd/global/uptime", "10"))
    texts = [r.detail for r in s.rows]
    assert any("PERDIDA" in t for t in texts)
    assert any("recuperada" in t for t in texts)
    assert any("reiniciado" in t for t in texts)


def test_bridge_drop_counts_ebusd_warnings_and_recovers():
    s = _sniffer()
    s.manager.hass = SimpleNamespace()
    s.add("ebusd", "registro", "arbitration lost")
    calls = []
    sn.async_call_later = lambda hass, delay, cb: calls.append(delay)
    s.bridge_changed("disconnected")
    assert calls == list(sn.DIAG_AFTER)
    drop = next(r for r in s.rows if r.kind == "bridge")
    assert "Avisos de ebusd en los 5 min anteriores: 1" in drop.detail
    s.bridge_changed("disconnected")  # no second row for the same drop
    assert len([r for r in s.rows if r.kind == "bridge"]) == 1
    s.bridge_changed("on")
    assert any("Conectado de nuevo" in r.detail for r in s.rows)
    assert "1 caídas del Bridge" in s.status()


def test_unavailable_is_not_a_drop():
    s = _sniffer()
    s.bridge_changed("unavailable")
    s.bridge_changed(None)
    assert not s.rows


def test_interpret_points_at_the_cause():
    assert "internet" in sn.interpret(True, False, False)
    assert "no responde en la red" in sn.interpret(False, True, True)
    assert "nube de Tado" in sn.interpret(True, True, False)
    assert "entre el Bridge y la nube" in sn.interpret(True, True, True)
    assert "IP del Bridge" in sn.interpret(None, True, True)


def test_filter_and_table_limits():
    s = _sniffer()
    for i in range(sn.MAX_ROWS + 50):
        s.add("ebus", "SetMode", f"cambio {i}")
    s.add("ebusd", "registro", "timeout")
    assert len(s.rows) == sn.MAX_ROWS
    assert len(s.table()) == sn.SHOWN_ROWS
    s.filter = "errors"
    assert [r["mensaje"] for r in s.table()] == ["registro"]
    s.filter = "network"
    assert s.table() == []


def test_pipes_cannot_break_the_table():
    s = _sniffer()
    s.add("ebusd", "a|b", "x|y\nz")
    row = s.table()[0]
    assert "|" not in row["mensaje"] + row["detalle"] and "\n" not in row["detalle"]


def test_storage_round_trip():
    s = _sniffer()
    s.add("ebus", "SetMode", "d")
    s.filter = "tado"
    t = _sniffer()
    t.load(s.as_dict())
    assert t.filter == "tado" and len(t.rows) == 1
    assert abs(t.rows[0].t - time.time()) < 5


def test_no_sniffer_code_publishes_anything():
    with open(sn.__file__) as f:
        text = f.read()
    for forbidden in ("async_publish", "writer.write", "sendall", "/set"):
        assert forbidden not in text
