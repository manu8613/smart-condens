"""Is the boiler hearing the thermostat? Watches the order the Tado sends and the
one the boiler applies (both seen by ebusd) and warns when they stop agreeing.

It never writes. When something is wrong it opens a menu; if the user picks safe
values, they go through boiler.py: prepare, confirm by an administrator, read back.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError

from . import const as c

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

SILENCE_SECONDS = 15 * 60  # no order from the Tado for this long
MISMATCH_DEGREES = 5.0  # boiler applies this far from what it should
MISMATCH_SECONDS = 10 * 60  # ...for this long
EBUSD_SECONDS = 5 * 60  # both values missing for this long
HEATING_FROM = 30.0  # below this the Tado is not asking for heat
RECOVER_SECONDS = 5 * 60  # all fine for this long before saying it is back
NOTIFICATION = "smart_condens_comms"

OK, SILENT, NOT_FOLLOWED, EBUSD, UNCONFIGURED = (
    "ok",
    "tado_silent",
    "not_followed",
    "ebusd",
    "unconfigured",
)
ISSUES = (OK, SILENT, NOT_FOLLOWED, EBUSD, UNCONFIGURED)
ACTIONS = ("warn", "safe")
SAFE_FLOW_DEFAULT = 50
SAFE_PUMP_DEFAULT = "auto"

TEXT = {
    OK: "Comunicación correcta",
    SILENT: "El Tado no ha mandado ninguna orden a la caldera",
    NOT_FOLLOWED: "La caldera no aplica lo que pide el Tado",
    EBUSD: "ebusd no da datos de la caldera",
    UNCONFIGURED: "Faltan las consignas de ebusd en las opciones",
}


@dataclass(frozen=True)
class Reading:
    requested: float | None
    applied: float | None
    age: float | None  # seconds since the order was last reported
    cap: float | None  # d.71 as last read from the boiler


def number(state: Any) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


def expected(requested: float, cap: float | None) -> float:
    """What the boiler should be working to: the order, never above d.71."""
    return requested if cap is None else min(requested, cap)


def mismatch(reading: Reading) -> bool:
    """The Tado asks for heat and the boiler is somewhere else."""
    if reading.requested is None or reading.applied is None:
        return False
    if reading.requested < HEATING_FROM:
        return False
    wanted = expected(reading.requested, reading.cap)
    return abs(reading.applied - wanted) > MISMATCH_DEGREES


def classify(reading: Reading, configured: bool) -> str:
    """The problem right now, without the waiting times."""
    if not configured:
        return UNCONFIGURED
    if reading.requested is None and reading.applied is None:
        return EBUSD
    if reading.requested is None:
        return SILENT
    if reading.age is not None and reading.age > SILENCE_SECONDS:
        return SILENT
    if mismatch(reading):
        return NOT_FOLLOWED
    return OK


class Comms:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.issue = OK
        self.detail = "Sin comprobar"
        self.action = "warn"
        self.safe_flow = SAFE_FLOW_DEFAULT
        self.safe_pump = SAFE_PUMP_DEFAULT
        self.log: list[str] = []
        self._since: float | None = None  # when the current problem started
        self._ok_since: float | None = None
        self._alerted = False
        self.reading = Reading(None, None, None, None)

    # -- storage -------------------------------------------------------------
    def load(self, data: dict[str, Any]) -> None:
        if data.get("action") in ACTIONS:
            self.action = data["action"]
        self.safe_flow = int(data.get("safe_flow", SAFE_FLOW_DEFAULT))
        self.safe_pump = str(data.get("safe_pump", SAFE_PUMP_DEFAULT))

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "safe_flow": self.safe_flow,
            "safe_pump": self.safe_pump,
        }

    # -- reading -------------------------------------------------------------
    def _read(self) -> tuple[Reading, bool]:
        hass, cfg = self.manager.hass, self.manager.cfg
        asked, applied = cfg.get(c.CONF_FLOW_REQUESTED), cfg.get(c.CONF_FLOW_APPLIED)
        order = hass.states.get(asked) if asked else None
        used = hass.states.get(applied) if applied else None
        age = None
        if order is not None and number(order) is not None:
            reported = getattr(order, "last_reported", None) or order.last_updated
            age = time.time() - reported.timestamp()
            # The Tado repeats the same order every ~20 s, but Home Assistant does
            # not record a repeated value: the bus says when it was last heard.
            heard = self._heard("SetMode")
            if heard is not None:
                age = min(age, heard)
        reading = Reading(number(order), number(used), age, self._cap())
        return reading, bool(asked and applied)

    def _heard(self, name: str) -> float | None:
        """Seconds since ebusd last published this message, if it has."""
        sniffer = getattr(self.manager, "sniffer", None)
        item = getattr(sniffer, "_summary", {}).get(name) if sniffer else None
        return time.time() - float(item["seen"]) if item else None

    def _cap(self) -> float | None:
        """Highest flow the boiler will apply: d.71 and its own heating setting.

        The setting on the boiler's display (55 °C in a real installation) caps
        the order too; it is the note «Ida fijada en la caldera».
        """
        caps = []
        flow_max = self.manager.boiler.values.get("flow_max")
        if flow_max:
            caps.append(float(flow_max))
        hidden = getattr(self.manager.boiler, "hidden_limit", None)
        if hidden is None and not flow_max:
            # d.71 is only known after «Leer de la caldera»: what has been measured
            # on the bus is enough.
            hidden = getattr(self.manager.boiler, "measured", None)
        if hidden is not None:
            caps.append(float(hidden))
        else:
            note = getattr(self.manager, "flow_set", None)
            if flow_max and isinstance(note, (int, float)) and note < float(flow_max):
                caps.append(float(note))
        return min(caps) if caps else None

    # -- checking ------------------------------------------------------------
    async def async_check(self) -> None:
        reading, configured = self._read()
        self.reading = reading
        found = classify(reading, configured)
        now = time.time()
        if found == OK or found == UNCONFIGURED:
            self._since = None
            self._ok_since = self._ok_since or now
            self.issue = found
            self.detail = TEXT[found]
            if found == OK:
                self.detail = self._summary()
            if self._alerted and now - self._ok_since >= RECOVER_SECONDS:
                self._alerted = False
                self._add_log("Comunicación restablecida")
                await self._tell(
                    "La comunicación Tado ↔ caldera vuelve a ser correcta.", True
                )
            self.manager.async_notify()
            return
        self._ok_since = None
        if self.issue != found or self._since is None:
            self._since = now
        self.issue = found
        self.detail = f"{TEXT[found]} · {self._summary()}"
        wait = {
            SILENT: 0,
            NOT_FOLLOWED: MISMATCH_SECONDS,
            EBUSD: EBUSD_SECONDS,
        }[found]
        if not self._alerted and now - self._since >= wait:
            self._alerted = True
            self._add_log(TEXT[found])
            await self._tell(self._alert_text(found))
        self.manager.async_notify()

    def _summary(self) -> str:
        r = self.reading
        parts = []
        parts.append(
            "Tado pide " + ("—" if r.requested is None else f"{r.requested:g} °C")
        )
        parts.append(
            "caldera aplica " + ("—" if r.applied is None else f"{r.applied:g} °C")
        )
        if r.age is not None:
            parts.append(f"última orden hace {r.age / 60:.0f} min")
        return " · ".join(parts)

    def _alert_text(self, found: str) -> str:
        return (
            f"{TEXT[found]}. {self._summary()}. Abre el panel de Smart Condens, "
            "«Ajustar caldera» → «Comunicación», y elige qué hacer. Nada se envía "
            "a la caldera sin que lo confirmes."
        )

    def _add_log(self, text: str) -> None:
        stamp = time.strftime("%d/%m %H:%M")
        self.log = ([f"{stamp} · {text}"] + self.log)[:10]

    async def _tell(self, text: str, dismiss: bool = False) -> None:
        from homeassistant.components import persistent_notification

        hass = self.manager.hass
        if dismiss:
            persistent_notification.async_dismiss(hass, NOTIFICATION)
        else:
            persistent_notification.async_create(
                hass,
                text,
                title="Smart Condens: comunicación con la caldera",
                notification_id=NOTIFICATION,
            )
        await self.manager.async_send(text)

    # -- the menu ------------------------------------------------------------
    async def async_apply(self) -> None:
        """Prepare the next safe value. The user still confirms each one."""
        if self.action != "safe":
            raise HomeAssistantError(
                "Está elegido «Solo avisar»: no hay nada que preparar"
            )
        boiler = self.manager.boiler
        if not boiler.allow_write:
            raise HomeAssistantError(
                "La escritura en la caldera está desactivada en las opciones"
            )
        await boiler.async_refresh()
        if boiler.values["flow_max"] is None and boiler.values["pump"] is None:
            raise HomeAssistantError(
                "No se puede leer la caldera por ebusd: no se prepara nada"
            )
        if boiler.values["flow_max"] not in (None, str(self.safe_flow)):
            boiler.proposed["flow_max"] = str(self.safe_flow)
            await boiler.async_prepare("flow_max")
            return
        if boiler.values["pump"] not in (None, self.safe_pump):
            boiler.proposed["pump"] = self.safe_pump
            await boiler.async_prepare("pump")
            return
        boiler.status = "Los valores de seguridad ya están puestos"
        self.manager.async_notify()
