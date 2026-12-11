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
    CONF_BATTERY_KWH,
    CONF_BLOCK_TOLERANCE,
    CONF_CAR_DURATION_ENTITY,
    CONF_CAR_LOCATION_ENTITY,
    CONF_CAR_MARGIN,
    CONF_CAR_PLUG_ENTITY,
    CONF_CAR_REFRESH_BUTTON,
    CONF_CAR_UPDATED_ENTITY,
    CONF_CHARGER_KW,
    CONF_DISCONNECTED_STATES,
    CONF_EFFICIENCY,
    CONF_FINISHED_STATES,
    CONF_FORECAST_ENTITIES,
    CONF_FORECAST_MARGIN,
    CONF_GARO_CHARGE_LIMIT,
    CONF_GARO_SCHEDULE_ENTITY,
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
)
from .garo_schedule import GaroScheduleSync
from .planner import (
    CarPlug,
    ChargeRound,
    Plan,
    PlanInput,
    PriceSlot,
    Reason,
    car_hours_with_margin,
    car_plug_state,
    make_plan,
    merge_ranges,
    needed_duration_from_soc,
    remaining_from_car,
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
        self._car_reading: tuple[Any, ...] | None = None
        self._charged_at_car_reading = timedelta()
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
        if car.get("reading") is not None:
            self._car_reading = tuple(car["reading"])
        self._charged_at_car_reading = timedelta(seconds=float(car.get("charged_at_reading_s") or 0))

    @callback
    def _data_to_store(self) -> dict[str, Any]:
        settings = {key: (value.isoformat() if isinstance(value, datetime) else value) for key, value in self.settings.items()}
        return {
            "settings": settings,
            "daily_averages": self.daily_averages,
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
                "reading": list(self._car_reading) if self._car_reading is not None else None,
                "charged_at_reading_s": round(self._charged_at_car_reading.total_seconds(), 1),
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
        for key in (
            CONF_REFERENCE_ENTITY,
            CONF_SOC_ENTITY,
            CONF_STATUS_ENTITY,
            CONF_CAR_DURATION_ENTITY,
            CONF_CAR_LOCATION_ENTITY,
            CONF_CAR_PLUG_ENTITY,
        ):
            if self.options.get(key):
                watched.append(self.options[key])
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
        """Copy the car's charging time (with margin) into the fixed charging time."""
        car_needed = self._car_duration()
        if car_needed is None:
            return False
        margin = float(self.options.get(CONF_CAR_MARGIN, DEFAULT_CAR_MARGIN))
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
        self.unit = None
        for entity_id in self.options.get(CONF_PRICE_ENTITIES, []):
            state = self.hass.states.get(entity_id)
            slots: list[PriceSlot] = []
            if state is not None:
                slots = slots_from_attributes(state.attributes, tz)
                if self.unit is None:
                    self.unit = state.attributes.get("unit_of_measurement")
            if not slots:
                slots = await self._nordpool_slots(entity_id)
                if slots and self.unit is None and state is not None:
                    self.unit = state.attributes.get("unit_of_measurement")
            groups.append(slots)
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

    def _car_duration(self) -> timedelta | None:
        """The car's own estimate of the time to its charge limit, without margin."""
        entity_id = self.options.get(CONF_CAR_DURATION_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            parsed = dt_util.parse_duration(str(state.state))
            return parsed if parsed is not None and parsed >= timedelta() else None
        unit = state.attributes.get("unit_of_measurement") or "min"
        if value < 0 or unit not in DURATION_UNITS:
            return None
        return timedelta(minutes=value * DURATION_UNITS[unit])

    def _car_home(self) -> bool | None:
        entity_id = self.options.get(CONF_CAR_LOCATION_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        return state.state in ("home", "on")

    def _car_plug_on(self) -> bool | None:
        entity_id = self.options.get(CONF_CAR_PLUG_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state not in ("on", "off"):
            return None
        return state.state == "on"

    def _car_updated(self) -> datetime | None:
        entity_id = self.options.get(CONF_CAR_UPDATED_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        return dt_util.parse_datetime(state.state) if state is not None else None

    def _track_plug_in(self, now: datetime) -> None:
        """Remember when a car was plugged in, and ask the car for fresh data then."""
        if not (self.connected and self.round.connected is False):
            return
        self.plugged_at = now
        self._save()
        wake = timedelta(minutes=float(self.options.get(CONF_WAKE_MINUTES, DEFAULT_WAKE_MINUTES)))
        if wake > timedelta():
            self.wake_until = now + wake

            @callback
            def _wake_over(_now: datetime) -> None:
                self.hass.async_create_task(self.async_refresh())

            self._unsubs.append(async_call_later(self.hass, wake + timedelta(seconds=1), _wake_over))
        button = self.options.get(CONF_CAR_REFRESH_BUTTON)
        if button:

            @callback
            def _refresh(_now: datetime) -> None:
                domain = button.split(".", 1)[0]
                service = "turn_on" if domain == "script" else "press"
                self.hass.async_create_task(self.hass.services.async_call(domain, service, {"entity_id": button}, blocking=False))

            delay = wake + CAR_REFRESH_AFTER_WAKE if wake > timedelta() else CAR_REFRESH_DELAY
            self._unsubs.append(async_call_later(self.hass, delay, _refresh))

    def _update_car(self) -> None:
        """Use the car's own charging time when it is the car in the charger."""
        car_raw = self._car_duration()
        margin = float(self.options.get(CONF_CAR_MARGIN, DEFAULT_CAR_MARGIN))
        self.car_needed = car_raw * (1 + margin / 100.0) if car_raw is not None else None
        self.car_plug = None
        self.duration_from_car = False
        if self.car_needed is None or self.duration_from_soc:
            return
        if self.connected is False:
            self.car_plug = CarPlug.NO
        else:
            self.car_plug = car_plug_state(self._car_home(), self._car_plug_on(), self._car_updated(), self.plugged_at)
        self.duration_from_car = self.settings.get(SET_DURATION_SOURCE) == SOURCE_CAR and self.car_plug in (
            CarPlug.YES,
            CarPlug.ASSUMED,
        )
        # A new reading from the car replaces what was booked before it.
        reading = (car_raw.total_seconds(), str(self._car_updated()))
        if reading != self._car_reading:
            self._car_reading = reading
            self._charged_at_car_reading = self.round.charged
            self._save()
        elif self.round.charged < self._charged_at_car_reading:
            # The round was reset (plug-in or long pause) after the reading.
            self._charged_at_car_reading = timedelta()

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
        self._update_car()
        if self.duration_from_soc:
            self.remaining = self.duration
        elif self.duration_from_car and self.car_needed is not None:
            self.duration = self.car_needed
            self.remaining = (
                timedelta()
                if self.round.finished
                else remaining_from_car(self.car_needed, self.round.charged, self._charged_at_car_reading)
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
