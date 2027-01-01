"""Demand watchdog: the boiler heats while no Tado room asks for heat.

Seen in a real installation: with one radiator valve offline, the Tado receiver
kept asking the boiler for 45-75 °C for hours while every other room was idle
(about 14 hours over a weekend). Restarting the receiver (power off 30 s) made it
send a fresh order of 0 °C.

When the order stays at or above HEATING_FROM for the chosen minutes and no
Tado room is heating, the receiver is restarted through the same plug as the
safety stop. It never writes to the boiler.

- Off by default; needs the receiver's plug in the options.
- Only Tado climates (integration tado or tado_ce); a room without data
  (valve offline) cannot clear the alarm, and is named in the warning.
- At most one automatic restart per hour (shared with the safety stop) and
  MAX_PER_DAY a day. Not while the safety stop holds the receiver unpowered.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Callable

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from . import const as c

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

HEATING_FROM = 30.0  # °C asked by the Tado that means "heat"
MINUTES_DEFAULT, MINUTES_MIN, MINUTES_MAX = 20, 10, 180
MAX_PER_DAY = 6
CHECK_SECONDS = 60
GAP = 3600  # same as the safety stop: one automatic restart an hour
TADO = ("tado", "tado_ce")
NOTIFICATION = "smart_condens_demand"
# The Tado repeats its order every ~20 s: an older one says nothing about now.
ORDER_MAX_AGE = 300
# Home Assistant asks the Tado cloud every 5 to 30 minutes, so a room that has just
# asked for heat still shows as idle. Only rooms read this long after the boiler was
# asked for heat can prove that nobody wants it.
ROOMS_AFTER = 60


def heating(state: Any) -> bool | None:
    """True if the zone is heating, False if idle/off, None without data."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    action = state.attributes.get("hvac_action")
    if action is None:
        return None
    return action == "heating"


def judge(requested: float | None, zones: dict[str, bool | None]) -> tuple[bool, str]:
    """(asks with no room heating, explanation)."""
    if requested is None:
        return False, "Sin dato de lo que pide el Tado"
    if requested < HEATING_FROM:
        return False, f"El Tado no pide calefacción ({requested:g} °C)"
    if not zones:
        return False, "No hay estancias de Tado para comparar"
    if any(v is True for v in zones.values()):
        return False, f"El Tado pide {requested:g} °C y hay estancias pidiendo calor"
    if all(v is None for v in zones.values()):
        return False, "Ninguna estancia de Tado da datos"
    return True, f"El Tado pide {requested:g} °C y ninguna estancia pide calor"


