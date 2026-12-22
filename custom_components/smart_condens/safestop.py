"""Safety stop: if the Tado Bridge reports "disconnected" for the time the user chose (15
minutes by default), ask the boiler to stop heating until it reconnects.

How: the boiler is told by the controller through the ebusd message SetMode. We
read the last SetMode ebusd saw, change ONLY its `disablehc` field and send it
back. Anything unexpected (no readable message, fields not recognised, no read-back
that agrees) means nothing is sent, or is reported as not confirmed.

The Tado receiver writes SetMode every few seconds and overwrites our stop. With
an optional smart plug that feeds ONLY the receiver, the order is: restart it
(30 s without power), wait 10 minutes; if it is still disconnected, leave it
without power and stop the heating; every hour give it power again to see if it
comes back. Releasing always gives the receiver its power back.

This is the one place that writes to the boiler without a person confirming each
time. It is off until the user turns the switch on, and it can be tried first
without sending anything.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval

from . import const as c

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

MESSAGE = "SetMode"
FIELD = "disablehc"
# Fields of SetMode in the order ebusd-configuration defines them (hcmode_inc.tsp),
# without the two ignored ones. A write needs all of them, in this order.
ORDER = (
    "hcmode",
    "flowtempdesired",
    "hwctempdesired",
    "hwcflowtempdesired",
    "disablehc",
    "disablehwctapping",
    "disablehwcload",
    "remoteControlHcPump",
    "releaseBackup",
    "releaseCooling",
)
# Fields ebusd may show as null (no value set); written back as "-", its way to
# say "replacement value", so the boiler gets the same byte it already had.
NULLABLE = {"hwcflowtempdesired", "hwctempdesired"}
RETRY_SECONDS = 300  # after a failure, wait this long before trying again
RESULTS = {True: "confirmada", None: "sin comprobar", False: "pisada"}
STOP_STATUS = {
    True: "Calefacción parada ({text})",
    None: "Parada pedida, sin poder comprobarla ({text})",
    False: "Calefacción NO parada: el Tado pisa la orden ({text})",
}
# Optional smart plug feeding ONLY the Tado receiver at the boiler.
CYCLE_OFF_SECONDS = 30  # power cut when restarting the receiver
RECONNECT_WAIT = 10 * 60  # after giving power back, wait this long for it
CYCLE_GAP = 3600  # at most one automatic restart per hour
# Zigbee and Tuya plugs report their new state a moment after the order: wait
# this long for it before saying the plug did not change.
POWER_CONFIRM_SECONDS = 15
RETRY_POWER_SECONDS = 3600  # while cut, give it power again this often
# Real check: the heating burner. SetMode is passive, so reading it back from
# ebusd only gives the last value seen on the bus (possibly our own write).
BURNER_GRACE = 5 * 60  # the boiler may finish its current burn
DOWN_STATES = {"off", "disconnected"}  # unavailable/unknown never stop the boiler
UP_STATES = {"on", "connected"}
DELAY_DEFAULT = 15  # minutes disconnected before stopping; the user can change it
DELAY_MIN, DELAY_MAX = 1, 120
UP_SECONDS = 60  # connected this long before releasing
RESEND_SECONDS = 20  # the Tado's receiver writes SetMode too: say it again
MAX_HOLD_SECONDS = 6 * 3600  # never hold longer than this without a person
READ_TIMEOUT = 10
SETTLE_SECONDS = 3
NOTIFICATION = "smart_condens_safestop"
TRUE_WORDS = {"1", "yes", "true", "on"}


def is_down(state: str | None) -> bool:
    return state is not None and state.lower() in DOWN_STATES


def is_up(state: str | None) -> bool:
    return state is not None and state.lower() in UP_STATES


def parse_fields(payload: str) -> dict[str, Any] | None:
    """Ordered field -> value from an ebusd JSON message, None if not recognised."""
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if isinstance(data, dict) and isinstance(data.get("fields"), dict):
        data = data["fields"]
    if not isinstance(data, dict) or FIELD not in data:
        return None
    fields: dict[str, Any] = {}
    for name, item in data.items():
        value = item.get("value") if isinstance(item, dict) else item
        if isinstance(value, (dict, list)):
            return None
        if value is None and name not in NULLABLE and not name.startswith("ign"):
            return None
        fields[name] = value
    return fields


def assemble(messages: dict[str, str]) -> dict[str, Any] | None:
    """Fields of SetMode from what ebusd published, in either of its two styles:
    one JSON on the message topic (key ""), or one topic per field."""
    whole = messages.get("")
    if whole:
        fields = parse_fields(whole)
        if fields is not None:
            return fields
    lowered = {k.lower(): v for k, v in messages.items() if k}
    found: dict[str, Any] = {}
    for name in ORDER:
        value = lowered.get(name.lower())
        if value is None or value.strip() == "":
            return None
        found[name] = value.strip()
    return found


def flag(sample: Any, on: bool) -> str:
    """The flag written the same way ebusd shows it."""
    if isinstance(sample, str) and sample.lower() in ("yes", "no"):
        return "yes" if on else "no"
    return "1" if on else "0"


def build_payload(fields: dict[str, Any], stop: bool) -> str | None:
    """All fields as read, with only `disablehc` changed. None if it looks odd."""
    names = [n for n in fields if not n.startswith("ign")]
    if len(names) < 5 or FIELD not in names:
        return None
    return ";".join(
        flag(fields[n], stop)
        if n == FIELD
        else ("-" if fields[n] is None else str(fields[n]))
        for n in names
    )


def stopped(fields: dict[str, Any] | None) -> bool | None:
    if fields is None:
        return None
    return str(fields[FIELD]).strip().lower() in TRUE_WORDS


class SafeStop:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.enabled = False
        self.delay_minutes = DELAY_DEFAULT
        self.held = False
        # Last result: "confirmada", "sin comprobar", "pisada" or None.
        self.result: str | None = None
        self.status = "Apagada"
        self.log: list[str] = []
        self.diagnosis = ""
        self._failed_at: float | None = None
        self._failure_told = False
        self._down_since: float | None = None
        self._up_since: float | None = None
        self._held_since = 0.0
        self._cut = False  # the receiver is without power because of us
        self._cut_at = 0.0
        self._cycle_at = 0.0  # last automatic restart of the receiver
        self._episode_cycle: float | None = None  # restart in this disconnection
        self._powered_at: float | None = None  # power given back to test it
        self._stopped_at: float | None = None  # first stop of this episode
        # "apagado", "encendido", "esperando" or "sin dato" (no burner entity).
        self.burner: str | None = None
        self._burner_told: str | None = None
        self._unsub: Callable[[], None] | None = None
        self._lock = asyncio.Lock()

    def load(self, data: dict[str, Any]) -> None:
        self.enabled = bool(data.get("enabled", False))
        delay = int(data.get("delay_minutes", DELAY_DEFAULT))
        self.delay_minutes = min(DELAY_MAX, max(DELAY_MIN, delay))
        self._cut = bool(data.get("cut", False))
        self._cut_at = float(data.get("cut_at", 0.0))
        self._cycle_at = float(data.get("cycle_at", 0.0))

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "delay_minutes": self.delay_minutes,
            "cut": self._cut,
            "cut_at": self._cut_at,
            "cycle_at": self._cycle_at,
        }

    @property
    def plug(self) -> str | None:
        return self.manager.cfg.get(c.CONF_RECEIVER_PLUG) or None

    @property
    def receiver_cut(self) -> bool:
        return self._cut

    # -- the receiver's plug -------------------------------------------------
    async def _power(self, on: bool) -> bool:
        """Switch the receiver's plug and check that it did."""
        plug = self.plug
        if not plug:
            return False
        hass = self.manager.hass
        try:
            await hass.services.async_call(
                plug.split(".", 1)[0],
                "turn_on" if on else "turn_off",
                {"entity_id": plug},
                blocking=True,
            )
        except HomeAssistantError as err:
            self._add_log(f"El enchufe del receptor no responde: {err}")
            return False
        wanted = "on" if on else "off"
        state = hass.states.get(plug)
        for _ in range(POWER_CONFIRM_SECONDS * 2):
            if state is not None and state.state == wanted:
                break
            await asyncio.sleep(0.5)
            state = hass.states.get(plug)
        done = state is not None and state.state == wanted
        if not done:
            self._add_log(
                "El enchufe del receptor no ha cambiado "
                f"(está «{state.state if state else 'sin estado'}»)"
            )
        return done

    async def _cycle(self, why: str) -> bool:
        """Restart the receiver: power off, wait, power on.

        Whatever the plug says, the receiver always gets its power back at the
        end, and the restart counts for the one-an-hour limit: a plug that did
        turn off without telling us must never leave the Tado without power.
        """
        off = await self._power(False)
        self._cycle_at = time.time()
        if off:
            await asyncio.sleep(CYCLE_OFF_SECONDS)
        ok = await self._power(True)
        if off and ok:
            self._add_log(
                f"{why}: receptor reiniciado ({CYCLE_OFF_SECONDS} s sin corriente)"
            )
        elif ok:
            self._add_log(f"{why}: el enchufe no confirmó el apagado; receptor encendido")
        else:
            self._add_log(f"{why}: no se ha podido confirmar el encendido del receptor")
        self.manager.async_schedule_save()
        return off and ok

    async def _cut_and_stop(self, why: str) -> None:
        """Leave the receiver without power, so nobody overwrites the stop."""
        if self.plug and not self._cut:
            if not await self._power(False):
                await self._stop(why)  # the plug failed: try the stop anyway
                return
            self._cut, self._cut_at, self._powered_at = True, time.time(), None
            self._add_log(f"{why}: receptor sin corriente")
            self.manager.async_schedule_save()
        if not await self._stop(why) and self._cut:
            # Could not stop: give Tado its receiver back rather than nothing.
            await self._power(True)
            self._cut = False
            self.manager.async_schedule_save()

    async def async_cycle_now(self) -> None:
        """The button: restart the receiver by hand."""
        if not self.plug:
            raise HomeAssistantError("No hay enchufe del receptor en las opciones")
        async with self._lock:
            if self._cut:
                raise HomeAssistantError(
                    "El receptor está sin corriente por la parada: usa «Soltar la parada»"
                )
            await self._cycle("a mano")
        self.manager.async_notify()

    @property
    def entity_id(self) -> str | None:
        return self.manager.cfg.get(c.CONF_BRIDGE) or None

    def _add_log(self, text: str) -> None:
        self.log = ([f"{time.strftime('%d/%m %H:%M')} · {text}"] + self.log)[:10]
        _LOGGER.warning("Parada de seguridad: %s", text)

    # -- ebusd ---------------------------------------------------------------
    async def _send_set(self, payload: str) -> None:
        from homeassistant.components import mqtt

        topic = f"{self.manager.boiler.base}/{MESSAGE}/set"
        await mqtt.async_publish(self.manager.hass, topic, payload)

    async def _read(self) -> dict[str, Any] | None:
        """Ask for SetMode and wait for ebusd to publish all of it."""
        from homeassistant.components import mqtt

        hass = self.manager.hass
        if not await mqtt.async_wait_for_mqtt_client(hass):
            raise HomeAssistantError("MQTT no está disponible en Home Assistant")
        topic = f"{self.manager.boiler.base}/{MESSAGE}"
        seen: dict[str, str] = {}

        @callback
        def _received(msg: Any) -> None:
            name = str(msg.topic)[len(topic) :].strip("/")
            if name in ("get", "set") or str(msg.payload) == "":
                return
            if getattr(msg, "retain", False):
                return  # an old value kept by the broker: only fresh answers
            seen[name] = str(msg.payload)

        unsubscribe = [
            await mqtt.async_subscribe(hass, topic, _received),
            await mqtt.async_subscribe(hass, f"{topic}/+", _received),
        ]
        try:
            await mqtt.async_publish(hass, f"{topic}/get", "")
            for _ in range(READ_TIMEOUT * 2):
                fields = assemble(seen)
                if fields is not None:
                    self.diagnosis = "ebusd da SetMode completo"
                    return fields
                await asyncio.sleep(0.5)
        finally:
            for cancel in unsubscribe:
                cancel()
        self.diagnosis = self._diagnose(topic, seen)
        return None

    @staticmethod
    def _diagnose(topic: str, seen: dict[str, str]) -> str:
        if not seen:
            return (
                f"ebusd no ha publicado nada en {topic} ni en {topic}/… en "
                f"{READ_TIMEOUT} s (SetMode es pasivo: puede no publicarse hasta que "
                "el Tado lo mande, o su tema no es este)"
            )
        names = ", ".join(sorted(k or "(mensaje)" for k in seen))
        missing = [n for n in ORDER if n.lower() not in {k.lower() for k in seen}]
        if "" in seen:
            return f"Llega un mensaje que no se reconoce: {seen[''][:200]}"
        return f"Llegan solo estos campos: {names}. Faltan: {', '.join(missing)}"

    async def _set(self, stop: bool) -> tuple[str, bool | None]:
        """Send SetMode with disablehc changed. Returns (text, confirmed)."""
        boiler = self.manager.boiler
        if not boiler.allow_write:
            raise HomeAssistantError(
                "La escritura en la caldera está desactivada en las opciones"
            )
        fields = await self._read()
        payload = None if fields is None else build_payload(fields, stop)
        if fields is None or payload is None:
            raise HomeAssistantError(
                "No se envía nada: " + (self.diagnosis or "ebusd no da «SetMode»")
            )
        if stopped(fields) is stop:
            return ("ya estaba así", True)
        await self._send_set(payload)
        await asyncio.sleep(SETTLE_SECONDS)
        after = await self._read()
        if stopped(after) is stop:
            return ("comprobado", True)
        if after is None:
            return ("enviado sin comprobar", None)
        return ("la caldera lo ha pisado (el Tado sigue mandando)", False)

    # -- the user's buttons --------------------------------------------------
    async def async_dry_run(self) -> None:
        """Read and show what would be sent. Sends nothing."""
        fields = await self._read()
        payload = None if fields is None else build_payload(fields, True)
        if payload is None:
            self.status = f"Prueba: no se podría parar. {self.diagnosis}"
        else:
            self.status = f"Prueba, no se ha enviado nada. Se enviaría: {payload}"
        self._add_log(self.status)
        self.manager.async_notify()

    async def async_stop_now(self) -> None:
        async with self._lock:
            await self._stop("a mano")

    async def async_release_now(self) -> None:
        async with self._lock:
            await self._release("a mano")

    # -- automatic -----------------------------------------------------------
    async def async_check(self) -> None:
        """On every Bridge change, every five minutes and while holding."""
        async with self._lock:
            await self._check()

    async def _check(self) -> None:
        state = self.manager.hass.states.get(self.entity_id) if self.entity_id else None
        value = state.state if state else None
        now = time.time()
        if not self.enabled or not self.entity_id:
            if self.held or self._cut:
                await self._release("apagada")
            self.status = "Apagada" if not self.held else self.status
            self.manager.async_notify()
            return
        if self._cut and not self.held:
            # After a restart of Home Assistant: the receiver is still cut.
            self.held, self._held_since = True, now
            self._start_timer()
        if is_down(value):
            self._up_since = None
            self._down_since = self._down_since or now
            if not self.held:
                wait = self.delay_minutes * 60 - (now - self._down_since)
                if wait > 0:
                    self.status = (
                        "Bridge desconectado: se parará la calefacción en "
                        f"{wait / 60:.0f} min si no vuelve"
                    )
                elif self._failed_at and now - self._failed_at < RETRY_SECONDS:
                    pass  # failed a moment ago: do not hammer the bus
                elif self.plug and await self._try_restart(now):
                    pass  # restarting the receiver, or waiting for it
                else:
                    await self._cut_and_stop("Bridge de Tado desconectado")
            elif self.plug and self._cut:
                if now - self._cut_at >= RETRY_POWER_SECONDS:
                    if await self._power(True):
                        self._cut, self._powered_at = False, now
                        self._add_log("Se da corriente al receptor para ver si vuelve")
                        self.status = (
                            "Receptor con corriente otra vez: esperando 10 min a que "
                            "conecte"
                        )
                        self.manager.async_schedule_save()
                    else:
                        await self._stop("Bridge sigue desconectado", quiet=True)
                else:
                    await self._stop("Bridge sigue desconectado", quiet=True)
            elif self.plug and self._powered_at is not None:
                if now - self._powered_at < RECONNECT_WAIT:
                    pass  # the receiver has power again: give it time
                else:
                    await self._cut_and_stop("Sigue sin conectar")
            elif now - self._held_since > MAX_HOLD_SECONDS:
                await self._release("tiempo máximo (6 h) sin que vuelva el Bridge")
            else:
                await self._stop("Bridge sigue desconectado", quiet=True)
        else:
            self._down_since = None
            self._failed_at = None
            self._failure_told = False
            if self._episode_cycle is not None and not self.held and is_up(value):
                self._add_log("El receptor ha vuelto tras reiniciarlo")
                self._episode_cycle = None
            if self.held and is_up(value):
                self._up_since = self._up_since or now
                if now - self._up_since >= UP_SECONDS:
                    await self._release("Bridge de Tado conectado de nuevo")
            elif self.held:
                self.status = "Parada mantenida; el estado del Bridge no es claro"
            else:
                self.status = "Vigilando el Bridge de Tado"
        if self.held and self._powered_at is None:
            await self._check_burner(now)
        self.manager.async_notify()

    async def _check_burner(self, now: float) -> None:
        """Does the boiler really stop heating? Look at its heating burner."""
        manager = self.manager
        if not manager.cfg.get(c.CONF_BURNER_HEATING):
            self.burner = "sin dato"
            return
        if self._stopped_at is None:
            return
        heating = manager.is_on(c.CONF_BURNER_HEATING)
        dhw = manager.is_on(c.CONF_BURNER_DHW)
        if heating and not dhw:
            if now - self._stopped_at < BURNER_GRACE:
                self.burner = "esperando"
                return
            self.burner = "encendido"
            self.status = (
                "La caldera SIGUE CALENTANDO: la parada no surte efecto "
                "(quemador de calefacción encendido)"
            )
        else:
            self.burner = "apagado"
            if self.result == "confirmada" or self._cut:
                self.status = "Calefacción parada (comprobado: quemador apagado)"
        if self.burner != self._burner_told and self.burner in ("encendido", "apagado"):
            first = self._burner_told is None
            self._burner_told = self.burner
            if self.burner == "encendido":
                self._add_log(self.status)
                await self._tell(self.status)
            elif not first:
                self._add_log("El quemador de calefacción se ha apagado")

    async def _try_restart(self, now: float) -> bool:
        """First answer to a disconnection: restart the receiver once.

        True while that is going on (restarting, or waiting for it to come back);
        False when it is time to cut and stop."""
        if self._episode_cycle is None:
            if now - self._cycle_at < CYCLE_GAP:
                return False  # restarted less than an hour ago: go on
            self._episode_cycle = now
            self.status = "Reiniciando el receptor del Tado"
            if not await self._cycle("Bridge de Tado desconectado"):
                return False
            await self._tell(
                "El receptor del Tado no conectaba: se ha reiniciado. Si en 10 minutos "
                "no vuelve, se le quita la corriente y se para la calefacción."
            )
        if now - self._episode_cycle < RECONNECT_WAIT:
            left = (RECONNECT_WAIT - (now - self._episode_cycle)) / 60
            self.status = (
                f"Receptor reiniciado: esperando a que conecte ({left:.0f} min)"
            )
            return True
        return False

    async def _stop(self, why: str, quiet: bool = False) -> bool:
        try:
            text, confirmed = await self._set(True)
        except HomeAssistantError as err:
            self.status = f"No se pudo parar: {err}"
            self._failed_at = time.time()
            if not quiet and not self._failure_told:
                self._failure_told = True
                self._add_log(self.status)
                await self._tell(self.status)
            return False
        # Held means "keep asking for the stop until the Bridge is back", so
        # it is kept whatever the answer; the status says what really happened.
        if not self.held:
            self.held = True
            self._held_since = time.time()
            self._start_timer()
        before, self.result = self.result, RESULTS[confirmed]
        self.status = STOP_STATUS[confirmed].format(text=text)
        if not quiet or before != self.result:
            self._add_log(f"{why}: {self.status}")
            await self._tell(f"{why}. {self.status}.")
        if self._stopped_at is None:
            self._stopped_at = time.time()
        return True

    async def _release(self, why: str) -> None:
        if self._cut and await self._power(True):
            self._cut = False
            self._add_log(f"{why}: el receptor vuelve a tener corriente")
            self.manager.async_schedule_save()
        self._powered_at = None
        self._episode_cycle = None
        self._stopped_at = None
        self.burner = None
        self._burner_told = None
        try:
            text, confirmed = await self._set(False)
        except HomeAssistantError as err:
            self.status = f"No se pudo soltar la parada: {err}"
            self._add_log(self.status)
            await self._tell(self.status)
            return
        if confirmed is False:
            # Still stopped after asking to release: keep holding and say so.
            self.status = f"No se ha podido soltar la parada ({text})"
            self._add_log(f"{why}: {self.status}")
            await self._tell(self.status)
            return
        self.held = False
        self.result = None
        self._up_since = None
        self._stop_timer()
        self.status = "Vigilando el Bridge de Tado"
        if confirmed is None:
            self.status += " (parada soltada sin comprobar)"
        self._add_log(f"{why}: parada soltada ({text})")
        await self._tell(f"{why}. Se suelta la parada de la calefacción.", True)

    async def _tell(self, text: str, dismiss: bool = False) -> None:
        from homeassistant.components import persistent_notification

        hass = self.manager.hass
        if dismiss:
            persistent_notification.async_dismiss(hass, NOTIFICATION)
        else:
            persistent_notification.async_create(
                hass,
                text,
                title="Smart Condens: parada de seguridad",
                notification_id=NOTIFICATION,
            )
        await self.manager.async_send(text)

    # -- the repeat while holding --------------------------------------------
    def _start_timer(self) -> None:
        if self._unsub is None:
            self._unsub = async_track_time_interval(
                self.manager.hass,
                self._tick,
                timedelta(seconds=RESEND_SECONDS),
            )

    def _stop_timer(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def _tick(self, _now: Any) -> None:
        await self.async_check()

    @callback
    def async_shutdown(self) -> None:
        self._stop_timer()
