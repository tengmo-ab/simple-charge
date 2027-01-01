"""The charger controller, run against a tiny stand-in for Home Assistant."""

import asyncio
import importlib.util
from pathlib import Path
import sys
import types
from types import SimpleNamespace

PKG_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "simple_charge"
SELECT, LIMITER = "select.box", "switch.limiter"


def _load_charger():
    """Load charger.py with stub Home Assistant modules, removed again afterwards."""
    ha = types.ModuleType("homeassistant")
    const = types.ModuleType("homeassistant.const")
    const.STATE_ON, const.STATE_UNAVAILABLE, const.STATE_UNKNOWN = "on", "unavailable", "unknown"
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant, core.Event, core.EventStateChangedData = object, dict, dict
    core.callback = lambda func: func
    helpers = types.ModuleType("homeassistant.helpers")
    event = types.ModuleType("homeassistant.helpers.event")
    event.async_track_state_change_event = lambda hass, entities, cb: lambda: None
    own = types.ModuleType("simple_charge.const")
    for name in (
        "CONF_CONTROL_TYPE CONF_LIMITER_SWITCH CONF_SELECT_ENTITY CONF_SELECT_OFF CONF_SELECT_ON CONF_START_SCRIPT "
        "CONF_STOP_SCRIPT CONF_SWITCH_ENTITY CONTROL_NONE CONTROL_SCRIPT CONTROL_SELECT CONTROL_SWITCH"
    ).split():
        setattr(own, name, name.lower())
    stubs = {m.__name__: m for m in (ha, const, core, helpers, event, own)}
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location("simple_charge.charger", PKG_DIR / "charger.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                del sys.modules[name]
            else:
                sys.modules[name] = old
    return module


CHARGER = _load_charger()


class FakeHass:
    def __init__(self, **states: str) -> None:
        self.values = {SELECT: states["select"], LIMITER: states["limiter"]}
        self.calls: list[str] = []
        self.states = SimpleNamespace(get=lambda e: SimpleNamespace(state=self.values[e]) if e in self.values else None)
        self.services = SimpleNamespace(async_call=self._call)

    async def _call(self, domain, service, data, blocking=False):
        self.calls.append(service)
        if data["entity_id"] == LIMITER:
            self.values[LIMITER] = "on" if service == "turn_on" else "off"
        else:
            self.values[SELECT] = data["option"]


def _run(hass: FakeHass, want: bool, monkeypatch) -> str:
    async def no_wait(_delay):
        return None

    monkeypatch.setattr(CHARGER.asyncio, "sleep", no_wait)
    monkeypatch.setattr(CHARGER, "RETRY_DELAYS", (0.01,))
    options = {
        "conf_control_type": "control_select",
        "conf_select_entity": SELECT,
        "conf_select_on": "ALWAYS",
        "conf_select_off": "SCHEDULE",
        "conf_limiter_switch": LIMITER,
    }
    controller = CHARGER.ChargerController(hass, options, lambda: None)
    asyncio.run(asyncio.wait_for(controller._run(want), 5))
    return controller.status


def test_limiter_left_on_is_released_although_the_charger_already_charges(monkeypatch):
    hass = FakeHass(select="ALWAYS", limiter="on")
    assert _run(hass, True, monkeypatch) == "ok"
    assert hass.values == {SELECT: "ALWAYS", LIMITER: "off"}


def test_nothing_is_sent_when_everything_already_fits(monkeypatch):
    for select, limiter, want in (("ALWAYS", "off", True), ("SCHEDULE", "on", False), ("ALWAYS", "unavailable", True)):
        hass = FakeHass(select=select, limiter=limiter)
        assert _run(hass, want, monkeypatch) == "ok"
        assert hass.calls == []


def test_stop_puts_the_limiter_back(monkeypatch):
    hass = FakeHass(select="ALWAYS", limiter="off")
    assert _run(hass, False, monkeypatch) == "ok"
    assert hass.values == {SELECT: "SCHEDULE", LIMITER: "on"}
