<p align="center">
  <img src="docs/logo.png" alt="Simple Charge" height="80">
</p>

<p align="center">
  <a href="https://github.com/tengmo-ab/simple-charge/releases"><img alt="Release" src="https://img.shields.io/github/v/release/tengmo-ab/simple-charge?sort=semver"></a>
  <img alt="Marketplace / HACS custom" src="https://img.shields.io/badge/Marketplace%20%2F%20HACS-custom-41BDF5.svg">
  <img alt="Home Assistant" src="https://img.shields.io/badge/Home%20Assistant-2025.6%2B-blue">
</p>

**Simple Charge** charges your electric car in the cheapest 15-minute (or hourly)
slots of the day. It reads the spot prices you already have in Home Assistant,
picks the cheapest slots that cover the charging time you ask for, and turns
your charger on and off. It works with any charger that Home Assistant can
switch, and it can step aside completely when a solar controller should take over.

It is meant to stay simple to understand: one number for "how long", two
optional price limits, and a sensor that tells you in plain words when it will
charge and why.

## How it decides

1. **Charging time.** You set how many hours the car should get (for example 2 h).
   If you add a battery level sensor, battery size and charger power, the time is
   calculated from the car's level and your target instead.
   A fixed time is per round: time already charged counts, so 2 h means 2 h in
   total. A round ends after 6 h without charging, and the next one starts again
   with the full time. With a *car charging time sensor* (optional, see *Car*
   below) the car says how long it needs while it is the one plugged in. With a *charger status sensor* (optional) the time only
   counts while a car is plugged in, plugging in starts a new round at once, and
   a car that reports it is full ends the round.
2. **Cheap enough?** A slot may be used if it is at or below both limits you
   turned on:
   - **Max price** – a fixed cap (0 = off).
   - **Relative limit** – a percentage of a reference average (0 = off). The
     reference is a sensor you pick, or Simple Charge's own rolling average of the
     last days' prices.
3. **Cheapest first.** Among the known future slots (today + tomorrow once the
   day-ahead prices are out) it picks the cheapest until the charging time is covered.
   If one unbroken block costs almost the same (by default at most 1 % of the
   reference price more on average), the block wins: fewer starts and stops.
4. **Worth waiting?** *(optional)* If you have a price forecast for the coming
   days, forecast slots compete too, made 15 % more expensive as a safety margin.
   If a later day is clearly cheaper, Simple Charge waits. It never charges on a
   forecast, and it stops waiting when the car has gone too long without a charge
   (default 72 h). Once a round has started charging, the rest of it is charged on
   known prices: the forecast no longer competes.
5. **Ready by.** With a deadline switched on, only slots before the deadline are
   used and the forecast is ignored. *Ready by mode* decides about price:
   - **Must finish** (default) – price limits are ignored, the car is done in time
     whatever it costs.
   - **Within price limits** – the limits still apply. The car gets the cheap slots
     before the deadline and may end up only partly charged. A short window before
     the deadline also tends to keep the charging in fewer, longer blocks.
   The deadline switches itself off once it has passed.
6. **Force window / Charge now.** A force window (or the `force_charge` action)
   charges regardless of price.

Charging "a little and often" (for example 2 h every cheap night) usually gets a
better average price for a daily-driven car than trying to hit the single cheapest
night of the week. That is the default behaviour; the forecast step adds a nudge to
skip a night when the next one looks clearly cheaper.

A slot that is already charging may cost a bit more (hysteresis, default 15 %)
before it is dropped, so a small change in the reference average does not stop
a charge halfway.

## Installation

**Home Assistant 2026.11 and later (built-in Marketplace)**

1. Settings → **Marketplace** → add a custom repository:
   `https://github.com/tengmo-ab/simple-charge`, category **Integration**
   (adding custom repositories needs the Marketplace's GitHub connection, and the
   repository must be public).
2. Install **Simple Charge** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Simple Charge.**

