"""The coordinator: gathers prices, runs the planner and drives the charger."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .charger import ChargerController
from .const import (
    CAR_PREFIXES,
    CONF_BATTERY_KWH,
    CONF_BLOCK_TOLERANCE,
    CONF_CAR_AWAKE_ENTITY,
    CONF_CAR_BATTERY_KWH,
    CONF_CAR_DURATION_ENTITY,
    CONF_CAR_IDENTITY_ENTITY,
    CONF_CAR_LIMIT_ENTITY,
    CONF_CAR_LOCATION_ENTITY,
    CONF_CAR_MARGIN,
    CONF_CAR_NAME,
    CONF_CAR_PLUG_ENTITY,
    CONF_CAR_POWER_KW,
    CONF_CAR_REFRESH_BUTTON,
    CONF_CAR_SOC_ENTITY,
    CONF_CAR_UPDATED_ENTITY,
    CONF_CHARGER_KW,
    CONF_CHARGER_POWER_ENTITY,
    CONF_DISCONNECTED_STATES,
    CONF_EFFICIENCY,
    CONF_FINISHED_STATES,
    CONF_FORECAST_ENTITIES,
    CONF_FORECAST_MARGIN,
    CONF_GARO_CHARGE_LIMIT,
    CONF_GARO_SCHEDULE_ENTITY,
    CONF_GUEST_ENTITY,
    CONF_HYSTERESIS,
    CONF_MAX_WAIT_HOURS,
    CONF_NORDPOOL_AREA,
    CONF_PRICE_ENTITIES,
    CONF_REFERENCE_DAYS,
    CONF_REFERENCE_ENTITY,
    CONF_SOC_ENTITY,
    CONF_STATUS_ENTITY,
    CONF_WAKE_MINUTES,
    DEADLINE_LIMITS,
    DEFAULT_BLOCK_TOLERANCE,
    DEFAULT_CAR_MARGIN,
    DEFAULT_DISCONNECTED_STATES,
    DEFAULT_EFFICIENCY,
    DEFAULT_FINISHED_STATES,
    DEFAULT_FORECAST_MARGIN,
    DEFAULT_GARO_CHARGE_LIMIT,
    DEFAULT_HYSTERESIS,
    DEFAULT_MAX_WAIT_HOURS,
    DEFAULT_REFERENCE_DAYS,
    DEFAULT_SETTINGS,
    DEFAULT_WAKE_MINUTES,
    DOMAIN,
    MODE_FORCE,
    MODE_PAUSED,
    SET_CHARGER_CONTROL,
    SET_DEADLINE,
    SET_DEADLINE_ENABLED,
    SET_DEADLINE_MODE,
    SET_DURATION_HOURS,
    SET_DURATION_SOURCE,
    SET_GARO_SYNC,
    SET_MAX_PRICE,
    SET_MODE,
    SET_RELATIVE_LIMIT,
    SET_TARGET_SOC,
    SET_USE_FORECAST,
    SET_WINDOW_END,
    SET_WINDOW_START,
    SOURCE_CAR,
    STORAGE_VERSION,
    car_key,
)
from .garo_schedule import GaroScheduleSync
from .planner import (
    CarCandidate,
    CarPlug,
    ChargeRound,
    Plan,
    PlanInput,
    PriceSlot,
    Reason,
    car_hours_with_margin,
    car_plug_state,
    keep_session_car,
    make_plan,
    merge_ranges,
    needed_duration_from_soc,
    pick_car,
    pick_sync_car,
    remaining_from_car,
    report_time,
    soc_duration,
)
from .prices import average, merge_slots, parse_list, slots_from_attributes

_LOGGER = logging.getLogger(__name__)

DATETIME_SETTINGS = (SET_DEADLINE, SET_WINDOW_START, SET_WINDOW_END)
NORDPOOL_REFRESH = timedelta(minutes=30)
GARO_SYNC_INTERVAL = timedelta(minutes=5)
MIN_SESSION_FOR_LAST_CHARGE = timedelta(minutes=14)
# Wait a little after a plug-in (or after the wake-up charge) before asking the
# car for fresh data, so the car has noticed the cable and reported to its cloud.
CAR_REFRESH_DELAY = timedelta(seconds=90)
CAR_REFRESH_AFTER_WAKE = timedelta(seconds=60)
# A charger power above this counts as a car drawing its usual power.
MIN_SIGNATURE_KW = 1.0
POWER_UNITS = {"W": 0.001, "kW": 1.0, "MW": 1000.0}
DURATION_UNITS = {"s": 1 / 60, "min": 1.0, "h": 60.0, "d": 1440.0}

type SimpleChargeConfigEntry = ConfigEntry[SimpleChargeCoordinator]


def _state_set(text: Any) -> frozenset[str]:
    """'NOT_CONNECTED, off' -> {'not_connected', 'off'}."""
    return frozenset(part.strip().lower() for part in str(text or "").split(",") if part.strip())


class SimpleChargeCoordinator(DataUpdateCoordinator[Plan]):
    """Recalculates the plan every minute and whenever an input changes."""

    config_entry: SimpleChargeConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SimpleChargeConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=1),
            always_update=True,
        )
        self.options: dict[str, Any] = {**entry.data, **entry.options}
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.settings: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.daily_averages: dict[str, float] = {}
        self.last_charge_end: datetime | None = None
        self._session_start: datetime | None = None
        self._last_charge_now: bool | None = None
        self._last_wanted: bool | None = None
        self._unsubs: list[Any] = []
        self._nordpool_cache: dict[date, list[PriceSlot]] = {}
        self._nordpool_fetched: dict[date, datetime] = {}
        self._garo_last_ranges: list[tuple[datetime, datetime]] | None = None
        self._garo_next_sync: datetime | None = None

        self.prices: list[PriceSlot] = []
        self.forecast: list[PriceSlot] = []
        self.reference_price: float | None = None
        self.duration: timedelta = timedelta()
        # Charging time still needed in this round (``duration`` minus what was
        # already charged). Equal to ``duration`` when it comes from the battery level.
        self.remaining: timedelta = timedelta()
        self.duration_from_soc = False
        # The car's own charging time (with margin), and whether it is used now.
        self.car_needed: timedelta | None = None
        self.car_plug: CarPlug | None = None
        self.duration_from_car = False
        self._active_prefix: str = CAR_PREFIXES[0]
        # Which configured car is in the charger (its name), and why we think so.
        self.active_car: str | None = None
        self.car_reason: str | None = None
        # The car picked during this plug-in, and why (kept against weaker evidence).
        self._session_pick: tuple[str, str] | None = None
        self._session_plugged_at: datetime | None = None
        self.cars: list[dict[str, Any]] = []
        # The power the charger measured since the last plug-in, a hint of which car it is.
        self.plug_power_kw: float | None = None
        self._car_readings: dict[str, tuple[Any, ...]] = {}
        self._awake_seen: dict[str, datetime] = {}  # when each car was last seen awake (online)
        self._charged_at_readings: dict[str, timedelta] = {}
        self.plugged_at: datetime | None = None
        # A short charge right after a plug-in, so the car wakes up, reports to its
        # cloud and works out its charging time. Never booked into the round.
        self.wake_until: datetime | None = None
        self._last_was_wake = False
        self.round = ChargeRound()
        # Is a car plugged in? None = no status entity, or it has no usable state.
        self.connected: bool | None = None
        self._disconnected_states = _state_set(self.options.get(CONF_DISCONNECTED_STATES, DEFAULT_DISCONNECTED_STATES))
        self._finished_states = _state_set(self.options.get(CONF_FINISHED_STATES, DEFAULT_FINISHED_STATES))
        self.soc: float | None = None
        self.unit: str | None = None

        self.charger = ChargerController(hass, self.options, self._charger_changed)
        garo_entity = self.options.get(CONF_GARO_SCHEDULE_ENTITY)
        self.garo: GaroScheduleSync | None = (
            GaroScheduleSync(
                hass,
                garo_entity,
                int(self.options.get(CONF_GARO_CHARGE_LIMIT, DEFAULT_GARO_CHARGE_LIMIT)),
            )
            if garo_entity
            else None
        )

    # -- lifecycle -----------------------------------------------------------

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        for key, value in stored.get("settings", {}).items():
            if key in self.settings:
                if key in DATETIME_SETTINGS and value:
                    value = dt_util.parse_datetime(value)
                self.settings[key] = value
        self.daily_averages = dict(stored.get("daily_averages", {}))
        self.unit = stored.get("unit")
        if stored.get("last_charge_end"):
            self.last_charge_end = dt_util.parse_datetime(stored["last_charge_end"])
        saved_round = stored.get("round") or {}
        self.round.charged = timedelta(seconds=float(saved_round.get("charged_s") or 0))
        for key in ("last_tick", "last_charging"):
            if saved_round.get(key):
                setattr(self.round, key, dt_util.parse_datetime(saved_round[key]))
        self.round.connected = saved_round.get("connected")
        self.round.finished = bool(saved_round.get("finished"))
        car = stored.get("car") or {}
        if car.get("plugged_at"):
            self.plugged_at = dt_util.parse_datetime(car["plugged_at"])
        if car.get("plug_power_kw") is not None:
            self.plug_power_kw = float(car["plug_power_kw"])
        readings = car.get("readings") or {}
        if not readings and car.get("reading") is not None:
            # Stored by 2.7 and older, with one car.
            readings = {"car_": {"reading": car["reading"], "charged_at_reading_s": car.get("charged_at_reading_s")}}
        for prefix, saved in readings.items():
            if saved.get("reading") is not None:
                self._car_readings[prefix] = tuple(saved["reading"])
            self._charged_at_readings[prefix] = timedelta(seconds=float(saved.get("charged_at_reading_s") or 0))

    @callback
    def _data_to_store(self) -> dict[str, Any]:
        settings = {key: (value.isoformat() if isinstance(value, datetime) else value) for key, value in self.settings.items()}
        return {
            "settings": settings,
            "daily_averages": self.daily_averages,
            "unit": self.unit,
            "last_charge_end": self.last_charge_end.isoformat() if self.last_charge_end else None,
            "round": {
                "charged_s": round(self.round.charged.total_seconds(), 1),
                "last_tick": self.round.last_tick.isoformat() if self.round.last_tick else None,
                "last_charging": self.round.last_charging.isoformat() if self.round.last_charging else None,
                "connected": self.round.connected,
                "finished": self.round.finished,
            },
            "car": {
                "plugged_at": self.plugged_at.isoformat() if self.plugged_at else None,
                "plug_power_kw": self.plug_power_kw,
                "readings": {
                    prefix: {
                        "reading": list(reading),
                        "charged_at_reading_s": round(self._charged_at_readings.get(prefix, timedelta()).total_seconds(), 1),
                    }
                    for prefix, reading in self._car_readings.items()
                },
            },
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._data_to_store, 5)

    @callback
    def async_start(self) -> None:
        watched = [
            *self.options.get(CONF_PRICE_ENTITIES, []),
            *self.options.get(CONF_FORECAST_ENTITIES, []),
        ]
        for key in (CONF_REFERENCE_ENTITY, CONF_SOC_ENTITY, CONF_STATUS_ENTITY, CONF_CAR_IDENTITY_ENTITY, CONF_GUEST_ENTITY):
            if self.options.get(key):
                watched.append(self.options[key])
        for prefix in self._car_prefixes():
            for key in (
                CONF_CAR_DURATION_ENTITY,
                CONF_CAR_SOC_ENTITY,
                CONF_CAR_LIMIT_ENTITY,
                CONF_CAR_LOCATION_ENTITY,
                CONF_CAR_PLUG_ENTITY,
                CONF_CAR_AWAKE_ENTITY,
            ):
                if self._car_opt(prefix, key):
                    watched.append(self._car_opt(prefix, key))
        if watched:
            self._unsubs.append(async_track_state_change_event(self.hass, watched, self._on_input_change))
        # Recalculate right at every quarter so slot changes are on time.
        self._unsubs.append(async_track_time_change(self.hass, self._on_quarter, minute=[0, 15, 30, 45], second=1))
        self.charger.async_start()

    async def async_shutdown(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self.charger.async_stop()
        await self._store.async_save(self._data_to_store())
        await super().async_shutdown()

    @callback
    def _on_input_change(self, event: Event[EventStateChangedData]) -> None:
        self.hass.async_create_task(self.async_refresh())

    @callback
    def _on_quarter(self, now: datetime) -> None:
        self.hass.async_create_task(self.async_refresh())

    @callback
    def _charger_changed(self) -> None:
        self.async_update_listeners()

    # -- settings used by the entities --------------------------------------

    async def async_set_setting(self, key: str, value: Any) -> None:
        self.settings[key] = value
        self._save()
        if key == SET_GARO_SYNC and not value and self.garo is not None:
            # Sync switched off: leave an empty box schedule behind.
            await self.garo.async_sync([])
            self._garo_last_ranges = None
        await self.async_refresh()

    async def async_sync_duration_from_car(self) -> bool:
        """Copy the car's charging time (with margin) into the fixed charging time.

        The car in the charger; without one, the only car at home with a time.
        Never another car's time when the car in the charger has none yet.
        """
        prefixes = self._car_prefixes()
        durations = {p: self._car_duration(p) for p in prefixes}
        name = pick_sync_car(
            self.active_car,
            [(self._car_name(p), self._car_home(p), durations[p] is not None) for p in prefixes],
        )
        prefix = next((p for p in prefixes if self._car_name(p) == name), None)
        car_needed = durations.get(prefix) if prefix else None
        if car_needed is None:
            return False
        margin = float(self._car_opt(prefix, CONF_CAR_MARGIN) or DEFAULT_CAR_MARGIN)
        await self.async_set_setting(SET_DURATION_HOURS, car_hours_with_margin(car_needed, margin))
        return True

    async def async_force_window(self, start: datetime, end: datetime) -> None:
        self.settings[SET_WINDOW_START] = start
        self.settings[SET_WINDOW_END] = end
        self._save()
        await self.async_refresh()

    # -- inputs --------------------------------------------------------------

    def _state_float(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            return float(state.state)
        except (TypeError, ValueError):
            return None

    async def _nordpool_slots(self, entity_id: str) -> list[PriceSlot]:
        """Prices from the official Nord Pool integration (it has no attributes)."""
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or entry.platform != "nordpool" or not entry.config_entry_id:
            return []
        now = dt_util.now()
        result: list[PriceSlot] = []
        for day in (now.date(), now.date() + timedelta(days=1)):
            fetched = self._nordpool_fetched.get(day)
            cached = self._nordpool_cache.get(day)
            if fetched and now - fetched < NORDPOOL_REFRESH and cached is not None:
                result.extend(cached)
                continue
            slots: list[PriceSlot] = []
            try:
                response = await self.hass.services.async_call(
                    "nordpool",
                    "get_prices_for_date",
                    {"config_entry": entry.config_entry_id, "date": day.isoformat()},
                    blocking=True,
                    return_response=True,
                )
            except Exception as err:  # noqa: BLE001 - tomorrow is missing before ~13:00
                _LOGGER.debug("Nord Pool prices for %s not available: %s", day, err)
                response = None
            if isinstance(response, dict) and response:
                area = self.options.get(CONF_NORDPOOL_AREA) or next(iter(response))
                # The service returns currency/MWh; show currency/kWh.
                slots = parse_list(response.get(area), scale=0.001)
            self._nordpool_cache[day] = slots
            self._nordpool_fetched[day] = now
            result.extend(slots)
        for old in [d for d in self._nordpool_cache if d < now.date()]:
            self._nordpool_cache.pop(old, None)
            self._nordpool_fetched.pop(old, None)
        return result

    async def _collect_prices(self) -> None:
        tz = dt_util.get_default_time_zone()
        groups: list[list[PriceSlot]] = []
        unit: str | None = None
        for entity_id in self.options.get(CONF_PRICE_ENTITIES, []):
            state = self.hass.states.get(entity_id)
            slots: list[PriceSlot] = []
            if state is not None:
                slots = slots_from_attributes(state.attributes, tz)
                if unit is None:
                    unit = state.attributes.get("unit_of_measurement")
            if not slots:
                slots = await self._nordpool_slots(entity_id)
                if slots and unit is None and state is not None:
                    unit = state.attributes.get("unit_of_measurement")
            groups.append(slots)
        if unit and unit != self.unit:
            # Kept while the price sensor is unavailable (at start-up): a unit that comes and goes stops the statistics.
            self.unit = unit
            self._save()
        self.prices = merge_slots(*groups)

        forecast_groups = []
        for entity_id in self.options.get(CONF_FORECAST_ENTITIES, []):
            state = self.hass.states.get(entity_id)
            if state is not None:
                forecast_groups.append(slots_from_attributes(state.attributes, tz))
        self.forecast = merge_slots(*forecast_groups)

    def _update_reference(self, now: datetime) -> None:
        entity_value = self._state_float(self.options.get(CONF_REFERENCE_ENTITY))
        # Keep our own rolling daily averages; used when no reference entity is set.
        by_day: dict[str, list[PriceSlot]] = {}
        for slot in self.prices:
            by_day.setdefault(dt_util.as_local(slot.start).date().isoformat(), []).append(slot)
        changed = False
        for day, slots in by_day.items():
            if len(slots) >= 20:  # a (nearly) complete day
                value = average(slots)
                if value is not None and self.daily_averages.get(day) != round(value, 4):
                    self.daily_averages[day] = round(value, 4)
                    changed = True
        days = int(self.options.get(CONF_REFERENCE_DAYS, DEFAULT_REFERENCE_DAYS))
        keep = sorted(self.daily_averages)[-max(days, 1) * 2 :]
        if len(keep) != len(self.daily_averages):
            self.daily_averages = {k: self.daily_averages[k] for k in keep}
            changed = True
        if changed:
            self._save()

        if entity_value is not None:
            self.reference_price = entity_value
            return
        today = now.date().isoformat()
        recent = [v for k, v in sorted(self.daily_averages.items()) if k <= today][-days:]
        self.reference_price = sum(recent) / len(recent) if recent else average(self.prices)

    def _car_opt(self, prefix: str, key: str) -> Any:
        return self.options.get(car_key(prefix, key))

    def _car_prefixes(self) -> list[str]:
        """The cars that are set up: with a charging time sensor, or a battery level and pack size."""
        return [
            prefix
            for prefix in CAR_PREFIXES
            if self._car_opt(prefix, CONF_CAR_DURATION_ENTITY)
            or (self._car_opt(prefix, CONF_CAR_SOC_ENTITY) and self._car_opt(prefix, CONF_CAR_BATTERY_KWH))
        ]

    def _car_name(self, prefix: str) -> str:
        name = self._car_opt(prefix, CONF_CAR_NAME)
        return str(name) if name else ("Car 1" if prefix == CAR_PREFIXES[0] else "Car 2")

    def _car_power(self, prefix: str) -> float | None:
        value = self._car_opt(prefix, CONF_CAR_POWER_KW)
        return float(value) if value else None

    def _car_duration(self, prefix: str) -> timedelta | None:
        """The car's time to its charge limit, without margin.

        Its own estimate when it has one, else from battery level, limit, pack size and power.
        """
        entity_id = self._car_opt(prefix, CONF_CAR_DURATION_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is not None:
            try:
                value = float(state.state)
            except (TypeError, ValueError):
                parsed = dt_util.parse_duration(str(state.state))
                if parsed is not None and parsed >= timedelta():
                    return parsed
            else:
                unit = state.attributes.get("unit_of_measurement") or "min"
                if value >= 0 and unit in DURATION_UNITS:
                    return timedelta(minutes=value * DURATION_UNITS[unit])
        soc = self._state_float(self._car_opt(prefix, CONF_CAR_SOC_ENTITY))
        battery = float(self._car_opt(prefix, CONF_CAR_BATTERY_KWH) or 0)
        power = self._car_power(prefix)
        if soc is None or battery <= 0 or not power:
            return None
        limit = self._state_float(self._car_opt(prefix, CONF_CAR_LIMIT_ENTITY))
        return soc_duration(soc, limit if limit is not None else 100.0, battery, power)

    def _car_home(self, prefix: str) -> bool | None:
        entity_id = self._car_opt(prefix, CONF_CAR_LOCATION_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        return state.state in ("home", "on")

    def _car_plug_on(self, prefix: str) -> bool | None:
        entity_id = self._car_opt(prefix, CONF_CAR_PLUG_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state not in ("on", "off"):
            return None
        return state.state == "on"

    def _car_updated(self, prefix: str) -> datetime | None:
        """When the car last really reported.

        Without a timestamp sensor: when its plug sensor last changed (a cached
        report does not change it, so a stale "off" never looks newer than a plug-in).
        """
        entity_id = self._car_opt(prefix, CONF_CAR_UPDATED_ENTITY)
        if entity_id:
            state = self.hass.states.get(entity_id)
            return dt_util.parse_datetime(state.state) if state is not None else None
        plug = self._car_opt(prefix, CONF_CAR_PLUG_ENTITY)
        state = self.hass.states.get(plug) if plug else None
        return report_time(state.last_changed if state is not None else None, self._awake_seen.get(prefix))

    def _note_awake(self, now: datetime) -> None:
        """Remember when each car was seen awake: its plug report is current then (2.8.3)."""
        for prefix in self._car_prefixes():
            entity_id = self._car_opt(prefix, CONF_CAR_AWAKE_ENTITY)
            state = self.hass.states.get(entity_id) if entity_id else None
            if state is not None and state.state == "on":
                self._awake_seen[prefix] = now

    def _charger_power_kw(self) -> float | None:
        entity_id = self.options.get(CONF_CHARGER_POWER_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            return None
        return value * POWER_UNITS.get(state.attributes.get("unit_of_measurement") or "W", 0.001)

    def _track_power(self) -> None:
        """Remember the power the car draws, a fingerprint of which car it is."""
        if not self.connected:
            return
        power = self._charger_power_kw()
        if power is not None and power >= MIN_SIGNATURE_KW and power != self.plug_power_kw:
            self.plug_power_kw = round(power, 2)
            self._save()

    def _track_plug_in(self, now: datetime) -> None:
        """Remember when a car was plugged in, and ask the car for fresh data then."""
        if not (self.connected and self.round.connected is False):
            return
        self.plugged_at = now
        self.plug_power_kw = None
        self._save()
        wake = timedelta(minutes=float(self.options.get(CONF_WAKE_MINUTES, DEFAULT_WAKE_MINUTES)))
        if wake > timedelta():
            self.wake_until = now + wake

            @callback
            def _wake_over(_now: datetime) -> None:
                self.hass.async_create_task(self.async_refresh())

            self._unsubs.append(async_call_later(self.hass, wake + timedelta(seconds=1), _wake_over))
        # Ask every car that is at home: any of them may be the one plugged in.
        buttons = [
            self._car_opt(prefix, CONF_CAR_REFRESH_BUTTON)
            for prefix in self._car_prefixes()
            if self._car_opt(prefix, CONF_CAR_REFRESH_BUTTON) and self._car_home(prefix) is not False
        ]
        if buttons:

            @callback
            def _refresh(_now: datetime) -> None:
                for button in buttons:
                    domain = button.split(".", 1)[0]
                    service = "turn_on" if domain == "script" else "press"
                    self.hass.async_create_task(
                        self.hass.services.async_call(domain, service, {"entity_id": button}, blocking=False)
                    )

            delay = wake + CAR_REFRESH_AFTER_WAKE if wake > timedelta() else CAR_REFRESH_DELAY
            self._unsubs.append(async_call_later(self.hass, delay, _refresh))

    def _update_car(self) -> None:
        """Use the charging time of the car that is in the charger."""
        self.car_needed = None
        self.car_plug = None
        self.duration_from_car = False
        self.active_car = None
        self.car_reason = None
        self.cars = []
        prefixes = self._car_prefixes()
        if not prefixes or self.duration_from_soc:
            return
        candidates: list[CarCandidate] = []
        needed: list[timedelta | None] = []
        for prefix in prefixes:
            raw = self._car_duration(prefix)
            margin = float(self._car_opt(prefix, CONF_CAR_MARGIN) or DEFAULT_CAR_MARGIN)
            needed.append(raw * (1 + margin / 100.0) if raw is not None else None)
            if self.connected is False:
                plug = CarPlug.NO
            else:
                plug = car_plug_state(
                    self._car_home(prefix), self._car_plug_on(prefix), self._car_updated(prefix), self.plugged_at
                )
            updated = self._car_updated(prefix)
            fresh = updated is not None and self.plugged_at is not None and updated > self.plugged_at
            candidates.append(CarCandidate(self._car_name(prefix), plug, self._car_power(prefix), fresh))
            self._track_reading(prefix, raw)
        identity_id = self.options.get(CONF_CAR_IDENTITY_ENTITY)
        identity = self.hass.states.get(identity_id) if identity_id else None
        if self.connected is False:
            index, self.car_reason = None, "none"
            self._session_pick = None
        else:
            guest_id = self.options.get(CONF_GUEST_ENTITY)
            guest = self.hass.states.get(guest_id) if guest_id else None
            index, self.car_reason = pick_car(
                candidates,
                self.plug_power_kw,
                identity.state if identity is not None else None,
                guest=guest is not None and guest.state == "on",
            )
            if self._session_plugged_at != self.plugged_at:
                self._session_plugged_at = self.plugged_at
                self._session_pick = None
            possible = {car.name for car in candidates if car.plug not in (CarPlug.NO, CarPlug.AWAY)}
            name, self.car_reason = keep_session_car(
                self._session_pick,
                (candidates[index].name if index is not None else None, self.car_reason),
                possible,
            )
            index = next((i for i, car in enumerate(candidates) if car.name == name), None) if name else None
            if index is not None:
                self._session_pick = (candidates[index].name, self.car_reason)
        self.cars = [
            {
                "name": car.name,
                "plugged_in": str(car.plug),
                "hours": round(n.total_seconds() / 3600, 3) if n is not None else None,
            }
            for car, n in zip(candidates, needed, strict=True)
        ]
        if index is None:
            # No car, or not sure which: the fixed time applies. With one car its view is still shown.
            if len(candidates) == 1:
                self.car_needed = needed[0]
                self.car_plug = candidates[0].plug
            return
        self.active_car = candidates[index].name
        self.car_needed = needed[index]
        self.car_plug = candidates[index].plug
        self._active_prefix = prefixes[index]
        self.duration_from_car = self.car_needed is not None and self.settings.get(SET_DURATION_SOURCE) == SOURCE_CAR

    def _track_reading(self, prefix: str, raw: timedelta | None) -> None:
        """A new reading from a car replaces what was booked before it."""
        if raw is None:
            return
        reading = (raw.total_seconds(), str(self._car_updated(prefix)))
        if reading != self._car_readings.get(prefix):
            self._car_readings[prefix] = reading
            self._charged_at_readings[prefix] = self.round.charged
            self._save()
        elif self.round.charged < self._charged_at_readings.get(prefix, timedelta()):
            # The round was reset (plug-in or long pause) after the reading.
            self._charged_at_readings[prefix] = timedelta()

    def _update_duration(self) -> None:
        manual = timedelta(hours=float(self.settings.get(SET_DURATION_HOURS) or 0))
        self.soc = self._state_float(self.options.get(CONF_SOC_ENTITY))
        battery = float(self.options.get(CONF_BATTERY_KWH) or 0)
        power = float(self.options.get(CONF_CHARGER_KW) or 0)
        self.duration_from_soc = self.soc is not None and battery > 0 and power > 0
        if self.duration_from_soc:
            self.duration = needed_duration_from_soc(
                self.soc,
                float(self.settings.get(SET_TARGET_SOC) or 0),
                battery,
                power,
                float(self.options.get(CONF_EFFICIENCY, DEFAULT_EFFICIENCY)) / 100.0,
            )
        else:
            self.duration = manual

    @property
    def round_started(self) -> bool:
        """Charging has been booked in the current round and some is still needed."""
        return self.round.charged > timedelta() and self.remaining > timedelta()

    def _charger_status(self) -> tuple[bool | None, bool]:
        """(car connected, car reports full) from the optional charger status entity."""
        entity_id = self.options.get(CONF_STATUS_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None, False
        value = state.state.strip().lower()
        return value not in self._disconnected_states, value in self._finished_states

    # -- the update ------------------------------------------------------------

    async def _async_update_data(self) -> Plan:
        now = dt_util.now()
        await self._collect_prices()
        self._update_reference(now)
        self._update_duration()
        # Book the charging since the last update before planning the rest. With a
        # battery level sensor the car's level already says what is left.
        # Without a car plugged in nothing is booked, and plugging in starts a new round.
        self.connected, finished = self._charger_status()
        self._track_plug_in(now)
        round_before = (self.round.charged, self.round.connected, self.round.finished)
        # The wake-up charge is not charging the round asked for.
        charged_for_round = bool(self._last_charge_now) and not self._last_was_wake
        self.round.advance(now, charged_for_round, self.connected, finished)
        self._track_power()
        self._note_awake(now)
        self._update_car()
        if self.duration_from_soc:
            self.remaining = self.duration
        elif self.duration_from_car and self.car_needed is not None:
            self.duration = self.car_needed
            self.remaining = (
                timedelta()
                if self.round.finished
                else remaining_from_car(
                    self.car_needed,
                    self.round.charged,
                    self._charged_at_readings.get(self._active_prefix, timedelta()),
                )
            )
        else:
            self.remaining = self.round.remaining(self.duration)
        if (self.round.charged, self.round.connected, self.round.finished) != round_before:
            self._save()

        settings = self.settings
        if settings.get(SET_DEADLINE_ENABLED):
            deadline = settings.get(SET_DEADLINE)
            if deadline is None or deadline <= now:
                # A passed deadline switches itself off, like a one-shot alarm.
                settings[SET_DEADLINE_ENABLED] = False
                self._save()
        deadline = settings.get(SET_DEADLINE) if settings.get(SET_DEADLINE_ENABLED) else None

        windows: list[tuple[datetime, datetime]] = []
        start, end = settings.get(SET_WINDOW_START), settings.get(SET_WINDOW_END)
        if start and end and end > start and end > now:
            windows.append((start, end))

        max_wait = float(self.options.get(CONF_MAX_WAIT_HOURS, DEFAULT_MAX_WAIT_HOURS))
        waited_too_long = self.last_charge_end is not None and now - self.last_charge_end > timedelta(hours=max_wait)

        max_price = float(settings.get(SET_MAX_PRICE) or 0)
        relative = float(settings.get(SET_RELATIVE_LIMIT) or 0)
        # The block tolerance is a share of the reference price, so it means the
        # same whatever unit the prices are in.
        typical_price = self.reference_price if self.reference_price is not None else average(self.prices)
        block_pct = float(self.options.get(CONF_BLOCK_TOLERANCE, DEFAULT_BLOCK_TOLERANCE))
        plan = make_plan(
            PlanInput(
                now=now,
                prices=self.prices,
                duration=self.remaining,
                forecast=self.forecast,
                max_price=max_price if max_price > 0 else None,
                relative_limit_pct=relative if relative > 0 else None,
                reference_price=self.reference_price,
                deadline=deadline,
                deadline_respects_limits=settings.get(SET_DEADLINE_MODE) == DEADLINE_LIMITS,
                force_windows=windows,
                currently_charging=bool(self._last_charge_now) and not self._last_was_wake,
                hysteresis_pct=float(self.options.get(CONF_HYSTERESIS, DEFAULT_HYSTERESIS)),
                forecast_margin_pct=float(self.options.get(CONF_FORECAST_MARGIN, DEFAULT_FORECAST_MARGIN)),
                use_forecast=bool(settings.get(SET_USE_FORECAST)) and not waited_too_long,
                round_started=self.round_started,
                block_tolerance=max(typical_price or 0.0, 0.0) * block_pct / 100.0,
            )
        )
        if self.connected is False and plan.reason is Reason.CHARGING:
            # A cheap slot, but no car to charge. The plan stays as it is.
            plan.charge_now = False
            plan.reason = Reason.NOT_CONNECTED

        mode = settings.get(SET_MODE)
        if mode == MODE_PAUSED:
            plan.charge_now = False
            plan.reason = Reason.PAUSED
        elif mode == MODE_FORCE:
            plan.charge_now = True
            plan.reason = Reason.FORCED

        if self.wake_until is not None and (now >= self.wake_until or self.connected is False):
            self.wake_until = None
        if self.wake_until is not None and mode != MODE_PAUSED and not plan.charge_now:
            plan.charge_now = True
            plan.reason = Reason.WAKE_UP
        self._last_was_wake = plan.reason is Reason.WAKE_UP

        self._track_sessions(plan.charge_now, now)
        await self._drive_charger(plan, mode)
        await self._drive_garo(plan, windows, mode, now)
        return plan

    def _track_sessions(self, charge_now: bool, now: datetime) -> None:
        if charge_now and not self._last_charge_now:
            self._session_start = now
        elif not charge_now and self._last_charge_now and self._session_start:
            if now - self._session_start >= MIN_SESSION_FOR_LAST_CHARGE:
                self.last_charge_end = now
                self._save()
            self._session_start = None
        self._last_charge_now = charge_now

    async def _drive_charger(self, plan: Plan, mode: str) -> None:
        controlling = bool(self.settings.get(SET_CHARGER_CONTROL)) and mode != MODE_PAUSED
        if not controlling:
            if self._last_wanted:
                # We started the charger; stop it once when handing over.
                await self.charger.async_set(False)
            self._last_wanted = None
            return
        if plan.charge_now != self._last_wanted:
            self._last_wanted = plan.charge_now
            await self.charger.async_set(plan.charge_now)

    async def _drive_garo(
        self,
        plan: Plan,
        windows: list[tuple[datetime, datetime]],
        mode: str,
        now: datetime,
    ) -> None:
        if self.garo is None or not self.settings.get(SET_GARO_SYNC):
            return
        if mode == MODE_PAUSED or not self.settings.get(SET_CHARGER_CONTROL):
            ranges: list[tuple[datetime, datetime]] = []
        else:
            ranges = merge_ranges(plan.slots, windows)
        due = self._garo_next_sync is None or now >= self._garo_next_sync
        if ranges == self._garo_last_ranges and not due:
            return
        ok = await self.garo.async_sync(ranges)
        self._garo_last_ranges = ranges if ok else None
        self._garo_next_sync = now + (GARO_SYNC_INTERVAL if ok else timedelta(minutes=1))
