"""Weekly counters: only reads, one message at a time."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from custom_components.smart_condens import counters as ct


def _counters(monkeypatch):
    monkeypatch.setattr(ct, "GAP", 0)
    manager = SimpleNamespace(
        boiler=SimpleNamespace(base="ebusd/bai"),
        async_notify=lambda: None,
        async_schedule_save=lambda: None,
    )
    return ct.Counters(manager)


def test_due_once_a_week(monkeypatch):
    c = _counters(monkeypatch)
    now = time.time()
    assert c.due(now)
    c.last_run = now - 6 * 86400
    assert not c.due(now)
    c.last_run = now - 7 * 86400 - 1
    assert c.due(now)


def test_text_of_answers():
    assert ct.text(json.dumps({"value": {"value": 1234}})) == "1234"
    assert ct.text("5678") == "5678"
    assert ct.text(json.dumps({"hours": {"value": 3}, "ok": {"value": 1}})) == (
        "hours 3; ok 1"
    )


async def test_run_asks_each_message_once_and_keeps_old_values_on_silence(
    monkeypatch,
):
    c = _counters(monkeypatch)
    asked: list[str] = []

    async def ask(name):
        asked.append(name)
        return None if name == "FanHours" else "7"

    c._ask = ask
    await c.async_run()
    assert asked == list(ct.MESSAGES)
    assert c.missing == ["FanHours"] and c.values["HcHours"] == "7"
    assert not c.due(time.time())

    async def silent(name):
        return None

    c._ask = silent
    await c.async_run()
    assert c.values["HcHours"] == "7"  # nothing answered: keep last week's
    assert c.due(time.time() + ct.RETRY + 1)  # and try again in an hour


def test_storage_round_trip(monkeypatch):
    c = _counters(monkeypatch)
    c.values, c.missing, c.last_run = {"HcHours": "7"}, ["FanHours"], 123.0
    d = _counters(monkeypatch)
    d.load(c.as_dict())
    assert d.values == c.values and d.missing == c.missing and d.last_run == 123.0


def test_counters_never_write():
    with open(ct.__file__) as f:
        text = f.read()
    assert "/set" not in text and "/get" in text