**Older versions with HACS:** HACS → ⋮ → **Custom repositories**, same URL, type
**Integration**, then install and restart.

Both show the release version (for example `2.1.0`), taken from the GitHub releases.

Manual install: copy `custom_components/simple_charge` into your
`config/custom_components/` folder and restart.

## Setup

| Step | What you choose |
| --- | --- |
| Prices | One or more price sensors with today's/tomorrow's prices. Optional forecast sensors and an optional reference average sensor. |
| Charger | How to start/stop charging: a **switch**, a **mode select** (one option charges, one stops), your own **start/stop scripts**, or **only plan** (use the *Charge now* sensor in your own automations). |
| Charger entities | The switch/select/scripts, plus an optional *current limiter switch* that is turned off while charging. |
| Car (optional) | The car's own charging time sensor (or battery level + charge limit + battery size), its usual charging power and a margin, plus optional location, plug sensor, "last updated" timestamp and a button that fetches fresh car data. Also the charger's power sensor and an optional "which car" sensor. |
| Second car (optional) | The same fields for a second car on the same charger. |
| Fine tuning | Hysteresis, forecast margin, max wait, prefer one block, charger status sensor (car plugged in), wake-up charge after plug-in, battery level + battery size + charger power, optional Garo schedule. |

Everything can be changed later under **Configure**.

### Supported price sources

Any sensor that carries a list of prices with timestamps in its attributes, for example:

| Integration | Attributes used |
| --- | --- |
| Nord Pool (HACS, `custom-components/nordpool`) | `raw_today`, `raw_tomorrow` |
| Nord Pool (official integration) | fetched with the `nordpool.get_prices_for_date` action (shown per kWh) |
| ENTSO-e | `prices_today`, `prices_tomorrow`, `prices` |
| Energi Data Service | `raw_today`, `raw_tomorrow`, `forecast` |
| Template / own sensors, AI price forecasts | `data`, `prices`, `forecast` with `start`, `end` (optional), `price`/`value` |

Several sensors are merged (for example one for today and one for tomorrow).
Prices are used in the sensor's own unit, so set the max price in that unit too.

## Entities

| Entity | Purpose |
| --- | --- |
| `binary_sensor.<name>_charge_now` | **On when the car should charge.** Use it in other automations if you like. Attributes: `reason`, `next_start`. |
| `sensor.<name>_plan` | Planned charging in plain text, e.g. `5/11 23:15–00:00, 6/11 02:00–03:00`. Attributes: `slots`, `forecast_slots` (what it waits for), average price, price limit. |
| `sensor.<name>_status` | Why: charging, scheduled, waiting for a cheaper forecast, too expensive, no car plugged in, paused, … |
| `sensor.<name>_next_start` | When the next (or current) charging block starts. |
| `sensor.<name>_price_limit` / `_reference_price` | The limit in use and the reference average. |
| `sensor.<name>_needed_charging_time` | Hours still needed in this round (fixed, or from battery level). Attributes: `car_connected`, `car_full`. |
| `sensor.<name>_charger_command` | Diagnostic: last command and whether the charger confirmed it. |
| `select.<name>_mode` | **Smart** (cheapest prices), **Charge now** (always on), **Paused** (hands off). |
| `switch.<name>_control_charger` | Off = plan only, never touch the charger. |
| `number.<name>_charging_time` | Hours to charge per plan. |
| `number.<name>_max_price` / `_relative_limit` | Price limits (0 = off). |
| `switch.<name>_ready_by` + `datetime.<name>_ready_by_time` | Finish before a time. |
| `select.<name>_ready_by_mode` | *Must finish* or *Within price limits*. |
| `datetime.<name>_force_window_start` / `_end` | Always charge inside this window. |
| `switch.<name>_use_price_forecast` | Only when forecast sensors are set up. |
| `number.<name>_target_battery_level` | Only when battery level and size are set up. |
| `select.<name>_charging_time_source` | *Fixed time* or *The car (when plugged in)*. Only with a car set up. |
| `button.<name>_sync_charging_time_from_car` | Copies the car's time (+ margin, whole quarters) into *Charging time*. Only with a car set up. |
| `switch.<name>_write_garo_schedule` | Only when a Garo schedule sensor is set up. |

