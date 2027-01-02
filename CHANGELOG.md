# Changelog

## 2.9.2 – 2027-01-02

- **Fix: price sensors without a unit right after a restart.** The unit came from the price sensor, which
  can be unavailable at start-up; Home Assistant then warned that the unit was changing and paused the
  long-term statistics. The last known unit is now kept and remembered.

## 2.9.1 – 2027-01-01

- **Fix: reduced charging power after a Home Assistant restart during a charge.** The stop command
  sent at start-up could be replaced by a start command right after it had turned the current limiter
  on. The charger already reported "charging", so the limiter stayed on (seen live: 5.4 kW instead of
  11 kW). The limiter is now checked together with the charger.

## 2.9.0 – 2026-12-22

- **New pick step "elimination"** (right after the car's own report): when every other car
  reported "not plugged in" after the plug-in, or is away, the remaining car is the one in the
  charger. 21 Dec: the Tesla woke and said "not plugged in" while the Kona's data was old – the
  Kona is then the only car left, whatever the power reading or camera said.
- **Measured power counts only when the cars can be told apart:** their usual powers must be at
  least 1.5 kW apart. A Kona drawing 9–10.3 kW and a Tesla at 11 kW cannot, so a reading between
  them no longer moves the pick. Power also no longer overrides a car's own "not plugged in".
- **New option "Guest car at home"** (optional, *Car* step). While on – or the *which car* sensor
  names a guest – elimination, the *which car* sensor and "only one left" no longer pick a car
  (`car_reason: guest_possible`) and the fixed charging time applies unless a car reports itself.

## 2.8.3 – 2026-12-22

- **New per car: "Car awake (online)" sensor** (optional, for cars without a "last updated"
  sensor – Tesla: the Status sensor). When the car is seen awake after the plug-in, its plug report
  counts as current, so an awake car that says "not plugged in" is ruled out. 21 Dec: the Tesla woke
  at 21:19 after the plug-in and said "not plugged in", but that sensor had last changed days earlier,
  so the report counted as old and the Tesla stayed a candidate.

## 2.8.2 – 2026-12-22

- **Fix: the wrong car could be picked mid-charge.** Seen live: the Kona was plugged
  in and had itself reported "plugged in" after the plug-in, but it drew 10.3 kW
  (between its usual 9.2 and the Tesla's 11.0), and the camera said Tesla. The pick
  flipped to the Tesla, whose small need was already met, so charging stopped at
  00:49 and the Kona stayed at 31 % instead of 50 %.
  - A car that itself reports "plugged in" with data newer than the plug-in is now
    the strongest evidence, above measured power and the "which car" sensor.
    Older "plugged in" data still ranks below them.
  - During one plug-in the pick only moves to a car with equally strong or stronger
    evidence, so a camera or a power reading between two cars cannot flip it.
- New `car_reason` value `car_reported`.

## 2.8.1 – 2026-12-17

- **Fix:** *Copy charging time from the car* used another car's time when the car
  in the charger had none yet. Seen live: the Tesla was plugged in but asleep, and
  the button copied the Kona's time while the Kona was at work. It now uses only
  the car in the charger, or, when none is identified, the only car at home with a
  time; otherwise it reports that no time is available.
- The button is not needed with *Charging time from* set to the car: the car's
  time is used automatically as soon as the car reports.

## 2.8.0 – 2026-12-16

- **New: two cars.** A new optional step *Second car* with the same fields as
  *Car*. Simple Charge picks the car in the charger by, in order: the power the
  charger measured since the plug-in (each car's *usual charging power*), an
  optional *which car* sensor (for example a camera), the cars' own plug sensors,
  and last the only car that is not ruled out. When it is unclear the fixed
  charging time applies.
- **New: charging time from battery level.** Per car: *battery level*, *charge
  limit*, *battery size* and *usual charging power*, for cars that only report a
  charging time while charging (Tesla). The car's own charging time sensor is
  still used first when it has a value.
- New *Car* fields: *Name*, *Charger power sensor*, *Which car is at the charger*.
- Without a *last updated* sensor the car's plug sensor's last change is used, so
  cached data never counts as newer than the plug-in.
- After a plug-in the refresh button of every car at home is pressed.
- `sensor.<name>_needed_charging_time` has new attributes `car`, `car_reason`,
  `cars` and `plug_power_kw`. With two cars and no clear answer `car_hours` and
  `car_plugged_in` are empty.
- Existing single-car setups keep working unchanged.

## 2.7.0 – 2026-12-11

- **New: wake-up charge after plug-in** (*Fine tuning*, 0 = off). Charges for a
  short while right after a car is plugged in, whatever the price, so the car wakes
  up, reports to its cloud and works out its charging time. The status shows
  *Wake-up charge*. It is not booked as charging time and does not count as a
  started round, so the forecast still works. Needs the charger status sensor.
- The button that fetches fresh car data is pressed 60 s after the wake-up charge
  (or 90 s after the plug-in without one). It may now also be an `input_button`.

## 2.6.0 – 2026-12-11

- **New: charging time from the car.** A new optional setup step *Car* takes the
  car's own estimate of the time to its charge limit (for example Hyundai/Kia's
  *estimated charging time at charging station*), plus a margin (the car often
  assumes more power than the charger gives).
  - Used only when this car is the one in the charger: at home (optional location
    entity) and plugged in. Car clouds often hand out cached data, so the car's
    "not plugged in" only counts when it was reported after the charger saw a
    plug-in; older data is treated as "probably this car". With another car the
    fixed charging time applies.
  - Charged time is booked against the car's reading, so a stale estimate does not
    make the plan slide; a new reading from the car replaces it.
  - Optional button entity (or script) pressed once, 90 s after a plug-in, to fetch
    fresh data from the car.
- New select **Charging time from**: *Fixed time* or *The car (when plugged in)*.
- New button **Copy charging time from the car**: sets the fixed charging time to
  the car's time plus margin, rounded up to whole quarters.
- New attributes on `sensor.*_needed_charging_time`: `source`, `car_hours`,
  `car_plugged_in` (yes / assumed / no / away) and `plugged_in_at`.

## 2.5.0 – 2026-12-11

- **Fix:** a round that has started charging is finished on known prices. Before,
  the forecast kept competing during the round: on 10 Dec forecast quarters two days
  ahead were added one by one as the 48 h horizon moved, pushed the rest of the
  round out, and the car got 30 min of the 2.75 h it needed before leaving. Before
  the first charging in a round the forecast works as before.
- New attribute `round_started` on `sensor.*_needed_charging_time`.

## 2.4.0 – 2026-11-15

- **New: charger status sensor (car plugged in).** Optional, under *Fine tuning*.
  Before, the fixed charging time was counted down whenever *Charge now* was on,
  also on an empty outlet: the cheap night was "used up" and a car plugged in
  the next morning got nothing. With a status sensor (for Garo: `sensor.garo_status`):
  - charging time only counts while a car is plugged in,
  - plugging in starts a new round at once and the plan is made again,
  - a car that reports it is full ends the round, so nothing more is planned
    until it is plugged in again (or the usual 6 h pause has passed),
  - *Charge now* stays off in a cheap slot without a car; the status then says
    *No car plugged in*. The plan (and the Garo schedule) is still shown.
- **New: prefer one block.** When one unbroken block costs almost the same as the
  scattered cheapest slots (default: at most 1 % of the reference price more on
  average), the block is used. Fewer starts and stops for the car and the charger.
  Set *Prefer one block* to 0 for the old behaviour.
- New attributes `car_connected` (plan and needed charging time) and `car_full`.

## 2.3.0 – 2026-11-07

- **Fix:** a fixed charging time is now per round. Time already charged is booked and
  not planned again, so "2 h" means 2 h. Before, the plan was re-made every quarter
  with the full 2 h still to go, so it slid forward and kept the charger on much
  longer than asked (seen live: on 00:30–03:30 instead of the eight planned quarters).
- A round ends after 6 h without charging; the next one starts with the full time.
  With a battery level sensor nothing changes (the car's level already says what is left).
- `sensor.*_needed_charging_time` now shows the time still needed in this round, with
  attributes `total_hours`, `charged_this_round_hours`, `round_last_charging` and
  `from_battery_level`.

## 2.2.0 – 2026-11-05

- `sensor.*_plan` has a new attribute `forecast_slots`: the forecast slots the
  planner is waiting for (with their forecast price), so dashboards can draw them.

## 2.1.1 – 2026-11-05

- Entity ids are always English (`binary_sensor.simple_charge_charge_now`, …),
  also when Home Assistant runs in another language. Names stay translated.
  Existing entities keep their ids; remove and re-add the entry to get the new ones.

## 2.1.0 – 2026-11-05

- New select **Ready by mode**: *Must finish (ignore price)* (as before) or
  *Within price limits*, which only uses slots before the deadline that are also
  below the max price / relative limit. The car may then end up only partly
  charged, but never at an expensive price.
- Tested on Home Assistant 2026.11 and its built-in Marketplace.

## 2.0.0 – 2026-11-05

First release as a Home Assistant integration (version 1 was a template
binary sensor and two automations).

- UI setup and options, English and Swedish.
- Planner: cheapest slots covering the wanted charging time, fixed and relative
  price limits, hysteresis for a running slot, "ready by" deadline, force window.
- Optional price forecast: waits for a clearly cheaper day (with a safety margin
  and a maximum wait).
- Optional battery level based charging time (battery size, charger power, target level).
- Works with any price sensor that has a timestamped price list, and with the
  official Nord Pool integration.
- Charger control through a switch, a mode select or scripts, edge triggered with
  retries until the charger confirms (for flaky Wi-Fi); optional limiter switch.
- Modes Smart / Charge now / Paused, and a "Control charger" switch for plan-only
  use together with a solar controller.
- Optional Garo wallbox schedule mirroring through the garo_wallbox integration.
- Actions `simple_charge.force_charge` and `simple_charge.clear_force`.
