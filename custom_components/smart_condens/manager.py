"""Reads the user's entities, keeps the history and computes the indicators."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import calc, gastur
from . import const as c
from .boiler import Boiler
from .bridge import BridgeWatch
from .comms import Comms
from .counters import Counters
from .curve import Curve
from .demand import DemandWatch
from .curve import sensor_fresh as curve_sensor_fresh
from .offsets import Offsets
from .poller import Poller
from .safestop import SafeStop
from .sniffer import Sniffer

_LOGGER = logging.getLogger(__name__)

type SmartCondensConfigEntry = ConfigEntry[Manager]

# The Tado repeats its messages every ~20 s; older ones cannot be compared.
FLOW_ORDER_MAX_AGE = 90

EXTERNAL_SERIES = {
    "cost": ("Coste diario de gas", "EUR"),
    "diff": ("Gas: más (+) o menos (−) que antes", "EUR"),
    "heat": ("Gas de calefacción por día", "kWh"),
}
CONDENSING_SERIES = {
    "efficiency": "Rendimiento estimado en calefacción",
    "condensing": "Tiempo de calefacción condensando",
}


def settings(entry: ConfigEntry) -> dict[str, Any]:
    """The options form is complete, so once saved it replaces the first setup."""
    return dict(entry.options or entry.data)


def statistic_id(entry: ConfigEntry, series: str) -> str:
    return f"{c.DOMAIN}:{entry.entry_id.lower()}_{series}"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if -1e12 < number < 1e12 else None


@dataclass
class RoomValues:
    temp: float | None
    source: str
    target: float | None
    demand: float | None
    valve_temp: float | None
    offset: float | None
    valve: str
    watts: int | None
    advice: str


class Manager:
    def __init__(self, hass: HomeAssistant, entry: SmartCondensConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.cfg = settings(entry)
        self.rooms: dict[str, dict[str, Any]] = {
            sid: dict(sub.data)
            for sid, sub in entry.subentries.items()
            if sub.subentry_type == c.SUBENTRY_ROOM
        }
        self.state: dict[str, calc.RoomState] = {}
        self.returns: list[list[float]] = []
        self.trials: dict[str, dict[str, float]] = {}
        self.flow_set = c.DEFAULT_FLOW_SET
        self.gas: dict[str, Any] = {}
        self._listeners: list[Callable[[], None]] = []
        self._store: Store[dict[str, Any]] = Store(
            hass, c.STORAGE_VERSION, f"{c.DOMAIN}.{entry.entry_id}"
        )
        self.boiler = Boiler(
            hass,
            self.cfg.get(c.CONF_MQTT_TOPIC) or "ebusd",
            self.cfg.get(c.CONF_CIRCUIT) or "bai",
            bool(self.cfg.get(c.CONF_ALLOW_WRITE)),
            self.async_notify,
        )
        self.boiler.on_limit = self._boiler_limit
        self.boiler.measure = self._flow_orders
        self.offsets = Offsets(self)
        self.curve = Curve(self)
        self.bridge = BridgeWatch(self)
        self.comms = Comms(self)
        self.safestop = SafeStop(self)
        self.sniffer = Sniffer(self)
        self.counters = Counters(self)
        self.poller = Poller(self)
        self.demand = DemandWatch(self)

    # --- storage and listeners -------------------------------------------------
    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        saved = data.get("rooms", {})
        self.state = {
            sid: calc.RoomState.from_dict(saved.get(sid)) for sid in self.rooms
        }
        self.returns = data.get("returns", [])
        self.trials = data.get("trials", {})
        self.flow_set = data.get("flow_set", c.DEFAULT_FLOW_SET)
        self.boiler.log = data.get("boiler_log", [])
        self.offsets.load(data.get("offsets", {}))
        self.curve.load(data.get("curve", {}))
        self.comms.load(data.get("comms", {}))
        self.safestop.load(data.get("safestop", {}))
        self.sniffer.load(data.get("sniffer", {}))
        self.counters.load(data.get("counters", {}))
        self.poller.load(data.get("poller", {}))
        self.demand.load(data.get("demand", {}))

    def _data(self) -> dict[str, Any]:
        return {
            "rooms": {sid: s.as_dict() for sid, s in self.state.items()},
            "returns": self.returns,
            "trials": self.trials,
            "flow_set": self.flow_set,
            "boiler_log": self.boiler.log,
            "offsets": self.offsets.as_dict(),
            "curve": self.curve.as_dict(),
            "comms": self.comms.as_dict(),
            "safestop": self.safestop.as_dict(),
            "sniffer": self.sniffer.as_dict(),
            "counters": self.counters.as_dict(),
            "poller": self.poller.as_dict(),
            "demand": self.demand.as_dict(),
        }

    async def async_save(self) -> None:
        await self._store.async_save(self._data())

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def async_schedule_save(self) -> None:
        self._store.async_delay_save(self._data, 10)

    @callback
    def async_start(self) -> None:
        watched = {
            self.cfg.get(key)
            for key in (
                c.CONF_OUTDOOR,
                c.CONF_FLOW,
                c.CONF_RETURN,
                c.CONF_BURNER_HEATING,
                c.CONF_BURNER_DHW,
                c.CONF_STARTS,
                c.CONF_BRIDGE,
                c.CONF_FLOW_REQUESTED,
                c.CONF_FLOW_APPLIED,
            )
        }
        for room in self.rooms.values():
            watched |= {
                room.get(c.CONF_TEMP),
                room.get(c.CONF_CLIMATE),
                room.get(c.CONF_DEMAND),
            }
        unload = self.entry.async_on_unload
        self.entry.async_create_task(
            self.hass, self.sniffer.async_start(), "smart_condens_sniffer"
        )
        self.poller.async_start()
        unload(self.poller.async_shutdown)
        self.demand.async_start()
        unload(self.demand.async_shutdown)
        unload(
            async_track_state_change_event(
                self.hass, [e for e in watched if e], self._changed
            )
        )
        unload(async_track_time_change(self.hass, self._hourly, minute=0, second=10))
        unload(
            async_track_time_interval(
                self.hass, self._five_minutes, timedelta(minutes=5)
            )
        )
        if price := self.gas_tur.get(gastur.PRICE):
            unload(
                async_track_state_change_event(self.hass, [price], self._prices_changed)
            )
        for hour, minute in ((0, 20), (6, 0)):
            unload(
                async_track_time_change(
                    self.hass, self._daily, hour=hour, minute=minute, second=0
                )
            )

    # --- reading entities ------------------------------------------------------
    def value(self, key: str) -> float | None:
        entity_id = self.cfg.get(key)
        if not entity_id or (state := self.hass.states.get(entity_id)) is None:
            return None
        return _number(state.state)

    def _reported(self, key: str) -> float | None:
        """When the entity last reported, even with the same value."""
        entity_id = self.cfg.get(key)
        if not entity_id or (state := self.hass.states.get(entity_id)) is None:
            return None
        when = getattr(state, "last_reported", None) or state.last_updated
        return when.timestamp()

    def is_on(self, key: str) -> bool:
        entity_id = self.cfg.get(key)
        return bool(entity_id) and self.hass.states.is_state(entity_id, "on")

    def _demand(self, room: dict[str, Any]) -> float | None:
        """0 = not asking for heat, >0 asking (percentage if known)."""
        climate = self.hass.states.get(room[c.CONF_CLIMATE])
        if climate is None or climate.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        if entity_id := room.get(c.CONF_DEMAND):
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                return None
            if (number := _number(state.state)) is not None:
                return max(number, 0.0)
            return 100.0 if state.state in ("on", "heat", "heating", "open") else 0.0
        if (position := _number(climate.attributes.get("position"))) is not None:
            return max(position, 0.0)
        action = climate.attributes.get("hvac_action")
        if action is None:
            return None
        return 100.0 if action == "heating" else 0.0

    def _readings(
        self, room: dict[str, Any]
    ) -> tuple[float | None, str, float | None, float | None, float | None]:
        climate = self.hass.states.get(room[c.CONF_CLIMATE])
        attrs = climate.attributes if climate else {}
        usable = climate is not None and climate.state not in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
        )
        valve_temp = _number(attrs.get("current_temperature")) if usable else None
        target = _number(attrs.get("temperature")) if usable else None
        if usable and climate.state == "off":
            target = None
        if entity_id := room.get(c.CONF_TEMP):
            # A configured sensor is never silently replaced by the valve.
            state = self.hass.states.get(entity_id)
            temp = _number(state.state) if state else None
            source = "sonda"
        else:
            temp, source = valve_temp, "válvula"
        return temp, source, target, self._demand(room), valve_temp

    def room(self, sid: str) -> RoomValues:
        room = self.rooms[sid]
        state = self.state[sid]
        temp, source, target, demand, valve_temp = self._readings(room)
        flow, ret = self.value(c.CONF_FLOW), self.value(c.CONF_RETURN)
        hot = calc.circulating(flow, temp, self.is_on(c.CONF_BURNER_DHW))
        minutes = (
            0.0
            if state.open_since is None
            else (dt_util.utcnow().timestamp() - state.open_since) / 60
        )
        loop = max(
            (int(r.get(c.CONF_ORDER) or 0) for r in self.rooms.values()), default=0
        )
        offset = None
        if source == "sonda" and temp is not None and valve_temp is not None:
            offset = round(valve_temp - temp, 1)
        return RoomValues(
            temp=temp,
            source=source,
            target=target,
            demand=demand,
            valve_temp=valve_temp,
            offset=offset,
            valve=calc.valve_state(temp, target, demand, hot, minutes, state.rate),
            watts=calc.radiator_watts(
                float(room.get(c.CONF_ELEMENTS) or 0),
                float(self.cfg.get(c.CONF_W_ELEMENT) or c.DEFAULT_W_ELEMENT),
                int(room.get(c.CONF_ORDER) or 0),
                loop,
                flow,
                ret,
                temp,
                demand,
                hot,
            ),
            advice=calc.room_advice(state, temp, target, demand, valve_temp),
        )

    # --- condensing --------------------------------------------------------------
    @property
    def heating_now(self) -> bool:
        if self.cfg.get(c.CONF_BURNER_HEATING):
            heating = self.is_on(c.CONF_BURNER_HEATING)
        else:
            flow = self.value(c.CONF_FLOW)
            heating = flow is not None and flow >= 30
        return heating and not self.is_on(c.CONF_BURNER_DHW)

    @property
    def condensing_now(self) -> str | None:
        if not self.heating_now:
            return "off"
        ret = self.value(c.CONF_RETURN)
        return None if ret is None else calc.condensing_level(ret)

    @property
    def efficiency_now(self) -> float | None:
        ret = self.value(c.CONF_RETURN)
        return calc.efficiency(ret) if self.heating_now and ret is not None else None

    @property
    def recent_returns(self) -> list[float]:
        """Return temperatures with the burner heating in the last 24 hours."""
        limit = dt_util.utcnow().timestamp() - 86400
        return [v for ts, v in self.returns if ts >= limit]

    @property
    def return_average(self) -> float | None:
        values = self.recent_returns
        return round(sum(values) / len(values), 1) if values else None

    def _flow_orders(self) -> tuple[float | None, float | None]:
        """(flow asked by the controller, flow the boiler applies), from the bus."""
        for name in ("SetMode", "FlowTempDesired"):
            heard = self.comms._heard(name)
            if heard is not None and heard > FLOW_ORDER_MAX_AGE:
                return None, None  # the bus is silent: nothing to compare

        def first(name: str, field: str | None = None) -> float | None:
            values = self.sniffer._last.get(name) or {}
            raw = values.get(field) if field else next(iter(values.values()), None)
            try:
                return float(raw) if raw is not None else None
            except ValueError:
                return None

        return first("SetMode", "flowtempdesired"), first("FlowTempDesired")

    def _boiler_limit(self, value: float) -> None:
        """The boiler showed its real flow limit: keep the note in step."""
        if abs(value - self.flow_set) >= 0.5:
            self.flow_set = value
            self.async_schedule_save()
        self.async_notify()

    @property
    def efficiency_average(self) -> float | None:
        values = [calc.efficiency(v) for v in self.recent_returns]
        return round(sum(values) / len(values), 1) if values else None

    def _bucket(self) -> dict[str, float]:
        """Today's totals for the flow temperature noted now."""
        key = f"{dt_util.now().date().isoformat()}|{round(self.flow_set)}"
        return self.trials.setdefault(key, {})

    @property
    def change_date(self) -> date | None:
        return dt_util.parse_date(self.cfg.get(c.CONF_CHANGE_DATE) or "")

    @property
    def recommendation(self) -> tuple[str, str]:
        changed = self.change_date
        days = None if changed is None else (dt_util.now().date() - changed).days
        return calc.recommendation(
            {r[c.CONF_NAME]: self.state[sid] for sid, r in self.rooms.items()},
            self.flow_set,
            days,
            self.return_average,
            self.value(c.CONF_STARTS),
        )

    # --- periodic work ---------------------------------------------------------
    @callback
    def async_track_demand(self) -> None:
        now = dt_util.utcnow().timestamp()
        for sid, room in self.rooms.items():
            demand = self._demand(room)
            if demand is None or demand <= 0:
                self.state[sid].open_since = None
            elif self.state[sid].open_since is None:
                self.state[sid].open_since = now

    @callback
    def async_sample(self) -> None:
        now = dt_util.utcnow().timestamp()
        outdoor = self.value(c.CONF_OUTDOOR)
        for sid, room in self.rooms.items():
            temp, _, target, demand, _ = self._readings(room)
            state = self.state[sid]
            if calc.sample_room(state, now, temp, target, demand, outdoor) and demand:
                bucket = self._bucket()
                bucket["asked"] = bucket.get("asked", 0) + 1
                bucket["unmet"] = bucket.get("unmet", 0) + state.history[-1]

    @callback
    def _changed(self, event: Any) -> None:
        self.async_track_demand()
        self.async_notify()
        if event.data.get("entity_id") in (
            self.cfg.get(c.CONF_FLOW_REQUESTED),
            self.cfg.get(c.CONF_FLOW_APPLIED),
        ):
            self.entry.async_create_task(
                self.hass, self.comms.async_check(), "smart_condens_comms"
            )
        if event.data.get("entity_id") == self.cfg.get(c.CONF_BRIDGE):
            new = event.data.get("new_state")
            self.sniffer.bridge_changed(None if new is None else new.state)
            self.entry.async_create_task(
                self.hass, self.bridge.async_check(), "smart_condens_bridge"
            )
            self.entry.async_create_task(
                self.hass, self.safestop.async_check(), "smart_condens_safestop"
            )

    @callback
    def _hourly(self, _now: datetime) -> None:
        self.async_sample()
        self._publish_condensing()
        self.async_notify()
        self.async_schedule_save()

    @callback
    def _five_minutes(self, _now: datetime) -> None:
        ret = self.value(c.CONF_RETURN)
        now = dt_util.utcnow().timestamp()
        self.returns = [r for r in self.returns if r[0] >= now - 86400]
        first = dt_util.now().date() - timedelta(days=calc.TRIAL_DAYS)
        self.trials = {k: v for k, v in self.trials.items() if k >= first.isoformat()}
        if self.heating_now and ret is not None:
            self.returns.append([now, ret])
            calc.add_heating(
                self._bucket(),
                ret,
                self.value(c.CONF_FLOW),
                self.value(c.CONF_OUTDOOR),
            )
        self.curve.add_sample(
            now,
            self.value(c.CONF_OUTDOOR)
            if curve_sensor_fresh(self._reported(c.CONF_OUTDOOR), now)
            else None,
        )
        self.async_notify()
        self.async_schedule_save()
        self.entry.async_create_task(
            self.hass, self.offsets.async_step(), "smart_condens_offsets"
        )
        self.entry.async_create_task(
            self.hass, self.curve.async_step(), "smart_condens_curve"
        )
        self.entry.async_create_task(
            self.hass, self.counters.async_maybe_run(), "smart_condens_counters"
        )
        self.entry.async_create_task(
            self.hass, self.bridge.async_check(), "smart_condens_bridge"
        )
        self.entry.async_create_task(
            self.hass, self.comms.async_check(), "smart_condens_comms"
        )
        self.entry.async_create_task(
            self.hass, self.safestop.async_check(), "smart_condens_safestop"
        )

    async def async_send(self, text: str) -> None:
        """Also send a warning to the notify service the user chose, if any."""
        service = (self.cfg.get(c.CONF_NOTIFY) or "").strip()
        domain, _, name = service.partition(".")
        if domain != "notify" or not name:
            return
        try:
            await self.hass.services.async_call(
                "notify",
                name,
                {"title": "Smart Condens", "message": text},
                blocking=True,
            )
        except Exception:  # noqa: BLE001 - a broken notifier must not stop the rest
            _LOGGER.warning("No se pudo enviar el aviso por %s", service)

    async def _prices_changed(self, _event: Any) -> None:
        await self.async_update_gas()

    async def _daily(self, _now: datetime) -> None:
        await self.async_update_gas()

    async def async_recalculate(self) -> None:
        self.async_track_demand()
        self.async_sample()
        self._publish_condensing()
        await self.async_update_gas()

    # --- gas -------------------------------------------------------------------
    @property
    def gas_tur(self) -> dict[str, str]:
        return gastur.entities(self.hass, self.cfg.get(c.CONF_GAS))

    @property
    def use_gas_tur(self) -> bool:
        """Chosen in the options (default) and Gas TUR gives a price sensor."""
        chosen = bool(self.cfg.get(c.CONF_GAS_TUR, True))
        return chosen and gastur.PRICE in self.gas_tur

    @property
    def gas_unit(self) -> str:
        """ "m³" for a volume meter, otherwise the meter is taken as energy."""
        entity_id = self.cfg.get(c.CONF_GAS)
        if not entity_id:
            return "kWh"
        state = self.hass.states.get(entity_id)
        unit = state.attributes.get("unit_of_measurement") if state else None
        if unit is None and (entry := er.async_get(self.hass).async_get(entity_id)):
            unit = entry.unit_of_measurement
        return "m³" if unit == "m³" else "kWh"

    def gas_prices(self) -> tuple[calc.Tariff, str, float | None]:
        """Tariff, where it comes from and the kWh per m³ if Gas TUR tells it."""
        entity_id = self.gas_tur.get(gastur.PRICE)
        state = self.hass.states.get(entity_id) if entity_id else None
        attributes = state.attributes if state else {}
        factor = gastur.factor(attributes)
        if self.use_gas_tur:
            # Never silently replaced by the manual price.
            tariff = gastur.tariff(attributes)
            source = "gas_tur" if tariff.periods else "gas_tur_sin_datos"
            return tariff, source, factor
        tariff = calc.Tariff.flat(float(self.cfg.get(c.CONF_PRICE) or 0))
        return tariff, "manual" if tariff.periods else "sin_precio", factor

    async def _statistics(
        self, start: date, end: date, ids: set[str]
    ) -> dict[str, list[dict[str, Any]]]:
        return await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            dt_util.as_utc(dt_util.start_of_local_day(start)),
            dt_util.as_utc(dt_util.start_of_local_day(end)),
            ids,
            "day",
            {"energy": "kWh", "temperature": "°C", "volume": "m³"},
            {"change", "mean"},
        )

    async def async_update_gas(self) -> None:
        gas_id = self.cfg.get(c.CONF_GAS)
        outdoor_id = self.cfg.get(c.CONF_OUTDOOR)
        changed = self.change_date
        if not gas_id or not outdoor_id or changed is None:
            self.gas = {}
            self.async_notify()
            return
        today = dt_util.now().date()
        tariff, source, factor = self.gas_prices()
        kwh = 1.0
        if self.gas_unit == "m³":
            if factor is None:
                self.gas = {"price_source": source, "problem": "factor", "rows": []}
                self.async_notify()
                return
            kwh = factor
        summer_start, summer_end = calc.previous_summer(today)
        try:
            stats = await self._statistics(
                changed - timedelta(days=21),
                max(today, changed - timedelta(days=20)),
                {gas_id, outdoor_id},
            )
            summer = await self._statistics(summer_start, summer_end, {gas_id})
        except Exception:
            _LOGGER.exception("No se han podido leer las estadísticas de gas")
            return

        def by_day(rows: list[dict[str, Any]], key: str) -> dict[date, float]:
            return {
                dt_util.as_local(dt_util.utc_from_timestamp(row["start"])).date(): row[
                    key
                ]
                for row in rows
                if row.get(key) is not None
            }

        def energy(rows: list[dict[str, Any]]) -> dict[date, float]:
            return {day: v * kwh for day, v in by_day(rows, "change").items()}

        gas = energy(stats.get(gas_id, []))
        outdoor = by_day(stats.get(outdoor_id, []), "mean")
        dhw, dhw_ok = calc.dhw_baseline(
            list(energy(summer.get(gas_id, [])).values()),
            float(self.cfg.get(c.CONF_DHW_BASE) or 0),
        )
        summary = calc.gas_summary(
            [(day, gas[day], outdoor[day]) for day in gas if day in outdoor],
            changed,
            float(self.cfg.get(c.CONF_GD_BASE) or c.DEFAULT_GD_BASE),
            dhw,
            tariff,
            today,
        )
        summary["dhw"] = round(dhw, 1)
        summary["dhw_ok"] = dhw_ok
        summary["price_source"] = source
        if prices := tariff.on(today):
            summary["price_kwh"], summary["fixed_day"] = prices
        if kwh != 1.0:
            summary["kwh_per_m3"] = kwh
        self.gas = summary
        self._publish_series(summary["rows"])
        self.async_notify()

    def _publish_series(self, rows: list[dict[str, Any]]) -> None:
        """Daily series as external statistics, so native graphs can draw them."""
        for series, (name, unit) in EXTERNAL_SERIES.items():
            total = 0.0
            points: list[StatisticData] = []
            for row in rows:
                if series != "heat" and row["cost"] is None:
                    continue
                value = row[series] or 0.0
                total += value
                points.append(
                    StatisticData(
                        start=dt_util.as_utc(dt_util.start_of_local_day(row["date"])),
                        state=round(value, 3),
                        sum=round(total, 3),
                    )
                )
            if not points:
                continue
            async_add_external_statistics(
                self.hass,
                StatisticMetaData(
                    mean_type=StatisticMeanType.NONE,
                    has_sum=True,
                    name=name,
                    source=c.DOMAIN,
                    statistic_id=statistic_id(self.entry, series),
                    unit_class="energy" if unit == "kWh" else None,
                    unit_of_measurement=unit,
                ),
                points,
            )

    def _publish_condensing(self) -> None:
        """Daily efficiency and condensing share, also as external statistics."""
        days = calc.daily_condensing(self.trials)
        if not days:
            return
        for index, (series, name) in enumerate(CONDENSING_SERIES.items()):
            async_add_external_statistics(
                self.hass,
                StatisticMetaData(
                    mean_type=StatisticMeanType.ARITHMETIC,
                    has_sum=False,
                    name=name,
                    source=c.DOMAIN,
                    statistic_id=statistic_id(self.entry, series),
                    unit_class=None,
                    unit_of_measurement="%",
                ),
                [
                    StatisticData(
                        start=dt_util.as_utc(dt_util.start_of_local_day(day)),
                        mean=values[index],
                    )
                    for day, values in days.items()
                ],
            )