### Actions

- `simple_charge.force_charge` – charge from now for `duration` (default 1 h).
- `simple_charge.clear_force` – remove the force window.

## Working together with solar charging

Simple Charge never fights other automations. It only sends a command when its own
plan flips between "charge" and "don't charge" (and once at start-up), then retries
until the charger confirms that state. In between, a solar controller or a person
may change the charger freely.

- **Paused** – Simple Charge stops the charger once if it was the one that started
  it, then keeps its hands off. Use this when solar should take over.
- **Control charger off** – the plan keeps running and `binary_sensor.*_charge_now`
  stays up to date, but nothing is sent. Use this for a combination where another
  controller (for example a solar/battery app) reads *Charge now* as a "grid charge
  wanted" request.

## Flaky Wi-Fi chargers

Commands are retried (10 s, 20 s, 30 s, then every minute) until the charger reports
the wanted state, and the controller waits for an offline charger to come back
(up to 2 h). The `charger_command` sensor shows *Retrying* or *Charger offline*.

### Garo wallboxes: write the plan into the box

With the [garo_wallbox](https://github.com/sockless-coding/garo_wallbox) integration,
Simple Charge can also write the plan into the box's own weekly schedule
(Fine tuning → *Garo schedule sensor*, then turn on *Write Garo schedule*). When the
box is in `SCHEMA` mode it then charges at the planned times even if Home Assistant
cannot reach it. Notes:

- Simple Charge owns the whole box schedule while this is on: entries it did not
  plan are removed.
- Entries are removed again as soon as their time has passed, because the Garo
  schedule repeats every week. Nothing is written more than 6 days ahead.
- Use the select control with `ALWAYS_ON` (charge) and `SCHEMA` (stop) so the
  schedule is active whenever Simple Charge is not forcing a charge.

## Dashboard example

```yaml
type: entities
title: Car charging
entities:
  - entity: select.simple_charge_mode
  - entity: sensor.simple_charge_status
  - entity: sensor.simple_charge_plan
  - entity: number.simple_charge_charging_time
  - entity: number.simple_charge_max_price
  - entity: number.simple_charge_relative_limit
  - entity: switch.simple_charge_ready_by
  - entity: datetime.simple_charge_ready_by_time
  - entity: binary_sensor.simple_charge_charge_now
```

## Migrating from a template sensor (version 1)

Version 1 of this idea was a template `binary_sensor` plus two automations. To move:

1. Set up Simple Charge with the same price sensors and copy your values:
   charging hours → *Charging time*, fixed threshold → *Max price*, the share of the
   recent average (for example `* 0.5`) → *Relative limit* `50 %`, the average sensor
   → *Reference average price*.
2. Turn off the old automations, then remove the old template sensor.
3. If other automations read the old binary sensor, either point them at
   `binary_sensor.<name>_charge_now` or rename the new entity to the old entity id
   (Settings → Entities → the entity → ⚙ → Entity ID).

### Car

The *Car* step lets one car say how long it needs, for example with the
Hyundai/Kia integration (`kia_uvo`):

| Field | Hyundai/Kia example |
| --- | --- |
| Car's charging time sensor | `sensor.<car>_estimated_charging_time_at_charging_station` (minutes to the AC charge limit) |
| Margin | 15 % for an 11 kW car on a charger that gives about 9 kW |
| Car location | `device_tracker.<car>_location` |
| Car plugged in sensor | `binary_sensor.<car>_ev_battery_plug` |
| Car data last updated | `sensor.<car>_last_updated` |
| Button that fetches fresh car data | `button.<car>_force_update` (pressed once per plug-in; it wakes the car) |

A *wake-up charge* (Fine tuning, for example 1 min) right after the plug-in makes
most cars report to their cloud at once, so the charging time is fresh before the
plan is made. It costs a few öre and is not counted as charging time.

The car's time is used when *Charging time from* is *The car* and the car is the
one in the charger. `sensor.<name>_needed_charging_time` shows the decision in
`source` and `car_plugged_in`: *yes* (the car says so), *assumed* (its data is
older than the plug-in), *no* (it says it is not plugged in, after the plug-in:
another car) or *away*.

Cars that only report a charging time while charging (Tesla) can use the battery
level instead: *battery level*, *charge limit* (empty = 100 %), *battery size* and
*usual charging power* give the time, the margin covers the losses.

| Field | Tesla Fleet example |
| --- | --- |
| Name | `Tesla` |
| Car's battery level | `sensor.<car>_battery_level` |
| Car's charge limit | `number.<car>_charge_limit` |
| Battery size | 75 kWh (Model Y Long Range, usable) |
| Usual charging power | 11 kW |
| Car plugged in sensor | `binary_sensor.<car>_charge_cable` |
| Car location | `device_tracker.<car>_location` |
| Button that fetches fresh car data | `button.<car>_wake` |

Without a *last updated* sensor the plug sensor's last change stands in for it,
so a cached "not plugged in" never counts as newer than the plug-in. Give such a car a
*car awake (online)* sensor (Tesla: Status): seen awake after the plug-in, its plug report counts as
current.

### Two cars

Set up the second car in the *Second car* step. Which car is in the charger is
decided in this order (attributes `car` and `car_reason` on
`sensor.<name>_needed_charging_time`, plus `cars` with each car's view):

1. **car_reported** – exactly one car itself reported "plugged in" with data newer
   than the plug-in. Nothing beats the car's own fresh report.
2. **elimination** – every other car is ruled out: it reported "not plugged in" with
   data newer than the plug-in (or awake after it), or it is away – and no guest car is
   at home. Then the remaining car is the one in the charger. A car with a reliable
   cloud API (Tesla) saying "not plugged in" thereby identifies a car with a slow one.
3. **power** – the power the charger measured since the plug-in is within 1 kW of
   one car's *usual charging power* (and clearly closer than to the other). Set
   the *charger power sensor* in the *Car* step. Used only when the cars' usual powers
   are at least 1.5 kW apart – closer than that, a reading between them is noise, not
   evidence, and would only make the pick worry and flicker. It never overrides a car's
   own "not plugged in" or "away".
4. **identity** – the *which car* sensor (for example a camera that sees which car
   is parked at the charger) has a state that contains one car's name.
5. **car** – exactly one car says it is plugged in (older data).
6. **only** – only one car is not ruled out by older data.

Optional *guest car at home* sensor (`binary_sensor`/`input_boolean`, *Car* step): while
it is on – or the *which car* sensor names a guest ("gäst", "guest") – elimination,
the *which car* sensor and *only* no longer pick a car (`car_reason: guest_possible`),
because a car saying "not plugged in" no longer proves it is the other one. The fixed
charging time applies unless a car reports itself.

During one plug-in the pick only moves to a car with equally strong or stronger
evidence, so a camera or a power reading between two cars cannot flip it.

When it is still unclear (`ambiguous`), or another car is plugged in, the fixed
charging time applies. With every car at home, all refresh buttons are pressed
after a plug-in.

## Roadmap

- Guest cars: a separate guest charging time for an unknown car (guest detection exists since 2.9.0).
- Charging power from the charger itself to fine-tune the needed time.

## Development

```bash
python -m venv .venv && .venv/bin/pip install pytest pillow ruff
.venv/bin/python -m pytest          # planner and price parsing, no Home Assistant needed
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python scripts/make_brand.py   # redraw the logo
```

Releases: bump `version` in `manifest.json`, add a `CHANGELOG.md` entry, push a tag
`vX.Y.Z`. The release workflow publishes the GitHub release that HACS reads.

## License

Apache License 2.0, see [LICENSE](LICENSE).
