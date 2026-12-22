"""Constants for Simple Charge."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "simple_charge"
NAME: Final = "Simple Charge"

# Config entry options -------------------------------------------------------
CONF_NAME: Final = "name"
CONF_PRICE_ENTITIES: Final = "price_entities"
CONF_FORECAST_ENTITIES: Final = "forecast_entities"
CONF_REFERENCE_ENTITY: Final = "reference_entity"
CONF_NORDPOOL_AREA: Final = "nordpool_area"

CONF_CONTROL_TYPE: Final = "control_type"
CONF_SWITCH_ENTITY: Final = "switch_entity"
CONF_SELECT_ENTITY: Final = "select_entity"
CONF_SELECT_ON: Final = "select_on_option"
CONF_SELECT_OFF: Final = "select_off_option"
CONF_START_SCRIPT: Final = "start_script"
CONF_STOP_SCRIPT: Final = "stop_script"
CONF_LIMITER_SWITCH: Final = "limiter_switch"

CONF_HYSTERESIS: Final = "hysteresis_pct"
CONF_FORECAST_MARGIN: Final = "forecast_margin_pct"
CONF_MAX_WAIT_HOURS: Final = "max_wait_hours"
CONF_REFERENCE_DAYS: Final = "reference_days"

CONF_SOC_ENTITY: Final = "soc_entity"
CONF_BATTERY_KWH: Final = "battery_kwh"
CONF_CHARGER_KW: Final = "charger_kw"
CONF_EFFICIENCY: Final = "efficiency_pct"

CONF_STATUS_ENTITY: Final = "status_entity"
CONF_DISCONNECTED_STATES: Final = "disconnected_states"
CONF_FINISHED_STATES: Final = "finished_states"
CONF_BLOCK_TOLERANCE: Final = "block_tolerance_pct"
CONF_WAKE_MINUTES: Final = "wake_charge_minutes"

CONF_CAR_DURATION_ENTITY: Final = "car_duration_entity"
CONF_CAR_LOCATION_ENTITY: Final = "car_location_entity"
CONF_CAR_PLUG_ENTITY: Final = "car_plug_entity"
CONF_CAR_UPDATED_ENTITY: Final = "car_updated_entity"
CONF_CAR_REFRESH_BUTTON: Final = "car_refresh_button"
CONF_CAR_MARGIN: Final = "car_margin_pct"
CONF_CAR_NAME: Final = "car_name"
CONF_CAR_SOC_ENTITY: Final = "car_soc_entity"
CONF_CAR_LIMIT_ENTITY: Final = "car_limit_entity"
CONF_CAR_BATTERY_KWH: Final = "car_battery_kwh"
CONF_CAR_POWER_KW: Final = "car_power_kw"
CONF_CAR_AWAKE_ENTITY: Final = "car_awake_entity"
# Settings of a second car use the same names with this prefix instead of "car_".
CAR2_PREFIX: Final = "car2_"
CAR_PREFIXES: Final = ("car_", CAR2_PREFIX)


def car_key(prefix: str, key: str) -> str:
    """The option name of ``key`` (a ``CONF_CAR_*`` name) for the car with ``prefix``."""
    return prefix + key.removeprefix("car_")


# Which car is in the charger: the charger's power meter and an optional "which
# car" sensor (state = a car's name), shared by all cars.
CONF_CHARGER_POWER_ENTITY: Final = "charger_power_entity"
CONF_CAR_IDENTITY_ENTITY: Final = "car_identity_entity"
# On while a car that is none of the configured ones (a guest) is at home: then ruling
# out one car no longer proves it is the other one.
CONF_GUEST_ENTITY: Final = "guest_entity"

CONF_GARO_SCHEDULE_ENTITY: Final = "garo_schedule_entity"
CONF_GARO_CHARGE_LIMIT: Final = "garo_charge_limit"

CONTROL_NONE: Final = "none"
CONTROL_SWITCH: Final = "switch"
CONTROL_SELECT: Final = "select"
CONTROL_SCRIPT: Final = "script"
CONTROL_TYPES: Final = [CONTROL_NONE, CONTROL_SWITCH, CONTROL_SELECT, CONTROL_SCRIPT]

DEFAULT_HYSTERESIS: Final = 15.0
DEFAULT_FORECAST_MARGIN: Final = 15.0
DEFAULT_MAX_WAIT_HOURS: Final = 72.0
DEFAULT_REFERENCE_DAYS: Final = 7
DEFAULT_EFFICIENCY: Final = 90.0
DEFAULT_GARO_CHARGE_LIMIT: Final = 16
DEFAULT_DISCONNECTED_STATES: Final = "NOT_CONNECTED, off, disconnected, unplugged"
DEFAULT_FINISHED_STATES: Final = "CHARGING_FINISHED"
DEFAULT_BLOCK_TOLERANCE: Final = 1.0
DEFAULT_CAR_MARGIN: Final = 10.0
DEFAULT_WAKE_MINUTES: Final = 0.0

# Runtime settings (changed through the integration's own entities) ---------
SET_MODE: Final = "mode"
SET_CHARGER_CONTROL: Final = "charger_control"
SET_DURATION_HOURS: Final = "duration_hours"
SET_MAX_PRICE: Final = "max_price"
SET_RELATIVE_LIMIT: Final = "relative_limit_pct"
SET_USE_FORECAST: Final = "use_forecast"
SET_DEADLINE_ENABLED: Final = "deadline_enabled"
SET_DEADLINE: Final = "deadline"
SET_DEADLINE_MODE: Final = "deadline_mode"
SET_WINDOW_START: Final = "force_window_start"
SET_WINDOW_END: Final = "force_window_end"
SET_TARGET_SOC: Final = "target_soc"
SET_GARO_SYNC: Final = "garo_schedule_sync"
SET_DURATION_SOURCE: Final = "duration_source"

SOURCE_MANUAL: Final = "manual"
SOURCE_CAR: Final = "car"
DURATION_SOURCES: Final = [SOURCE_MANUAL, SOURCE_CAR]

MODE_SMART: Final = "smart"
MODE_FORCE: Final = "force"
MODE_PAUSED: Final = "paused"
MODES: Final = [MODE_SMART, MODE_FORCE, MODE_PAUSED]

DEADLINE_STRICT: Final = "must_finish"
DEADLINE_LIMITS: Final = "within_price_limits"
DEADLINE_MODES: Final = [DEADLINE_STRICT, DEADLINE_LIMITS]

DEFAULT_SETTINGS: Final = {
    SET_MODE: MODE_SMART,
    SET_CHARGER_CONTROL: True,
    SET_DURATION_HOURS: 2.0,
    SET_MAX_PRICE: 0.0,  # 0 = no fixed cap
    SET_RELATIVE_LIMIT: 0.0,  # 0 = no relative cap
    SET_USE_FORECAST: True,
    SET_DEADLINE_ENABLED: False,
    SET_DEADLINE: None,
    SET_DEADLINE_MODE: "must_finish",
    SET_WINDOW_START: None,
    SET_WINDOW_END: None,
    SET_TARGET_SOC: 80.0,
    SET_GARO_SYNC: False,
    SET_DURATION_SOURCE: SOURCE_CAR,
}

STORAGE_VERSION: Final = 1

SERVICE_FORCE_CHARGE: Final = "force_charge"
SERVICE_CLEAR_FORCE: Final = "clear_force"
ATTR_DURATION: Final = "duration"
ATTR_ENTRY_ID: Final = "config_entry_id"
