"""Gauges give way to a note while their entity has no number."""

from custom_components.smart_condens.panel import _gauge


def test_gauge_without_number() -> None:
    gauge, note = _gauge("sensor.x", "Rendimiento ahora", [], empty="Sin dato")
    assert gauge["type"] == "gauge"
    assert note["content"] == "**Rendimiento ahora**\n\nSin dato"
    shown, hidden = gauge["visibility"][0], note["visibility"][0]
    assert shown["state_not"] == hidden["state"] == ["unknown", "unavailable"]
    assert shown["entity"] == hidden["entity"] == "sensor.x"
