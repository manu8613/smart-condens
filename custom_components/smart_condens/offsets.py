"""Correct the temperature offset of the radiator valves from a room probe.

A radiator valve measures next to the radiator, so it reads more than the room,
and the difference grows while the radiator is hot. In automatic mode this module
keeps the offset of each valve so that the valve reads what the room probe reads.

Rules: nothing is written outside automatic mode, every change is bounded and
spaced out, and the value the valve had before is put back when the automation
stops for that room.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import calc
from . import const as c

if TYPE_CHECKING:
    from .manager import Manager

_LOGGER = logging.getLogger(__name__)

MODE_OFF = "off"
MODE_OBSERVE = "observe"
MODE_AUTO = "auto"
MODES = (MODE_OFF, MODE_OBSERVE, MODE_AUTO)

TADO = "tado"
NUMBER = "number"
CALIBRATION_KEYS = ("local_temperature_calibration", "local_temperature_offset")

LIMIT = 5.0  # never further than this from zero, whatever the valve allows
DEADBAND = 0.4
INTERVAL = 20 * 60  # between two changes of one valve
URGENT_INTERVAL = 10 * 60
SETTLE = 40 * 60  # longest wait for the valve to report the new reading
STEP = 1.0  # largest change at once
URGENT_STEP = 2.0
FAR = 2.5  # a difference this large is urgent
PROBE_MAX_AGE = 3 * 3600  # since anything was heard from the probe's device
PROBE_LOST = 30 * 60  # missing this long before the safe value is written
DAILY_WRITES = 30  # per valve; keeps a cloud API well within its quota
MAX_MISSES = 3  # changes without effect before leaving a valve alone that day
STEADY_MINUTES = 45  # a change is only judged with the radiator this stable
HOT_MINUTES = 20
COLD_MINUTES = 45
MIN_SAMPLES = 12

NO_PROBE = "Sin sonda propia"
NO_VALVE = "Válvula sin ajuste"
NO_DATA = "Sin datos"
OFF = "Apagado"
EXCLUDED = "Estancia excluida"
BLOCKED = "No responde: revisar"
HEATING_OFF = "Calefacción apagada"
PROBE_MISSING = "Sonda sin datos"
SAFE_VALUE = "Sonda sin datos: valor seguro"
UNRELIABLE = "Lectura no fiable"
WAITING = "Esperando lectura"
ADJUSTED = "Ajustado"
AT_LIMIT = "En el tope"
PROPOSAL = "Observando: hay propuesta"
PENDING = "Corrección pendiente"
CORRECTED = "Corregido"
DAILY_LIMIT = "Límite diario"
WRITE_ERROR = "Error al escribir"
RESTORING = "Devolviendo el valor original"


@dataclass
class Valve:
    """Where the offset of a valve is written and what it accepts."""

    kind: str
    entity: str
    applied: float
    step: float
    low: float
    high: float


@dataclass
class Memory:
    """What is kept per room."""

    enabled: bool = True
    blocked: bool = False
    # What we changed, so that it can be undone.
    managed: bool = False
    kind: str | None = None
    entity: str | None = None
    baseline: float | None = None
    restored_at: float | None = None
    # Last change, until its effect has been checked (reading is not None).
    written: float | None = None
    previous: float | None = None
    reading: float | None = None
    written_at: float | None = None
    misses: int = 0
    steady: float | None = None  # radiator state when the change was written
    day: str = ""
    writes: int = 0
    # Natural difference valve - probe, learnt with the radiator hot and cold.
    bias_hot: float | None = None
    hot_samples: int = 0
    bias_cold: float | None = None
    cold_samples: int = 0
    hot_since: float | None = None
    cold_since: float | None = None
    lost_since: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Memory:
        known = cls.__dataclass_fields__
        memory = cls(**{k: v for k, v in (data or {}).items() if k in known})
        # Timers do not survive a restart: the entities may not be there yet.
        memory.hot_since = memory.cold_since = memory.lost_since = None
        memory.steady = None
        return memory


@dataclass
class Plan:
    value: float | None  # None: nothing to change
    due: bool
    status: str


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if -1e6 < number < 1e6 else None


def limits(valve: Valve) -> tuple[float, float]:
    return max(valve.low, -LIMIT), min(valve.high, LIMIT)


def quantize(value: float, valve: Valve) -> float:
    low, high = limits(valve)
    stepped = round(value / valve.step) * valve.step
    return round(min(max(stepped, low), high), 2) + 0.0


def wrong_decision(reading: float, probe: float, target: float | None) -> bool:
    """The valve takes the opposite decision to the one the room needs."""
    if target is None or abs(reading - probe) < 0.7:
        return False
    return (reading >= target and probe <= target - 0.5) or (
        reading <= target - 0.5 and probe >= target
    )


def plan(
    now: float,
    reading: float,
    probe: float,
    target: float | None,
    valve: Valve,
    last_write: float | None,
) -> Plan:
    """The next offset, if the valve reading differs from the room probe."""
    error = reading - probe
    low, high = limits(valve)
    inside = low <= valve.applied <= high
    if inside and abs(error) <= max(DEADBAND, 0.75 * valve.step):
        return Plan(None, False, ADJUSTED)
    urgent = wrong_decision(reading, probe, target) or abs(error) >= FAR
    largest = max(valve.step, URGENT_STEP if urgent else STEP)
    wanted = quantize(valve.applied - error, valve)
    change = min(max(wanted - valve.applied, -largest), largest)
    value = quantize(valve.applied + change, valve)
    if abs(value - valve.applied) < valve.step / 2:
        at_limit = valve.applied - error < low or valve.applied - error > high
        return Plan(None, False, AT_LIMIT if at_limit else ADJUSTED)
    wait = URGENT_INTERVAL if urgent else INTERVAL
    due = last_write is None or now - last_write >= wait
    return Plan(value, due, PENDING if due else WAITING)


def stable_since(mem: Memory, now: float) -> float | None:
    """Since when the radiator has been hot or cold, if that is long enough."""
    since = mem.hot_since or mem.cold_since
    return since if since and now - since >= STEADY_MINUTES * 60 else None


def check_effect(
    mem: Memory, applied: float, step: float, reading: float, now: float
) -> bool:
    """Whether the last change can be judged yet, and count it if it did nothing.

    A change usually opens or closes the valve, and then the radiator moves the
    reading more than the offset does. So the reading is only judged when the
    radiator stayed in the same stable state since before the change.
    """
    if mem.reading is None or mem.written is None or mem.written_at is None:
        return True
    elapsed = now - mem.written_at
    if elapsed < URGENT_INTERVAL:
        return False
    if abs(applied - mem.written) > step / 2:
        if elapsed < SETTLE:
            return False
        mem.misses += 1  # the valve never took the value
    else:
        if reading == mem.reading and elapsed < SETTLE:
            return False
        expected = mem.written - (mem.previous or 0.0)
        steady = mem.steady is not None and mem.steady == (
            mem.hot_since or mem.cold_since
        )
        if steady and abs(expected) >= 0.9:
            moved = (reading - mem.reading) * (1 if expected > 0 else -1)
            mem.misses = 0 if moved >= 0.3 * abs(expected) else mem.misses + 1
    mem.reading = None
    return True


def learn(mem: Memory, bias: float | None, hot: bool | None, now: float) -> None:
    """Follow the radiator state and average the difference in each one."""
    if hot is None:
        mem.hot_since = mem.cold_since = None
    elif hot:
        mem.cold_since = None
        mem.hot_since = mem.hot_since or now
        if bias is not None and now - mem.hot_since >= HOT_MINUTES * 60:
            mem.hot_samples += 1
            mem.bias_hot = _average(mem.bias_hot, bias, mem.hot_samples)
    else:
        mem.hot_since = None
        mem.cold_since = mem.cold_since or now
        if bias is not None and now - mem.cold_since >= COLD_MINUTES * 60:
            mem.cold_samples += 1
            mem.bias_cold = _average(mem.bias_cold, bias, mem.cold_samples)


def stuck(mem: Memory, status: str, error: float, now: float) -> bool:
    """At the limit and still far off with a cold radiator: it is not responding."""
    return (
        status == AT_LIMIT
        and abs(error) >= FAR
        and mem.cold_since is not None
        and stable_since(mem, now) is not None
        and mem.written_at is not None
        and now - mem.written_at >= SETTLE
    )


def _average(old: float | None, new: float, samples: int) -> float:
    if old is None:
        return round(new, 3)
    return round(old + (new - old) / min(samples, 100), 3)


async def async_write(
    hass: HomeAssistant, kind: str, entity: str, value: float
) -> bool:
    if kind == TADO:
        domain, service = "tado", "set_climate_temperature_offset"
        data = {"entity_id": entity, "offset": value}
    else:
        domain, service = "number", "set_value"
        data = {"entity_id": entity, "value": value}
    state = hass.states.get(entity)
    if state is None or state.state == STATE_UNAVAILABLE:
        return False
    try:
        await hass.services.async_call(domain, service, data, blocking=True)
    except Exception as err:  # noqa: BLE001 - any integration error means "not done"
        _LOGGER.warning("No se ha podido ajustar %s: %s", entity, err)
        return False
    return True


def applied_value(hass: HomeAssistant, kind: str, entity: str) -> float | None:
    state = hass.states.get(entity)
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    if kind == TADO:
        return _number(state.attributes.get("offset_celsius"))
    return _number(state.state)


async def async_restore_stored(hass: HomeAssistant, data: dict[str, Any]) -> None:
    """Put the original values back when the integration is removed."""
    pending = list(data.get("orphans", []))
    for saved in data.get("rooms", {}).values():
        mem = Memory.from_dict(saved)
        if mem.managed and mem.entity and mem.baseline is not None:
            pending.append(
                {"kind": mem.kind, "entity": mem.entity, "value": mem.baseline}
            )
    for item in pending:
        if not await async_write(hass, item["kind"], item["entity"], item["value"]):
            _LOGGER.warning(
                "Pon a mano %s en %s: no se ha podido restaurar",
                item["value"],
                item["entity"],
            )


class Offsets:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.hass = manager.hass
        self.mode = MODE_OBSERVE
        self.memory: dict[str, Memory] = {}
        self.orphans: list[dict[str, Any]] = []
        self.status: dict[str, str] = {}
        self.proposed: dict[str, float | None] = {}
        self._lock = asyncio.Lock()

    # --- storage ----------------------------------------------------------------
    def load(self, data: dict[str, Any]) -> None:
        mode = data.get("mode", MODE_OBSERVE)
        self.mode = mode if mode in MODES else MODE_OBSERVE
        saved = data.get("rooms", {})
        self.memory = {
            sid: Memory.from_dict(saved.get(sid)) for sid in self.manager.rooms
        }
        self.orphans = list(data.get("orphans", []))
        # A removed room leaves its valve as it was before.
        for sid, old in saved.items():
            if sid not in self.memory:
                self._orphan(Memory.from_dict(old))

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "rooms": {sid: asdict(m) for sid, m in self.memory.items()},
            "orphans": self.orphans,
        }

    def _orphan(self, mem: Memory) -> None:
        if mem.managed and mem.entity and mem.baseline is not None:
            self.orphans.append(
                {"kind": mem.kind, "entity": mem.entity, "value": mem.baseline}
            )

    # --- reading ----------------------------------------------------------------
    def has_probe(self, sid: str) -> bool:
        """A probe of its own: configured and not part of the valve itself."""
        room = self.manager.rooms[sid]
        probe = room.get(c.CONF_TEMP)
        if not probe:
            return False
        registry = er.async_get(self.hass)
        sensor = registry.async_get(probe)
        climate = registry.async_get(room[c.CONF_CLIMATE])
        return not (
            sensor
            and climate
            and sensor.device_id
            and sensor.device_id == climate.device_id
        )

    def valve(self, sid: str) -> Valve | None:
        if self.hass.config.units.temperature_unit != UnitOfTemperature.CELSIUS:
            return None
        climate_id = self.manager.rooms[sid][c.CONF_CLIMATE]
        registry = er.async_get(self.hass)
        if (entry := registry.async_get(climate_id)) is None:
            return None
        if entry.platform == TADO:
            applied = applied_value(self.hass, TADO, climate_id)
            if applied is None:
                return None
            return Valve(TADO, climate_id, applied, 0.1, -10.0, 10.0)
        if not entry.device_id:
            return None
        for other in er.async_entries_for_device(registry, entry.device_id):
            names = f"{other.unique_id} {other.entity_id} {other.translation_key}"
            if other.domain != NUMBER or not any(k in names for k in CALIBRATION_KEYS):
                continue
            applied = applied_value(self.hass, NUMBER, other.entity_id)
            if applied is None:
                continue
            attrs = self.hass.states.get(other.entity_id).attributes
            step = _number(attrs.get("step")) or 1.0
            low, high = _number(attrs.get("min")), _number(attrs.get("max"))
            if low is None or high is None or step <= 0:
                continue
            return Valve(NUMBER, other.entity_id, applied, step, low, high)
        return None

    def _last_heard(self, entity_id: str) -> float:
        """Latest report of any entity of the same device.

        An unchanged temperature is often not reported again (MQTT sensors are only
        written when they change), while battery, humidity or signal still are.
        """
        registry = er.async_get(self.hass)
        ids = [entity_id]
        if (entry := registry.async_get(entity_id)) and entry.device_id:
            ids += [
                other.entity_id
                for other in er.async_entries_for_device(registry, entry.device_id)
            ]
        states = (self.hass.states.get(i) for i in ids)
        return max(
            (
                s.last_reported.timestamp()
                for s in states
                if s is not None and s.state != STATE_UNAVAILABLE
            ),
            default=0.0,
        )

    def _probe(self, sid: str, now: float) -> float | None:
        entity_id = self.manager.rooms[sid][c.CONF_TEMP]
        state = self.hass.states.get(entity_id)
        value = None if state is None else _number(state.state)
        if value is None or not 3 <= value <= 40:
            return None
        return value if now - self._last_heard(entity_id) <= PROBE_MAX_AGE else None

    def _climate(self, sid: str) -> tuple[str | None, float | None, float | None]:
        """State, valve reading and target."""
        state = self.hass.states.get(self.manager.rooms[sid][c.CONF_CLIMATE])
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None, None, None
        return (
            state.state,
            _number(state.attributes.get("current_temperature")),
            _number(state.attributes.get("temperature")),
        )

    def bias(self, sid: str) -> float | None:
        """Difference valve - probe there would be with no offset at all."""
        if not self.has_probe(sid) or (valve := self.valve(sid)) is None:
            return None
        _, reading, _ = self._climate(sid)
        probe = self._probe(sid, dt_util.utcnow().timestamp())
        if reading is None or probe is None:
            return None
        return round(reading - valve.applied - probe, 1)

    def details(self, sid: str) -> dict[str, Any]:
        mem = self.memory[sid]
        valve = self.valve(sid) if self.has_probe(sid) else None

        def rounded(value: float | None) -> float | None:
            return None if value is None else round(value, 1)

        return {
            "valve_type": None if valve is None else valve.kind,
            "applied": None if valve is None else valve.applied,
            "proposed": self.proposed.get(sid),
            "original": mem.baseline if mem.managed else None,
            "bias_hot": rounded(mem.bias_hot),
            "hot_samples": mem.hot_samples,
            "bias_cold": rounded(mem.bias_cold),
            "cold_samples": mem.cold_samples,
            "writes_today": (
                mem.writes if mem.day == dt_util.now().date().isoformat() else 0
            ),
            "last_write": (
                None
                if mem.written_at is None
                else dt_util.utc_from_timestamp(mem.written_at).isoformat()
            ),
        }

    # --- changes asked by the user ----------------------------------------------
    async def async_set_mode(self, mode: str) -> None:
        if mode not in MODES:
            return
        self.mode = mode
        await self.async_step(tick=False)

    async def async_adjust_now(self) -> None:
        """The button: look at every room now and write what is needed without
        waiting for the 10-20 minutes between changes. Only in Automatic, and it
        keeps every other guard: limits, daily writes, and waiting for the last
        change to show on the reading."""
        if self.mode != MODE_AUTO:
            raise HomeAssistantError(
                "«Ajustar ahora» solo funciona con el modo en Automático"
            )
        await self.async_step(tick=True, force=True)

    async def async_set_enabled(self, sid: str, enabled: bool) -> None:
        mem = self.memory[sid]
        mem.enabled = enabled
        if enabled:
            mem.blocked, mem.misses, mem.reading = False, 0, None
        await self.async_step(tick=False)

    async def async_release(self) -> None:
        """Put every valve back, because the integration is being disabled."""
        async with self._lock:
            for mem in self.memory.values():
                await self._restore(mem)

    # --- the loop ---------------------------------------------------------------
    async def async_step(self, tick: bool = True, force: bool = False) -> None:
        """Look at every room. Corrections are only written on the periodic tick,
        or at once when `force` is set (the button)."""
        async with self._lock:
            for item in list(self.orphans):
                if await async_write(
                    self.hass, item["kind"], item["entity"], item["value"]
                ):
                    self.orphans.remove(item)
            for sid in self.manager.rooms:
                self.proposed[sid] = None
                self.status[sid] = await self._room(sid, tick, force)
        self.manager.async_notify()
        self.manager.async_schedule_save()

    async def _restore(self, mem: Memory) -> bool:
        """Put back the value the valve had before we touched it."""
        if not mem.managed or mem.entity is None or mem.baseline is None:
            mem.managed = False
            return True
        # Always written: the entity may not show our last change yet.
        if not await async_write(self.hass, mem.kind, mem.entity, mem.baseline):
            return False
        mem.managed = False
        mem.restored_at = dt_util.utcnow().timestamp()
        mem.written = mem.reading = mem.written_at = None
        await self.manager.async_save()
        return True

    async def _room(self, sid: str, tick: bool, force: bool = False) -> str:
        mem = self.memory[sid]
        now = dt_util.utcnow().timestamp()
        today = dt_util.now().date().isoformat()
        if mem.day != today:  # a valve given up on is tried again next day
            mem.day, mem.writes, mem.misses, mem.blocked = today, 0, 0, False

        if not self.has_probe(sid):
            return NO_PROBE if await self._restore(mem) else RESTORING
        stopped = (
            OFF
            if self.mode == MODE_OFF
            else EXCLUDED
            if not mem.enabled
            else BLOCKED
            if mem.blocked
            else None
        )
        if (stopped or self.mode != MODE_AUTO) and not await self._restore(mem):
            return RESTORING
        if stopped:
            return stopped

        valve = self.valve(sid)
        if valve and mem.managed and mem.entity != valve.entity:
            # The room now has another valve: undo the old one first.
            self._orphan(mem)
            mem.managed, mem.reading, mem.restored_at = False, None, None
        hvac, reading, target = self._climate(sid)
        if hvac is None:
            return NO_DATA
        if valve is None:
            return NO_VALVE
        if hvac == "off":
            return HEATING_OFF
        probe = self._probe(sid, now)
        if probe is None:
            return await self._without_probe(mem, valve, now, tick)
        mem.lost_since = None
        if reading is None:
            return NO_DATA
        if abs(reading - probe) > 10:
            return UNRELIABLE

        if tick:
            demand = self.manager._demand(self.manager.rooms[sid])
            flow = self.manager.value(c.CONF_FLOW)
            dhw = self.manager.is_on(c.CONF_BURNER_DHW)
            hot = (
                None
                if demand is None
                else demand > 0 and calc.circulating(flow, probe, dhw)
            )
            # Right after a change the reading may not show it yet.
            settled = mem.written_at is None or now - mem.written_at >= URGENT_INTERVAL
            bias = reading - valve.applied - probe if settled else None
            learn(mem, bias, hot, now)

        if self.mode == MODE_AUTO:
            if not check_effect(mem, valve.applied, valve.step, reading, now):
                return WAITING
            if mem.misses >= MAX_MISSES:
                mem.blocked = True
                await self._restore(mem)
                return BLOCKED

        step = plan(now, reading, probe, target, valve, mem.written_at)
        if self.mode == MODE_AUTO and stuck(mem, step.status, reading - probe, now):
            mem.blocked = True
            await self._restore(mem)
            return BLOCKED
        self.proposed[sid] = step.value
        if step.value is None:
            return step.status
        if self.mode != MODE_AUTO:
            return PROPOSAL
        if not (step.due or force) or not tick:
            return step.status
        result = await self._change(mem, valve, step.value, reading, now)
        if result == CORRECTED:
            self.proposed[sid] = None
        return result

    async def _without_probe(
        self, mem: Memory, valve: Valve, now: float, tick: bool
    ) -> str:
        """Do not leave the correction of a hot radiator with nobody watching it."""
        mem.lost_since = mem.lost_since or now
        if self.mode != MODE_AUTO or not mem.managed:
            return PROBE_MISSING
        if not tick or now - mem.lost_since < PROBE_LOST:
            return PROBE_MISSING
        if mem.bias_cold is not None and mem.cold_samples >= MIN_SAMPLES:
            safe = quantize(-mem.bias_cold, valve)
        elif mem.baseline is not None:
            safe = mem.baseline
        else:
            return PROBE_MISSING
        if abs(safe - valve.applied) < valve.step / 2:
            return SAFE_VALUE
        if mem.written_at is not None and now - mem.written_at < INTERVAL:
            return PROBE_MISSING
        result = await self._change(mem, valve, safe, None, now)
        return SAFE_VALUE if result == CORRECTED else result

    async def _change(
        self,
        mem: Memory,
        valve: Valve,
        value: float,
        reading: float | None,
        now: float,
    ) -> str:
        if mem.writes >= DAILY_WRITES:
            return DAILY_LIMIT
        if not mem.managed:
            # Just after restoring, the entity may still show our own value.
            recent = mem.restored_at is not None and now - mem.restored_at < SETTLE
            if not recent or mem.entity != valve.entity or mem.baseline is None:
                mem.baseline = valve.applied
            mem.managed, mem.kind, mem.entity = True, valve.kind, valve.entity
            # Saved before writing, so the original is never lost.
            await self.manager.async_save()
        mem.writes += 1
        mem.written_at = now
        mem.steady = stable_since(mem, now)
        if not await async_write(self.hass, valve.kind, valve.entity, value):
            mem.reading = None
            return WRITE_ERROR
        mem.previous, mem.written, mem.reading = valve.applied, value, reading
        return CORRECTED
