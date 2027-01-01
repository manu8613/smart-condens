"""Boiler settings over ebusd (MQTT). Nothing is ever written without confirmation.

Flow of a change: prepare (reads the boiler) -> the user sees old and new value ->
confirm (re-reads, writes once, reads back). Automations cannot confirm.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

_LOGGER = logging.getLogger(__name__)

# Potentiometer register (read only). Shown as it comes: on at least one boiler it
# did not match the setting on its display, so it never decides anything.
KNOB = "FlowSetPotmeter"
KNOB_RANGE = (20.0, 90.0)

LIMIT_GAP = 1.0  # °C the controller must ask above what is applied
LIMIT_HOLD = 90  # s the applied value must stay put to be a limit

PENDING_SECONDS = 120
MIN_SECONDS_BETWEEN_WRITES = 60
READ_TIMEOUT = 10
SUBSCRIBE_TIMEOUT = 10
SETTLE_SECONDS = 3


@dataclass(frozen=True)
class Param:
    key: str
    message: str
    label: str
    unit: str
    touches: str
    minimum: float = 0
    maximum: float = 0
    read_range: tuple[float, float] = (0, 0)
    options: tuple[str, ...] = ()
    # Same register under another name in other ebusd-configuration files:
    # (name, codes). With codes, the raw value is the index of an option (checked
    # against the boiler's manual); without codes it is read only.
    aliases: tuple[tuple[str, tuple[str, ...]], ...] = ()


PARAMS: dict[str, Param] = {
    "flow_max": Param(
        key="flow_max",
        message="FlowsetHcMax",
        label="Tope de temperatura de ida (d.71)",
        unit="°C",
        minimum=45,
        maximum=70,
        read_range=(30, 90),
        touches=(
            "El ajuste de instalador d.71 de la caldera: el máximo de ida en "
            "calefacción. Es un tope, así que el termostato puede pedir menos. "
            "Subirlo puede no subir la ida si el mando de la caldera está más bajo. "
            "No cambia el agua caliente."
        ),
    ),
    "pump": Param(
        key="pump",
        message="PumpPowerDesired",
        label="Potencia de la bomba (d.14)",
        unit="%",
        options=("auto", "53", "60", "70", "85", "100"),
        # bai.0010011701 (HW 5502) and others: d.14 is PumpspeedDesired (0xa1), raw
        # 0-5. Vaillant installation manual ecoTEC plus VM/VMW ES (0020144295):
        # "0 = automático, 1 = 53, 2 = 60, 3 = 70, 4 = 85, 5 = 100".
        aliases=(("PumpspeedDesired", ("auto", "53", "60", "70", "85", "100")),),
        touches=(
            "El ajuste de instalador d.14: la velocidad de la bomba de calefacción. "
            "En monotubo, menos caudal deja más fríos los últimos radiadores del "
            "anillo; más caudal puede hacer ruido y sube el retorno."
        ),
    ),
}


def parse_payload(payload: str) -> str | None:
    """Value inside an ebusd MQTT payload, plain or JSON."""
    text = payload.strip()
    if not text:
        return None
    try:
        data: Any = json.loads(text)
    except ValueError:
        data = text
    while isinstance(data, dict):
        if "value" in data:
            data = data["value"]
        elif "fields" in data:
            data = data["fields"]
        elif len(data) == 1:
            data = next(iter(data.values()))
        else:
            return None
    if data is None or isinstance(data, (bool, list)):
        return None
    return normalize(str(data))


def normalize(value: str) -> str | None:
    text = value.strip().lstrip("_").lower()
    if text in ("", "-", "null"):
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    return str(int(number)) if number.is_integer() else str(number)


def plausible(param: Param, value: str) -> bool:
    """Guard against a wrong ebusd profile decoding some other register."""
    if param.options:
        return value in param.options
    try:
        number = float(value)
    except ValueError:
        return False
    low, high = param.read_range
    return low <= number <= high


@dataclass
class Pending:
    param: Param
    old: str
    new: str
    expires: float


class Boiler:
    """Reads and, only after confirmation, writes two boiler settings."""

    def __init__(
        self,
        hass: HomeAssistant,
        topic: str,
        circuit: str,
        allow_write: bool,
        notify: Callable[[], None],
    ) -> None:
        self.hass = hass
        self.base = f"{topic.strip('/')}/{circuit}"
        self.allow_write = allow_write
        self._notify = notify
        self.values: dict[str, str | None] = dict.fromkeys(PARAMS)
        self.proposed: dict[str, str | None] = dict.fromkeys(PARAMS)
        self.pending: Pending | None = None
        # Name that answered for each setting, and its raw value
        self.source: dict[str, str | None] = dict.fromkeys(PARAMS)
        self.raw: dict[str, str | None] = dict.fromkeys(PARAMS)
        self.knob: float | None = None
        # (requested by the controller, applied by the boiler), from the bus
        self.measure: Callable[[], tuple[float | None, float | None]] | None = None
        self.measured: float | None = None
        self._candidate: tuple[float, float] | None = None  # (applied, since)
        # Called with the measured flow limit whenever it may have changed.
        self.on_limit: Callable[[float], None] | None = None
        self.status = "Sin leer"
        self.log: list[str] = []
        self._lock = asyncio.Lock()
        self._last_write = 0.0
        self._cancel_expiry: Callable[[], None] | None = None
        # Called with (key, value) only after the boiler itself confirmed the value.
        self.on_applied: Callable[[str, str], None] | None = None

    async def _async_request(
        self, param: Param, action: str, payload: str, name: str | None = None
    ) -> str | None:
        """Publish topic/get or topic/set and wait for ebusd to answer on topic."""
        from homeassistant.components import mqtt

        if not await mqtt.async_wait_for_mqtt_client(self.hass):
            raise HomeAssistantError("MQTT no está disponible en Home Assistant")
        topic = f"{self.base}/{name or param.message}"
        answer: asyncio.Future[str] = self.hass.loop.create_future()

        @callback
        def _received(msg: Any) -> None:
            # A retained message is an old value: only a fresh answer counts.
            if msg.retain or answer.done():
                return
            if (value := parse_payload(str(msg.payload))) is not None:
                answer.set_result(value)

        subscribed = asyncio.Event()
        unsubscribe = await mqtt.async_subscribe(self.hass, topic, _received)
        # Home Assistant batches subscriptions: asking before ours reaches the
        # broker would lose the answer.
        stop_waiting = mqtt.async_on_subscribe_done(self.hass, topic, 0, subscribed.set)
        try:
            async with asyncio.timeout(SUBSCRIBE_TIMEOUT):
                await subscribed.wait()
            await mqtt.async_publish(self.hass, f"{topic}/{action}", payload)
            async with asyncio.timeout(READ_TIMEOUT):
                return await answer
        except TimeoutError:
            return None
        finally:
            stop_waiting()
            unsubscribe()

    async def _async_read(self, param: Param) -> str | None:
        """Ask ebusd to read the register from the boiler right now.

        Tries the name that answered last time first, then the others.
        """
        names = [param.message, *(name for name, _ in param.aliases)]
        if (known := self.source.get(param.key)) in names:
            names.remove(known)
            names.insert(0, known)
        for name in names:
            value = await self._async_request(param, "get", "", name)
            if value is not None:
                self.source[param.key], self.raw[param.key] = name, value
                return decode(param, name, value)
        return None

    def _encode(self, param: Param, value: str) -> str:
        """What to send under the name that answered."""
        codes = _codes(param, self.source.get(param.key))
        return str(codes.index(value)) if codes and value in codes else value

    def set_knob(self, value: str | float | None) -> None:
        """Potentiometer register as ebusd decodes it: shown, never used."""
        try:
            number = float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return
        if KNOB_RANGE[0] <= number <= KNOB_RANGE[1]:
            self.knob = number

    def check_limit(self) -> None:
        """Measure the real limit: what the boiler applies while asked for more."""
        if self.measure is None:
            return
        requested, applied = self.measure()
        if requested is None or applied is None or applied < KNOB_RANGE[0]:
            self._candidate = None
            return
        if requested - applied >= LIMIT_GAP:
            # While the order goes up, the boiler is always one message behind:
            # only a value that stays is a limit.
            now = time.time()
            if self._candidate is None or abs(self._candidate[0] - applied) >= 0.5:
                self._candidate = (applied, now)
            if now - self._candidate[1] < LIMIT_HOLD:
                return
            if self.measured is None or abs(self.measured - applied) >= 0.5:
                self.measured = applied
                if self.on_limit is not None:
                    self.on_limit(applied)
            return
        self._candidate = None
        if self.measured is not None and applied > self.measured + 0.5:
            self.measured = None  # the boiler went above it: no longer a limit

    @property
    def limit(self) -> float | None:
        """Real top of the flow temperature: measured if seen, else d.71."""
        flow_max = _number(self.values.get("flow_max"))
        if self.measured is not None:
            return self.measured if flow_max is None else min(self.measured, flow_max)
        return flow_max

    @property
    def hidden_limit(self) -> float | None:
        """A limit below d.71 set somewhere else in the boiler, if measured."""
        flow_max = _number(self.values.get("flow_max"))
        if self.measured is None or flow_max is None:
            return None
        return self.measured if self.measured < flow_max - 0.5 else None

    @property
    def limit_note(self) -> str:
        hidden = self.hidden_limit
        if hidden is None:
            return ""
        flow_max = _number(self.values.get("flow_max"))
        return (
            f"La caldera aplica {hidden:g} °C aunque el regulador pide más y d.71 es "
            f"{flow_max:g} °C: hay otro límite en la propia caldera (su ajuste de "
            "calefacción). Subir d.71 no cambia nada"
        )

    def read_only(self, key: str) -> bool:
        """The boiler answered under a name whose scale is not checked yet."""
        source = self.source.get(key)
        param = PARAMS[key]
        return source not in (None, param.message) and not _codes(param, source)

    async def async_refresh(self) -> None:
        async with self._lock:
            for key, param in PARAMS.items():
                value = await self._async_read(param)
                if value is not None and not plausible(param, value):
                    value = None
                self.values[key] = value
                if self.proposed[key] is None:
                    self.proposed[key] = value
            ok = [PARAMS[k].label for k, v in self.values.items() if v is not None]
            self.status = (
                "Leído: " + ", ".join(ok)
                if ok
                else "La caldera no responde a estos ajustes por ebusd"
            )
            odd = [
                f"{self.source[k]} = {self.raw[k]}"
                for k in PARAMS
                if self.values[k] is None and self.raw[k] is not None
            ]
            if odd:
                self.status += " · Respuesta sin reconocer: " + ", ".join(odd)
            fixed = [
                f"{PARAMS[k].label} se lee como {self.source[k]} (solo lectura)"
                for k in PARAMS
                if self.read_only(k)
            ]
            if fixed:
                self.status += " · " + ", ".join(fixed)
            knob = await self._async_request(PARAMS["flow_max"], "get", "", KNOB)
            if knob is not None:
                self.set_knob(knob)
            self.check_limit()
            if self.limit_note:
                self.status += " · " + self.limit_note
        self._notify()

    async def async_prepare(self, key: str) -> None:
        param = PARAMS[key]
        if not self.allow_write:
            raise HomeAssistantError(
                "La escritura en la caldera está desactivada en las opciones"
            )
        new = normalize(self.proposed.get(key) or "")
        if new is None:
            raise HomeAssistantError("Elige primero el valor nuevo")
        if param.options:
            if new not in param.options:
                raise HomeAssistantError(f"Valor no permitido: {new}")
        elif (
            not (param.minimum <= float(new) <= param.maximum)
            or not float(new).is_integer()
        ):
            raise HomeAssistantError(
                f"Solo se admite de {param.minimum:g} a {param.maximum:g} {param.unit}"
            )
        async with self._lock:
            self._clear_pending()
            old = await self._async_read(param)
            if self.read_only(key):
                self.status = (
                    f"En esta caldera «{param.label}» es {self.source[key]}: "
                    "solo lectura hasta comprobar su escala"
                )
                self._notify()
                raise HomeAssistantError(self.status)
            self.values[key] = old if old and plausible(param, old) else None
            if self.values[key] is None:
                self.status = f"No se puede leer «{param.label}»: no se prepara nada"
                self._notify()
                raise HomeAssistantError(self.status)
            if old == new:
                self.status = f"«{param.label}» ya está en {new}"
                self._notify()
                raise HomeAssistantError(self.status)
            self.pending = Pending(param, old, new, time.monotonic() + PENDING_SECONDS)
            self._cancel_expiry = async_call_later(
                self.hass, PENDING_SECONDS, self._expired
            )
            self.status = "Cambio preparado, sin enviar"
        self._notify()

    @property
    def warning(self) -> str:
        if (p := self.pending) is None:
            return ""
        unit = "" if p.new == "auto" else f" {p.param.unit}"
        old_unit = "" if p.old == "auto" else f" {p.param.unit}"
        return (
            f"Vas a cambiar **{p.param.label}** de **{p.old}{old_unit}** a "
            f"**{p.new}{unit}**.\n\nQué se toca: {p.param.touches}\n\n"
            f"Mensaje ebusd: `{self.source.get(p.param.key) or p.param.message}`. Caduca a los "
            f"{PENDING_SECONDS // 60} minutos."
        )

    async def async_confirm(self) -> None:
        async with self._lock:
            pending = self.pending
            if pending is None or time.monotonic() > pending.expires:
                self._clear_pending()
                self._notify()
                raise HomeAssistantError("No hay ningún cambio pendiente o ha caducado")
            if not self.allow_write:
                raise HomeAssistantError("La escritura en la caldera está desactivada")
            wait = self._last_write + MIN_SECONDS_BETWEEN_WRITES - time.monotonic()
            if self._last_write and wait > 0:
                raise HomeAssistantError(
                    f"Espera {wait:.0f} s antes de otro cambio en la caldera"
                )
            self._clear_pending()
            param = pending.param
            current = await self._async_read(param)
            if current != pending.old:
                self._finish(
                    f"No enviado: «{param.label}» ya no vale {pending.old} "
                    f"(ahora: {current or 'sin respuesta'})"
                )
                return
            self._last_write = time.monotonic()
            # ebusd echoes what it wrote. That is not proof: consume the echo,
            # let it settle and then ask the boiler again.
            await self._async_request(
                param, "set", self._encode(param, pending.new), self.source.get(param.key)
            )
            await asyncio.sleep(SETTLE_SECONDS)
            result = await self._async_read(param)
            if result is None:
                await asyncio.sleep(SETTLE_SECONDS)
                result = await self._async_read(param)
            self.values[param.key] = result
            if result == pending.new:
                text = f"Aplicado y comprobado: {param.label} {pending.old} → {result}"
                if self.on_applied is not None:
                    self.on_applied(param.key, result)
            elif result is None:
                text = (
                    f"Enviado pero SIN comprobar: mira {param.label} en la caldera "
                    f"(antes: {pending.old}, pedido: {pending.new})"
                )
            else:
                text = (
                    f"NO aplicado: {param.label} sigue en {result}. Revisa que ebusd "
                    "tenga nivel de acceso «install»; la caldera también puede ignorarlo"
                )
            self._finish(text)

    @callback
    def async_cancel(self) -> None:
        had = self.pending is not None
        self._clear_pending()
        if had:
            self.status = "Cambio cancelado, no se ha enviado nada"
        self._notify()

    def _finish(self, text: str) -> None:
        self.status = text
        stamp = time.strftime("%d/%m %H:%M")
        self.log = ([f"{stamp} · {text}"] + self.log)[:10]
        _LOGGER.warning("Ajuste de caldera: %s", text)
        self._notify()

    @callback
    def _expired(self, _now: Any) -> None:
        self._cancel_expiry = None
        if self.pending is not None:
            self.pending = None
            self.status = "El cambio preparado ha caducado, no se ha enviado nada"
            self._notify()

    def _clear_pending(self) -> None:
        self.pending = None
        if self._cancel_expiry is not None:
            self._cancel_expiry()
            self._cancel_expiry = None

    @callback
    def async_shutdown(self) -> None:
        self._clear_pending()


def _number(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _codes(param: Param, name: str | None) -> tuple[str, ...]:
    return next((codes for alias, codes in param.aliases if alias == name), ())


def decode(param: Param, name: str, value: str) -> str:
    """An alias with codes answers the option's index: turn it into the option."""
    codes = _codes(param, name)
    if codes and value.isdigit() and int(value) < len(codes):
        return codes[int(value)]
    return value
