"""Weather curve for the boiler's maximum flow temperature (d.71).

It only PROPOSES a value. Writing still goes through boiler.py: an administrator
prepares and confirms by hand, and the boiler is read back afterwards.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

BASE_FLOW = 55.0  # flow wanted when it is BASE_OUTDOOR outside
BASE_OUTDOOR = 5.0
SLOPE = 1.0  # °C of flow per °C of cold outside
FLOW_MIN = 45  # boiler accepts 45-70
FLOW_MAX = 65
WINDOW = 6 * 3600  # outdoor mean over the last 6 hours
MIN_SPAN = 3 * 3600  # at least this much history to trust the mean
MAX_STALE = 3600  # newest sample older than this: do not propose
SENSOR_MAX_AGE = 2 * 3600  # the outdoor sensor itself must have reported this recently


def sensor_fresh(reported: float | None, now: float) -> bool:
    """Whether the outdoor sensor has reported recently (not just kept its value)."""
    return reported is not None and now - reported <= SENSOR_MAX_AGE


MIN_DIFF = 3  # °C between current and wanted before proposing
MIN_HOURS_BETWEEN = 6
MAX_PER_DAY = 3
REPEAT_SECONDS = 6 * 3600  # do not nag about the same value
NOTIFICATION = "smart_condens_curve"


def target_flow(outdoor_mean: float) -> int:
    """Flow temperature the curve wants for this outdoor temperature."""
    wanted = BASE_FLOW + (BASE_OUTDOOR - outdoor_mean) * SLOPE
    return round(min(FLOW_MAX, max(FLOW_MIN, wanted)))


def outdoor_mean(samples: list[list[float]], now: float) -> float | None:
    """Mean of the last WINDOW seconds, or None when the data is not enough."""
    recent = [(t, v) for t, v in samples if now - WINDOW <= t <= now]
    if not recent:
        return None
    newest = max(t for t, _ in recent)
    oldest = min(t for t, _ in recent)
    if now - newest > MAX_STALE or newest - oldest < MIN_SPAN:
        return None
    return sum(v for _, v in recent) / len(recent)


@dataclass(frozen=True)
class Decision:
    value: int | None
    reason: str


def decide(
    current: float | None,
    mean: float | None,
    changes: list[float],
    now: float,
) -> Decision:
    """Whether to propose a change, and to which value. Pure: easy to test."""
    if mean is None:
        return Decision(None, "Sin temperatura exterior fiable: no se propone nada")
    wanted = target_flow(mean)
    if current is None:
        return Decision(None, "No se conoce el tope actual de la caldera")
    if abs(wanted - current) < MIN_DIFF:
        return Decision(None, f"El tope actual ({current:g}) ya está cerca de {wanted}")
    if changes and now - max(changes) < MIN_HOURS_BETWEEN * 3600:
        return Decision(None, "Último cambio hace menos de 6 horas")
    if len([t for t in changes if now - t < 86400]) >= MAX_PER_DAY:
        return Decision(None, "Ya hay 3 cambios en las últimas 24 horas")
    return Decision(wanted, f"Exterior medio {mean:.1f} °C → ida {wanted} °C")


class Curve:
    """Keeps the outdoor history and raises a proposal when the curve says so."""

    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.samples: list[list[float]] = []
        self.changes: list[float] = []
        self.proposal: dict[str, Any] | None = None
        self.status = "Apagada"
        manager.boiler.on_applied = self._applied

    @property
    def enabled(self) -> bool:
        from . import const as c

        return bool(self.manager.cfg.get(c.CONF_CURVE))

    def load(self, data: dict[str, Any]) -> None:
        self.samples = [list(s) for s in data.get("samples", [])]
        self.changes = list(data.get("changes", []))

    def as_dict(self) -> dict[str, Any]:
        return {"samples": self.samples, "changes": self.changes}

    def add_sample(self, now: float, value: float | None) -> None:
        if value is not None:
            self.samples.append([now, value])
        self.samples = [s for s in self.samples if s[0] >= now - WINDOW]
        self.changes = [t for t in self.changes if t >= now - 86400 * 2]

    def _applied(self, key: str, value: str) -> None:
        if key != "flow_max":
            return
        self.changes.append(time.time())
        self.proposal = None
        self._dismiss()
        self.manager.async_schedule_save()

    def _dismiss(self) -> None:
        from homeassistant.components import persistent_notification

        persistent_notification.async_dismiss(self.manager.hass, NOTIFICATION)

    async def async_step(self) -> None:
        if not self.enabled:
            self.status = "Apagada"
            return
        now = time.time()
        boiler = self.manager.boiler
        if not boiler.allow_write:
            self.status = "Activa la escritura en la caldera en las opciones"
            return
        mean = outdoor_mean(self.samples, now)
        current = _number(boiler.values.get("flow_max"))
        decision = decide(current, mean, self.changes, now)
        if decision.value is None:
            self.status = decision.reason
            return
        # The stored value may be old: ask the boiler before bothering anyone.
        await boiler.async_refresh()
        current = _number(boiler.values.get("flow_max"))
        decision = decide(current, mean, self.changes, now)
        self.status = decision.reason
        if decision.value is None:
            return
        hidden = getattr(boiler, "hidden_limit", None)
        if hidden is not None and decision.value > hidden:
            self.status = (
                f"{decision.reason}. No se propone: la caldera no pasa de "
                f"{hidden:g} °C por un ajuste suyo, aunque d.71 sea mayor"
            )
            return
        last = self.proposal
        if (
            last
            and last["value"] == decision.value
            and now - last["time"] < REPEAT_SECONDS
        ):
            return
        self.proposal = {"value": decision.value, "time": now}
        boiler.proposed["flow_max"] = str(decision.value)
        self._announce(decision, current)
        self.manager.async_notify()

    def _announce(self, decision: Decision, current: float | None) -> None:
        from homeassistant.components import persistent_notification

        text = (
            f"{decision.reason}. Tope actual: {current:g} °C. "
            "Para aplicarlo: en el panel de Smart Condens, «Preparar tope de ida», "
            "lee el aviso y pulsa «Confirmar». Después se vuelve a leer la caldera "
            "y solo se da por bueno si el valor coincide."
        )
        persistent_notification.async_create(
            self.manager.hass,
            text,
            title="Smart Condens: propuesta de curva",
            notification_id=NOTIFICATION,
        )
        self.manager.hass.async_create_task(self.manager.async_send(text))


def _number(value: str | None) -> float | None:
    try:
        return None if value is None else float(value)
    except ValueError:
        return None