class DemandWatch:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.enabled = False
        self.minutes = MINUTES_DEFAULT
        self.status = "Apagado"
        self.log: list[str] = []
        self.restarts: list[float] = []
        self._since: float | None = None
        self.last_zones: dict[str, bool | None] = {}
        self._unsub: Callable[[], None] | None = None

    # -- storage -------------------------------------------------------------
    def load(self, data: dict[str, Any]) -> None:
        self.enabled = bool(data.get("enabled", False))
        try:
            minutes = int(data.get("minutes", MINUTES_DEFAULT))
        except (TypeError, ValueError):
            minutes = MINUTES_DEFAULT
        self.minutes = min(MINUTES_MAX, max(MINUTES_MIN, minutes))
        self.restarts = [float(t) for t in data.get("restarts", [])][-20:]
        self.log = [str(x) for x in data.get("log", [])][-20:]

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "minutes": self.minutes,
            "restarts": self.restarts[-20:],
            "log": self.log[-20:],
        }

    @callback
    def async_start(self) -> None:
        self._unsub = async_track_time_interval(
            self.manager.hass, self._tick, timedelta(seconds=CHECK_SECONDS)
        )

    @callback
    def async_shutdown(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    async def _tick(self, _now: Any = None) -> None:
        await self.async_check(time.time())

    # -- reading -------------------------------------------------------------
    def tado_climates(self) -> list[str]:
        """Climates of the configured rooms that belong to the Tado integration."""
        registry = er.async_get(self.manager.hass)
        out = []
        for room in self.manager.rooms.values():
            eid = room.get(c.CONF_CLIMATE)
            entry = registry.async_get(eid) if eid else None
            if entry is not None and entry.platform in TADO:
                out.append(eid)
        if not out:  # rooms without climates: every Tado climate
            out = [
                e.entity_id
                for e in registry.entities.values()
                if e.domain == "climate" and e.platform in TADO and not e.disabled
            ]
        return sorted(set(out))

    def read(self) -> tuple[float | None, dict[str, bool | None]]:
        hass = self.manager.hass
        asked = self.manager.cfg.get(c.CONF_FLOW_REQUESTED)
        state = hass.states.get(asked) if asked else None
        try:
            requested = float(state.state) if state else None
        except ValueError:
            requested = None
        zones = {eid: heating(hass.states.get(eid)) for eid in self.tado_climates()}
        return requested, zones

    def order_age(self) -> float | None:
        """Seconds since the bus last carried the Tado's order, if known."""
        comms = getattr(self.manager, "comms", None)
        return comms._heard("SetMode") if comms is not None else None

    def rooms_read(self, zones: dict[str, bool | None]) -> float:
        """When Home Assistant last got news from the Tado rooms (timestamp)."""
        times = [0.0]
        for eid, value in zones.items():
            state = self.manager.hass.states.get(eid)
            if value is not None and state is not None:
                times.append(state.last_reported.timestamp())
        return max(times)

    def _names(self, eids: list[str]) -> str:
        hass = self.manager.hass
        names = []
        for eid in eids:
            state = hass.states.get(eid)
            names.append(state.name if state is not None else eid)
        return ", ".join(names)

    # -- checking ------------------------------------------------------------
    async def async_check(self, now: float) -> None:
        if not self.enabled:
            self._since = None
            self.status = "Apagado"
            return
        safestop = self.manager.safestop
        if not safestop.plug:
            self._since = None
            self.status = "Falta el enchufe del receptor en las opciones"
            self.manager.async_notify()
            return
        requested, zones = self.read()
        self.last_zones = zones
        bad, why = judge(requested, zones)
        age = self.order_age()
        if bad and age is not None and age > ORDER_MAX_AGE:
            bad = False
            why = (
                f"Sin órdenes del Tado en el bus desde hace {age / 60:.0f} min: "
                "no se puede saber qué pide"
            )
        if not bad:
            self._since = None
            self.status = why
            self.manager.async_notify()
            return
        self._since = self._since or now
        waited = (now - self._since) / 60
        offline = [eid for eid, v in zones.items() if v is None]
        self.status = f"{why} desde hace {waited:.0f} min"
        if offline:
            self.status += f" · sin datos: {self._names(offline)}"
        if waited < self.minutes:
            self.manager.async_notify()
            return
        if self.rooms_read(zones) < self._since + ROOMS_AFTER:
            self.status += " · esperando a que el Tado actualice las estancias"
            self.manager.async_notify()
            return
        today = [t for t in self.restarts if now - t < 86400]
        if len(today) >= MAX_PER_DAY:
            self.status += f" · ya van {len(today)} reinicios en 24 h: no reinicio más"
            self.manager.async_notify()
            return
        if safestop.receiver_cut:
            self.status += " · la parada tiene el receptor sin corriente"
            self.manager.async_notify()
            return
        if now - safestop._cycle_at < GAP:
            left = (GAP - (now - safestop._cycle_at)) / 60
            self.status += f" · próximo reinicio posible en {left:.0f} min"
            self.manager.async_notify()
            return
        await self._restart(requested, waited, offline, now)

    async def _restart(
        self, requested: float, waited: float, offline: list[str], now: float
    ) -> None:
        safestop = self.manager.safestop
        async with safestop._lock:
            ok = await safestop._cycle("Caldera calentando sin demanda")
        self.restarts.append(now)
        self._since = now  # give the Tado time to send a fresh order
        text = (
            f"El Tado pedía {requested:g} °C a la caldera desde hace {waited:.0f} min "
            "sin que ninguna estancia pidiera calor. "
            + ("Se ha reiniciado el receptor del Tado." if ok else
               "No se ha podido reiniciar el receptor: revisa su enchufe.")
        )
        if offline:
            text += f" Estancias sin datos (válvula sin conexión): {self._names(offline)}."
        self._add_log(text)
        self.status = "Receptor reiniciado: esperando la nueva orden del Tado" if ok else text
        await self._tell(text)
        self.manager.async_schedule_save()
        self.manager.async_notify()

    def _add_log(self, text: str) -> None:
        from homeassistant.util import dt as dt_util

        when = dt_util.now().strftime("%d/%m %H:%M")
        self.log.append(f"{when} {text}")
        self.log = self.log[-20:]

    async def _tell(self, text: str) -> None:
        from homeassistant.components import persistent_notification

        persistent_notification.async_create(
            self.manager.hass,
            text,
            title="Smart Condens: caldera sin demanda",
            notification_id=NOTIFICATION,
        )
        await self.manager.async_send(text)
