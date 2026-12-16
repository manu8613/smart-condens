"""Boiler counters (hours, starts, energy...) read once a week.

ebusd's Home Assistant integration polls every message it publishes, so the bus
is kept busy re-reading counters that change slowly. The idea is to leave only
live data (flow, return, setpoint, hot water, flame...) in ebusd's filter and ask
for the counters here, one by one, once a week. ebusd answers a "get" for any
message it knows, even one left out of its filter.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .sniffer import values_of

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

# Names from ebusd-configuration (vaillant, bai). A model without one of them just
# does not answer it; nothing else happens.
MESSAGES = (
    "HcHours",
    "HwcHours",
    "HcStarts",
    "HwcStarts",
    "PumpHours",
    "HcPumpStarts",
    "FanHours",
    "FanStarts",
    "ValveStarts",
    "CounterStartattempts1",
    "CounterStartattempts2",
    "AverageIgnitiontime",
    "MinIgnitiontime",
    "MaxIgnitiontime",
    "DeactivationsIFC",
    "DeactivationsTemplimiter",
    "HoursTillService",
    "PrEnergySumHc1",
    "PrEnergyCountHc1",
    "PrEnergySumHwc1",
    "PrEnergyCountHwc1",
)
EVERY = 7 * 86400
ANSWER_TIMEOUT = 10
GAP = 2  # seconds between two questions, so the bus is never busy for long
RETRY = 3600  # nothing answered (ebusd or MQTT down): try again in an hour


class Counters:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.values: dict[str, str] = {}
        self.missing: list[str] = []
        self.last_run = 0.0
        self.running = False

    def load(self, data: dict[str, Any]) -> None:
        self.values = {str(k): str(v) for k, v in data.get("values", {}).items()}
        self.missing = [str(m) for m in data.get("missing", [])]
        self.last_run = float(data.get("last_run", 0.0))

    def as_dict(self) -> dict[str, Any]:
        return {
            "values": self.values,
            "missing": self.missing,
            "last_run": self.last_run,
        }

    def due(self, now: float) -> bool:
        return not self.running and now - self.last_run >= EVERY

    def _mqtt_ready(self) -> bool:
        hass = getattr(self.manager, "hass", None)
        if hass is None:
            return True  # tests without Home Assistant
        return any(
            e.state is ConfigEntryState.LOADED
            for e in hass.config_entries.async_entries("mqtt")
        )

    async def async_maybe_run(self) -> None:
        if self.due(time.time()) and self._mqtt_ready():
            await self.async_run()

    async def async_run(self) -> None:
        """Ask ebusd for each counter, one at a time."""
        if self.running:
            return
        self.running = True
        self.manager.async_notify()
        values: dict[str, str] = {}
        missing: list[str] = []
        try:
            for name in MESSAGES:
                answer = await self._ask(name)
                if answer is None:
                    missing.append(name)
                else:
                    values[name] = answer
                await asyncio.sleep(GAP)
        finally:
            self.running = False
        now = time.time()
        if values:
            self.values = values
            self.last_run = now
        else:
            self.last_run = now - EVERY + RETRY
        self.missing = missing
        self.manager.async_notify()
        self.manager.async_schedule_save()

    async def _ask(self, name: str) -> str | None:
        from homeassistant.components import mqtt

        hass = self.manager.hass
        topic = f"{self.manager.boiler.base}/{name}"
        answer: asyncio.Future[str] = hass.loop.create_future()

        @callback
        def _received(msg: Any) -> None:
            if getattr(msg, "retain", False) or answer.done():
                return  # an old value kept by the broker is not an answer
            if str(msg.payload) != "":
                answer.set_result(str(msg.payload))

        try:
            unsubscribe = await mqtt.async_subscribe(hass, topic, _received)
        except HomeAssistantError:
            return None
        try:
            await mqtt.async_publish(hass, f"{topic}/get", "")
            async with asyncio.timeout(ANSWER_TIMEOUT):
                payload = await answer
        except (TimeoutError, HomeAssistantError):
            return None
        finally:
            unsubscribe()
        return text(payload)

    def status(self) -> str:
        if self.running:
            return "Leyendo los contadores de la caldera…"
        if not self.last_run:
            return "Aún sin leer (se leen una vez a la semana)"
        when = dt_util.as_local(dt_util.utc_from_timestamp(self.last_run))
        return (
            f"Leídos el {when.strftime('%d/%m %H:%M')} · {len(self.values)} contadores"
        )

    def table(self) -> list[dict[str, str]]:
        return [{"nombre": k, "valor": v} for k, v in self.values.items()]


def text(payload: str) -> str:
    """A short text from ebusd's answer (JSON or a plain value)."""
    values = values_of(payload)
    parts = [v if k in ("", "value") else f"{k} {v}" for k, v in values.items()]
    return "; ".join(parts)[:120]
