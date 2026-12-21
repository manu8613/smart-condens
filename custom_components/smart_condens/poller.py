"""Polling on demand: ask ebusd only for what the controller does not ask for.

With ebusd's own polling at its minimum (``--pollinterval=3600``; ebusd refuses 0
together with ``--scanconfig``) the controller (the
Tado) still reads a good part of the boiler on its own, and ebusd publishes those
answers just by listening. This module fills the gaps: every few seconds it picks
ONE message that has not been seen for longer than its interval and asks ebusd for
it with a plain ``get`` (a read, never a write).

- A message the controller has just refreshed is not asked for.
- One question at a time, with a gap between questions.
- Brake: after several unanswered questions in a row it stops for a while, longer
  each time, so a bad link to the adapter does not keep the bus busy.
- It does not ask while the weekly counters are being read.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    messages: tuple[str, ...]
    default: int
    minimum: int
    maximum: int


# Names from ebusd-configuration (vaillant, bai). A model without one of them just
# does not answer it, and after a few tries it is left out until the next restart.
GROUPS = (
    Group("fast", "Llama y estado", ("Flame", "Statenumber"), 30, 10, 600),
    Group("temps", "Ida, retorno y caudal", ("Status01", "HwcWaterflow"), 30, 10, 600),
    Group("pressure", "Presión del agua", ("WaterPressure",), 120, 30, 3600),
    Group("pump", "Bomba y potencia", ("WPPWMPower", "ModulationDesired"), 30, 10, 600),
    Group("knob", "Potenciómetro (sin comprobar)", ("FlowSetPotmeter",), 600, 60, 3600),
)
GROUP_OF = {m: g for g in GROUPS for m in g.messages}

TICK = 5  # seconds between looks at what is due
GAP = 5  # seconds at least between two questions
ANSWER_TIMEOUT = 10
FAILS_TO_BRAKE = 3  # unanswered in a row
BRAKE_FIRST = 300  # seconds
BRAKE_MAX = 1800
GIVE_UP_AFTER = 5  # unanswered in a row for the same message: not offered by ebusd
# A miss only counts against a message while others are being answered: a bad
# link to the adapter must not make it give up messages the boiler does have.
HEALTHY_WINDOW = 180
RETRY_GIVEN_UP = 1800  # a given-up message is tried again every 30 min


class Poller:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.enabled = False
        self.intervals: dict[str, int] = {g.key: g.default for g in GROUPS}
        self.asked: dict[str, float] = {}
        self.misses: dict[str, int] = {}
        self.given_up: dict[str, float] = {}
        self.last_answer = 0.0
        self.history: deque[tuple[float, str, bool]] = deque(maxlen=2000)
        self.fails_in_row = 0
        self.brake_until = 0.0
        self.brake_seconds = BRAKE_FIRST
        self.busy = False
        self._last_question = 0.0
        self._unsub: Any = None
        self._shown: tuple[float | None, ...] = ()

    # -- storage -------------------------------------------------------------
    def load(self, data: dict[str, Any]) -> None:
        self.enabled = bool(data.get("enabled", False))
        for g in GROUPS:
            try:
                value = int(data.get("intervals", {}).get(g.key, g.default))
            except (TypeError, ValueError):
                value = g.default
            self.intervals[g.key] = min(max(value, g.minimum), g.maximum)

    def as_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "intervals": dict(self.intervals)}

    # -- start / stop --------------------------------------------------------
    @callback
    def async_start(self) -> None:
        self._unsub = async_track_time_interval(
            self.manager.hass, self._tick, timedelta(seconds=TICK)
        )

    @callback
    def async_shutdown(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    def set_interval(self, key: str, seconds: int) -> None:
        g = next(g for g in GROUPS if g.key == key)
        self.intervals[key] = min(max(int(seconds), g.minimum), g.maximum)

    # -- choosing what to ask ------------------------------------------------
    def seen(self, name: str) -> float:
        """Last time ebusd published this message, whoever asked for it."""
        item = self.manager.sniffer._summary.get(name)
        return float(item["seen"]) if item else 0.0

    def due(self, now: float) -> str | None:
        """The message most overdue, or None."""
        best, late = None, 0.0
        for name, g in GROUP_OF.items():
            if now - self.given_up.get(name, -RETRY_GIVEN_UP) < RETRY_GIVEN_UP:
                continue
            every = self.intervals[g.key]
            fresh = max(self.seen(name), self.asked.get(name, 0.0))
            over = now - fresh - every
            if over >= 0 and (best is None or over > late):
                best, late = name, over
        return best

    def can_ask(self, now: float) -> str | None:
        """Why not to ask now, or None if it may."""
        if not self.enabled:
            return "apagado"
        if self.busy:
            return "esperando respuesta"
        if self.manager.counters.running:
            return "leyendo los contadores semanales"
        if now < self.brake_until:
            return "frenado"
        if now - self._last_question < GAP:
            return "pausa entre preguntas"
        if not self._mqtt_ready():
            return "MQTT no está listo"
        return None

    def _mqtt_ready(self) -> bool:
        hass = getattr(self.manager, "hass", None)
        if hass is None:
            return True
        return any(
            e.state is ConfigEntryState.LOADED
            for e in hass.config_entries.async_entries("mqtt")
        )

    async def _tick(self, _now: Any = None) -> None:
        self.manager.boiler.check_limit()
        shown = (reading(self.manager, "WPPWMPower"), reading(self.manager, "ModulationDesired"))
        if shown != self._shown:  # the controller refreshed them: move the gauges
            self._shown = shown
            self.manager.async_notify()
        await self.async_step(time.time())

    async def async_step(self, now: float) -> str | None:
        """Ask for at most one message. Returns the one asked, if any."""
        if self.can_ask(now) is not None:
            return None
        name = self.due(now)
        if name is None:
            return None
        self.busy = True
        self._last_question = now
        self.asked[name] = now
        try:
            answered = await self._ask(name)
        finally:
            self.busy = False
        self.record(name, answered, now)
        return name

    def record(self, name: str, answered: bool, now: float) -> None:
        self.history.append((now, name, answered))
        if answered and name == "FlowSetPotmeter":
            item = self.manager.sniffer._last.get(name) or {}
            for value in item.values():
                self.manager.boiler.set_knob(value)
                break
        if answered:
            self.fails_in_row = 0
            self.misses[name] = 0
            self.given_up.pop(name, None)
            self.last_answer = now
            self.brake_seconds = BRAKE_FIRST
        else:
            self.fails_in_row += 1
            if now - self.last_answer <= HEALTHY_WINDOW:
                self.misses[name] = self.misses.get(name, 0) + 1
            if self.misses.get(name, 0) >= GIVE_UP_AFTER:
                self.given_up[name] = now
            if self.fails_in_row >= FAILS_TO_BRAKE:
                self.brake_until = now + self.brake_seconds
                _LOGGER.info(
                    "Sondeo a medida: %s preguntas sin respuesta, freno %s s",
                    self.fails_in_row,
                    self.brake_seconds,
                )
                self.brake_seconds = min(self.brake_seconds * 2, BRAKE_MAX)
                self.fails_in_row = 0
        self.manager.async_notify()

    async def _ask(self, name: str) -> bool:
        """A read through ebusd. True if it published a fresh, valid answer."""
        from homeassistant.components import mqtt

        hass = self.manager.hass
        topic = f"{self.manager.boiler.base}/{name}"
        answer: asyncio.Future[bool] = hass.loop.create_future()

        @callback
        def _received(msg: Any) -> None:
            if getattr(msg, "retain", False) or answer.done():
                return
            payload = str(msg.payload).strip()
            if payload and not payload.upper().startswith("ERR"):
                answer.set_result(True)

        try:
            unsubscribe = await mqtt.async_subscribe(hass, topic, _received)
        except HomeAssistantError:
            return False
        try:
            await mqtt.async_publish(hass, f"{topic}/get", "")
            async with asyncio.timeout(ANSWER_TIMEOUT):
                return await answer
        except (TimeoutError, HomeAssistantError):
            return False
        finally:
            unsubscribe()

    # -- what the panel shows ------------------------------------------------
    def last_hour(self, now: float) -> tuple[int, int]:
        recent = [ok for t, _, ok in self.history if now - t <= 3600]
        return len(recent), sum(recent)

    def status(self) -> str:
        now = time.time()
        if not self.enabled:
            return "Apagado: solo se ve lo que pide el Tado"
        asked, answered = self.last_hour(now)
        text = f"1 h: {asked} preguntas, {answered} contestadas"
        if now < self.brake_until:
            left = int(self.brake_until - now)
            text = f"FRENADO {left // 60} min {left % 60} s por falta de respuesta · " + text
        return text

    def table(self) -> list[dict[str, str]]:
        now = time.time()
        out = []
        for g in GROUPS:
            for name in g.messages:
                seen = self.seen(name)
                asked = self.asked.get(name, 0.0)
                by_us = asked and seen and 0 <= seen - asked <= ANSWER_TIMEOUT + 1
                value = self.manager.sniffer._summary.get(name, {}).get("value", "")
                out.append(
                    {
                        "mensaje": name,
                        "grupo": g.label,
                        "cada": f"{self.intervals[g.key]} s",
                        "visto": _ago(now - seen) if seen else "nunca",
                        "por": "sondeo" if by_us else ("Tado/otros" if seen else "-"),
                        "valor": str(value)[:80],
                        "nota": "no contesta: reintento cada 30 min"
                        if name in self.given_up
                        else "",
                    }
                )
        return out


# -- what the boiler is doing (Statenumber, the S.xx on its display) ---------
ACTIVITY = ("heating", "dhw", "idle", "blocked", "unknown")


def status_code(payload_values: dict[str, str]) -> int | None:
    for value in payload_values.values():
        text = str(value).strip().upper().removeprefix("S.").removeprefix("S")
        try:
            return int(float(text))
        except ValueError:
            continue
    return None


def activity(code: int | None) -> str:
    """Rough meaning of Vaillant's S.xx codes (it varies a little by model)."""
    if code is None:
        return "unknown"
    if 1 <= code <= 8:
        return "heating"
    if 10 <= code <= 17 or 20 <= code <= 24:
        return "dhw"
    if code in (30, 31, 36) or 39 <= code <= 42:
        return "blocked"
    return "idle"


def current_activity(manager: Manager) -> tuple[str, int | None]:
    item = manager.sniffer._last.get("Statenumber")
    code = status_code(item) if item else None
    return activity(code), code


def _ago(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"



def reading(manager: Manager, name: str) -> float | None:
    """Last number ebusd published for a message, whoever asked for it."""
    item = manager.sniffer._last.get(name) or {}
    for value in item.values():
        try:
            return float(str(value).replace(",", "."))
        except ValueError:
            continue
    return None


def pump_speed(manager: Manager) -> float | None:
    """d.15: real speed of the heating pump, %."""
    return reading(manager, "WPPWMPower")


def burner_power(manager: Manager) -> float | None:
    """Modulation the boiler asks of its burner, % (0 with the burner off)."""
    value = reading(manager, "ModulationDesired")
    return None if value is None else max(value, 0.0)
