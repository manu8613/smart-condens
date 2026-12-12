"""Passive sniffer: what the Tado sends on the eBUS, what ebusd complains about, and
what the network says when the Tado Bridge drops. It only listens: it never sends
anything to the bus, to ebusd or to the Bridge (the checks after a drop are a ping
and two plain TCP connections from Home Assistant).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from . import const as c

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

# Messages the controller (the Tado) writes to the boiler. Only SetMode is checked
# against ebusd-configuration (hcmode_inc.tsp, passive write).
CONTROLLER = {"SetMode"}
KIND_LABEL = {"ebus": "eBUS", "ebusd": "ebusd", "bridge": "Bridge", "red": "Red"}
FILTERS = {
    "all": None,
    "tado": {"ebus"},
    "errors": {"ebusd"},
    "network": {"bridge", "red"},
}
MAX_ROWS = 300
SHOWN_ROWS = 60
HEARTBEAT = 300  # an unchanged controller message is noted every five minutes
LOG_POLL = 60
DIAG_AFTER = (30, 300)  # seconds after a drop
CLOUD_HOST = ("my.tado.com", 443)
INTERNET_HOST = ("1.1.1.1", 443)
PROBLEM = re.compile(
    r"arbitration|ERR:|error|timeout|collision|signal|unexpected|invalid|reset|"
    r"lost|failed",
    re.IGNORECASE,
)
HOST_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]*$")


@dataclass
class Row:
    t: float
    kind: str
    what: str
    detail: str

    def as_list(self) -> list[Any]:
        return [self.t, self.kind, self.what, self.detail]


def interpret(ping: bool | None, internet: bool, cloud: bool) -> str:
    """Plain-words reading of the three checks made after the Bridge drops."""
    if not internet:
        return "Home Assistant no tiene internet: router u operador"
    if ping is False:
        return (
            "El Bridge no responde en la red: sin corriente, cable o Wi-Fi, "
            "o ha cambiado de IP"
        )
    if not cloud:
        return (
            "Hay internet pero no se llega a la nube de Tado: fallo de Tado o "
            "algo lo bloquea (DNS, cortafuegos)"
        )
    if ping is True:
        return (
            "El Bridge está en la red y la nube de Tado responde: el fallo está "
            "entre el Bridge y la nube. Reiniciar el Bridge suele arreglarlo"
        )
    return (
        "Internet y la nube de Tado bien. Sin la IP del Bridge en las opciones "
        "no se puede saber más"
    )


def values_of(payload: str) -> dict[str, str]:
    """Field -> value from an ebusd payload (JSON message or a single value)."""
    try:
        data = json.loads(payload)
    except ValueError:
        return {"": payload.strip()}
    if isinstance(data, dict):
        if isinstance(data.get("fields"), dict):
            data = data["fields"]
        out: dict[str, str] = {}
        for name, item in data.items():
            value = item.get("value") if isinstance(item, dict) else item
            if not isinstance(value, (dict, list)):
                out[name] = str(value)
        return out
    return {"": str(data)}


def changes(before: dict[str, str] | None, after: dict[str, str]) -> str:
    if before is None:
        return "primer valor: " + _short(after)
    diff = [
        f"{k or 'valor'} {before.get(k, '—')}→{v}"
        for k, v in after.items()
        if before.get(k) != v
    ]
    return "; ".join(diff)


def _short(values: dict[str, str], limit: int = 120) -> str:
    text = "; ".join(f"{k}={v}" if k else v for k, v in values.items())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clean(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ").replace("\r", " ").strip()


async def _tcp(host: str, port: int) -> bool:
    try:
        async with asyncio.timeout(4):
            _, writer = await asyncio.open_connection(host, port)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


async def _ping(host: str) -> bool | None:
    if not HOST_OK.match(host):
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping",
            "-c",
            "1",
            "-W",
            "2",
            host,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(6):
            return await proc.wait() == 0
    except TimeoutError:
        proc.kill()
        return False


class Sniffer:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.rows: deque[Row] = deque(maxlen=MAX_ROWS)
        self.filter = "all"
        self.logs_note = ""
        self._last: dict[str, dict[str, str]] = {}
        self._summary: dict[str, dict[str, Any]] = {}
        self._row_at: dict[str, float] = {}
        self._signal: str | None = None
        self._uptime: float | None = None
        self._last_line = ""
        self._down_at: float | None = None
        self._unsub: list[Callable[[], None]] = []
        self._poke_unsub: Callable[[], None] | None = None

    # -- storage -------------------------------------------------------------
    def load(self, data: dict[str, Any]) -> None:
        if data.get("filter") in FILTERS:
            self.filter = data["filter"]
        for t, kind, what, detail in data.get("rows", []):
            self.rows.append(Row(float(t), str(kind), str(what), str(detail)))

    def as_dict(self) -> dict[str, Any]:
        return {
            "filter": self.filter,
            "rows": [r.as_list() for r in list(self.rows)[-100:]],
        }

    # -- start / stop --------------------------------------------------------
    async def async_start(self) -> None:
        from homeassistant.components import mqtt

        root = self.manager.boiler.base.split("/")[0]
        loaded = [
            e
            for e in self.manager.hass.config_entries.async_entries("mqtt")
            if e.state is ConfigEntryState.LOADED
        ]
        try:
            if loaded and await mqtt.async_wait_for_mqtt_client(self.manager.hass):
                self._unsub.append(
                    await mqtt.async_subscribe(
                        self.manager.hass, f"{root}/#", self._on_message
                    )
                )
        except Exception:  # noqa: BLE001 - the sniffer must never stop the rest
            _LOGGER.warning("El esnifador no pudo suscribirse a MQTT")
        if self.slug:
            self._unsub.append(
                async_track_time_interval(
                    self.manager.hass, self._poll, timedelta(seconds=LOG_POLL)
                )
            )

    @callback
    def async_shutdown(self) -> None:
        for cancel in self._unsub:
            cancel()
        self._unsub = []
        if self._poke_unsub:
            self._poke_unsub()
            self._poke_unsub = None

    @property
    def slug(self) -> str:
        return str(self.manager.cfg.get(c.CONF_EBUSD_ADDON) or "").strip()

    @property
    def bridge_host(self) -> str:
        return str(self.manager.cfg.get(c.CONF_BRIDGE_HOST) or "").strip()

    # -- rows ----------------------------------------------------------------
    def add(self, kind: str, what: str, detail: str) -> None:
        self.rows.append(Row(time.time(), kind, clean(what), clean(detail)))
        self._poke()

    def _poke(self) -> None:
        """Refresh the entities, at most every five seconds."""
        if self._poke_unsub is not None:
            return

        @callback
        def _go(_now: Any) -> None:
            self._poke_unsub = None
            self.manager.async_notify()

        self._poke_unsub = async_call_later(self.manager.hass, 5, _go)

    # -- ebusd over MQTT -----------------------------------------------------
    @callback
    def _on_message(self, msg: Any) -> None:
        parts = str(msg.topic).split("/")[1:]
        payload = str(msg.payload)
        if not parts or parts[-1] in ("set", "get") or payload == "":
            return
        if parts[0] == "global":
            self._on_global(parts[1:], payload)
            return
        if len(parts) < 2:
            return
        name = parts[1]  # <root>/<circuit>/<message>[/<field>]
        values = values_of(payload)
        if len(parts) > 2:  # one topic per field
            values = {parts[2]: values.get("", payload.strip())}
        before = self._last.get(name)
        merged = {**(before or {}), **values}
        self._last[name] = merged
        now = time.time()
        item = self._summary.setdefault(
            name, {"count": 0, "first": now, "changed": now}
        )
        item["count"] += 1
        item["seen"] = now
        item["value"] = _short(merged)
        diff = changes(before, merged)
        if diff:
            item["changed"] = now
        if name in CONTROLLER and (
            diff or now - self._row_at.get(name, 0) >= HEARTBEAT
        ):
            self._row_at[name] = now
            self.add("ebus", name, diff or "sin cambios (latido)")

    def _on_global(self, parts: list[str], payload: str) -> None:
        topic = "/".join(parts)
        if topic == "signal" and payload != self._signal:
            old, self._signal = self._signal, payload
            if old is not None:
                lost = payload.lower() in ("false", "0", "no")
                self.add(
                    "ebusd",
                    "señal del bus",
                    "PERDIDA: ebusd no oye el bus" if lost else "recuperada",
                )
        elif topic == "uptime":
            try:
                uptime = float(payload)
            except ValueError:
                return
            if self._uptime is not None and uptime < self._uptime - 5:
                self.add("ebusd", "ebusd", "se ha reiniciado")
            self._uptime = uptime

    # -- ebusd add-on log ----------------------------------------------------
    async def _poll(self, _now: Any) -> None:
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token or not self.slug:
            self.logs_note = "Sin acceso al registro del add-on de ebusd"
            return
        try:
            async with asyncio.timeout(10):
                response = await async_get_clientsession(self.manager.hass).get(
                    f"http://supervisor/addons/{self.slug}/logs",
                    headers={"Authorization": f"Bearer {token}"},
                )
                text = await response.text()
            if response.status != 200:
                self.logs_note = f"El registro de ebusd da error {response.status}"
                return
        except (OSError, TimeoutError):
            self.logs_note = "No se pudo leer el registro del add-on de ebusd"
            return
        self.logs_note = ""
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if self._last_line in lines:
            new = lines[len(lines) - lines[::-1].index(self._last_line) :]
        else:
            new = lines[-20:] if self._last_line else []
        if lines:
            self._last_line = lines[-1]
        for line in new:
            if PROBLEM.search(line):
                self.add("ebusd", "registro", line[:180])

    # -- the Bridge ----------------------------------------------------------
    def bridge_changed(self, state: str | None) -> None:
        from .safestop import is_down

        now = time.time()
        down = is_down(state)
        if down and self._down_at is None:
            self._down_at = now
            near = sum(
                1 for r in self.rows if r.kind == "ebusd" and now - 300 <= r.t <= now
            )
            self.add(
                "bridge",
                "Bridge de Tado",
                f"Desconectado ({state}). Avisos de ebusd en los 5 min anteriores: "
                f"{near}",
            )
            for delay in DIAG_AFTER:
                async_call_later(self.manager.hass, delay, self._diagnose)
        elif not down and self._down_at is not None:
            minutes = (now - self._down_at) / 60
            self._down_at = None
            self.add(
                "bridge", "Bridge de Tado", f"Conectado de nuevo tras {minutes:.0f} min"
            )

    async def _diagnose(self, _now: Any) -> None:
        if self._down_at is None:
            return
        host = self.bridge_host
        ping, internet, cloud = await asyncio.gather(
            _ping(host) if host else asyncio.sleep(0, None),
            _tcp(*INTERNET_HOST),
            _tcp(*CLOUD_HOST),
        )
        waited = (time.time() - self._down_at) / 60
        self.add(
            "red",
            f"Comprobación a los {waited:.0f} min",
            f"Bridge {_word(ping)} · internet {_word(internet)} · nube de Tado "
            f"{_word(cloud)}. {interpret(ping, internet, cloud)}",
        )

    # -- what the panel shows ------------------------------------------------
    def table(self) -> list[dict[str, str]]:
        kinds = FILTERS.get(self.filter)
        out = []
        for row in reversed(self.rows):
            if kinds is not None and row.kind not in kinds:
                continue
            when = dt_util.as_local(dt_util.utc_from_timestamp(row.t))
            out.append(
                {
                    "hora": when.strftime("%d/%m %H:%M:%S"),
                    "tipo": KIND_LABEL.get(row.kind, row.kind),
                    "mensaje": row.what,
                    "detalle": row.detail,
                }
            )
            if len(out) >= SHOWN_ROWS:
                break
        return out

    def summary(self) -> list[dict[str, str]]:
        now = time.time()
        out = []
        ordered = sorted(
            self._summary.items(), key=lambda kv: kv[1]["seen"], reverse=True
        )
        for name, item in ordered[:40]:
            out.append(
                {
                    "mensaje": name,
                    "origen": "Tado" if name in CONTROLLER else "caldera/otros",
                    "veces": str(item["count"]),
                    "ultimo": clean(item["value"]),
                    "visto": _ago(now - item["seen"]),
                    "cambio": _ago(now - item["changed"]),
                }
            )
        return out

    def status(self) -> str:
        now = time.time()
        recent = [r for r in self.rows if now - r.t <= 86400]
        tado = sum(1 for r in recent if r.kind == "ebus")
        errors = sum(1 for r in recent if r.kind == "ebusd")
        drops = sum(
            1 for r in recent if r.kind == "bridge" and r.detail.startswith("Desconect")
        )
        return (
            f"24 h: {tado} cambios del Tado · {errors} avisos de ebusd · "
            f"{drops} caídas del Bridge"
        )


def _word(value: bool | None) -> str:
    return "sin dato" if value is None else ("responde" if value else "NO responde")


def _ago(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"
