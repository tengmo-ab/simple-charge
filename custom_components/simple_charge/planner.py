"""Pure planning logic for Simple Charge.

No Home Assistant imports here, so the algorithm can be unit tested on its own.

The idea in one paragraph: the car needs ``duration`` of charging. Among the
price slots we know (today + tomorrow from the price source) we keep the ones
that are cheap enough (below a fixed cap and below a share of a reference
average), and pick the cheapest of them until the duration is covered. If a
price forecast for the following days is available, forecast slots join the
competition with a safety margin added to their price: when the forecast says a
later day is clearly cheaper, the known slots lose and we wait. Only known
slots are ever charged. A deadline ("ready by") only allows slots before it and
turns the forecast off. In the default "must finish" mode it also ignores the
price caps, so the car is done in time whatever it costs; in "within price
limits" mode the caps still apply and the car may end up only partly charged.
Once a round has started charging, the forecast no longer competes: the rest of
the round is charged on known prices instead of being pushed to a later day.
A force window always charges. When one unbroken block costs almost the same as
the scattered cheapest slots, the block is used instead (fewer starts and stops).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum


class Reason(StrEnum):
    """Why the plan says charge / do not charge right now."""

    PAUSED = "paused"
    FORCED = "forced"
    FORCE_WINDOW = "force_window"
    CHARGING = "charging"
    SCHEDULED = "scheduled"
    WAITING_FOR_FORECAST = "waiting_for_forecast"
    TOO_EXPENSIVE = "too_expensive"
    NO_PRICES = "no_prices"
    NOTHING_NEEDED = "nothing_needed"
    NOT_CONNECTED = "not_connected"
    WAKE_UP = "wake_up"


@dataclass(frozen=True, slots=True)
class PriceSlot:
    """One price interval (usually 15 minutes)."""

    start: datetime
    end: datetime
    price: float
    forecast: bool = False

    @property
    def length(self) -> timedelta:
        return self.end - self.start

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment < self.end


@dataclass(slots=True)
class PlanInput:
    """Everything the planner needs. All datetimes must be timezone aware."""

    now: datetime
    prices: list[PriceSlot]
    duration: timedelta
    forecast: list[PriceSlot] = field(default_factory=list)
    max_price: float | None = None
    relative_limit_pct: float | None = None
    reference_price: float | None = None
    deadline: datetime | None = None
    deadline_respects_limits: bool = False
    force_windows: list[tuple[datetime, datetime]] = field(default_factory=list)
    currently_charging: bool = False
    hysteresis_pct: float = 15.0
    forecast_margin_pct: float = 15.0
    use_forecast: bool = True
    # Charging has started in this round: finish it on known prices, the forecast
    # may no longer take over the rest.
    round_started: bool = False
    forecast_horizon: timedelta = timedelta(days=2)
    # One unbroken block may cost this much more per unit (average price, in the
    # price unit) than the scattered cheapest slots. 0 = always the cheapest slots.
    block_tolerance: float = 0.0


@dataclass(slots=True)
class Plan:
    """Result of one planning round."""

    charge_now: bool
    reason: Reason
    slots: list[PriceSlot] = field(default_factory=list)
    waiting_for: list[PriceSlot] = field(default_factory=list)
    threshold: float | None = None
    active_force_window: tuple[datetime, datetime] | None = None

    @property
    def planned_duration(self) -> timedelta:
        return sum((s.length for s in self.slots), timedelta())

    @property
    def average_price(self) -> float | None:
        total = self.planned_duration.total_seconds()
        if not total:
            return None
        return sum(s.price * s.length.total_seconds() for s in self.slots) / total

    def next_start(self, now: datetime) -> datetime | None:
        """Start of the running or next planned block of slots."""
        block_start: datetime | None = None
        previous_end: datetime | None = None
        for slot in self.slots:
            if previous_end is None or slot.start > previous_end:
                block_start = slot.start
            previous_end = slot.end
            if slot.end > now:
                return block_start
        return None


def compute_threshold(
    max_price: float | None,
    relative_limit_pct: float | None,
    reference_price: float | None,
) -> float | None:
    """The price a slot must stay at or below, or None for "no limit"."""
    limits: list[float] = []
    if max_price is not None:
        limits.append(max_price)
    if relative_limit_pct and reference_price is not None:
        limits.append(reference_price * relative_limit_pct / 100.0)
    return min(limits) if limits else None


def _pick_cheapest(candidates: list[PriceSlot], needed: timedelta) -> list[PriceSlot]:
    """Cheapest slots first (earlier wins a tie) until ``needed`` is covered."""
    chosen: list[PriceSlot] = []
    covered = timedelta()
    for slot in sorted(candidates, key=lambda s: (s.price, s.start)):
        if covered >= needed:
            break
        chosen.append(slot)
        covered += slot.length
    return chosen


def _average_price(slots: list[PriceSlot]) -> float:
    total = sum(s.length.total_seconds() for s in slots)
    return sum(s.price * s.length.total_seconds() for s in slots) / total if total else 0.0


def _prefer_block(
    chosen: list[PriceSlot],
    candidates: list[PriceSlot],
    needed: timedelta,
    tolerance: float,
    now: datetime,
    keep_running: bool,
) -> list[PriceSlot]:
    """Swap scattered slots for one unbroken block when it costs almost the same.

    The block may be at most ``tolerance`` more expensive per unit on average.
    While charging, a block that continues the running slot is preferred, so the
    choice does not jump around from quarter to quarter.
    """
    if tolerance <= 0 or len(chosen) < 2:
        return chosen
    if len(merge_ranges(chosen)) == 1:
        return chosen
    limit = _average_price(chosen) + tolerance
    ordered = sorted(candidates, key=lambda s: s.start)
    best: tuple[tuple[bool, float, datetime], list[PriceSlot]] | None = None
    for first in range(len(ordered)):
        block: list[PriceSlot] = []
        covered = timedelta()
        for slot in ordered[first:]:
            if block and slot.start != block[-1].end:
                break
            block.append(slot)
            covered += slot.length
            if covered >= needed:
                break
        if covered < needed:
            continue
        price = _average_price(block)
        if price > limit:
            continue
        key = (not (keep_running and block[0].contains(now)), price, block[0].start)
        if best is None or key < best[0]:
            best = (key, block)
    return best[1] if best else chosen


def make_plan(data: PlanInput) -> Plan:
    """Decide which slots to charge in and whether to charge right now."""
    now = data.now
    active_window = next(((start, end) for start, end in data.force_windows if start <= now < end), None)

    future = sorted((s for s in data.prices if s.end > now), key=lambda s: s.start)
    threshold = compute_threshold(data.max_price, data.relative_limit_pct, data.reference_price)

    plan = Plan(charge_now=False, reason=Reason.NOTHING_NEEDED, threshold=threshold)

    def cheap_enough(slot: PriceSlot) -> bool:
        if threshold is None:
            return True
        limit = threshold
        if data.currently_charging and slot.contains(now):
            # Do not stop half way through a slot because the
            # reference average moved a little.
            limit = threshold * (1 + data.hysteresis_pct / 100.0)
        return slot.price <= limit

    if data.duration > timedelta() and future:
        if data.deadline is not None:
            # "Ready by": only slots before the deadline, no forecast. Price caps
            # apply only in the "within price limits" mode.
            candidates = [s for s in future if s.start < data.deadline and (not data.deadline_respects_limits or cheap_enough(s))]
            chosen = _pick_cheapest(candidates, data.duration)
            chosen = _prefer_block(chosen, candidates, data.duration, data.block_tolerance, now, data.currently_charging)
            plan.slots = sorted(chosen, key=lambda s: s.start)
        else:
            candidates = [s for s in future if cheap_enough(s)]

            pool = list(candidates)
            if data.use_forecast and data.forecast and not data.round_started:
                last_known = future[-1].end
                horizon_end = now + data.forecast_horizon
                factor = 1 + data.forecast_margin_pct / 100.0
                for f in data.forecast:
                    if f.start < last_known or f.start >= horizon_end:
                        continue
                    pessimistic = PriceSlot(f.start, f.end, f.price * factor, True)
                    if threshold is None or pessimistic.price <= threshold:
                        pool.append(pessimistic)

            chosen = _pick_cheapest(pool, data.duration)
            if not any(s.forecast for s in chosen):
                chosen = _prefer_block(chosen, candidates, data.duration, data.block_tolerance, now, data.currently_charging)
            plan.slots = sorted((s for s in chosen if not s.forecast), key=lambda s: s.start)
            # Report forecast slots with their real forecast price, not the padded one.
            original = {f.start: f for f in data.forecast}
            plan.waiting_for = sorted((original.get(s.start, s) for s in chosen if s.forecast), key=lambda s: s.start)

    charging_slot = any(s.contains(now) for s in plan.slots)

    if active_window is not None:
        plan.charge_now = True
        plan.reason = Reason.FORCE_WINDOW
        plan.active_force_window = active_window
    elif charging_slot:
        plan.charge_now = True
        plan.reason = Reason.CHARGING
    elif data.duration <= timedelta():
        plan.reason = Reason.NOTHING_NEEDED
    elif not future:
        plan.reason = Reason.NO_PRICES
    elif plan.slots:
        plan.reason = Reason.SCHEDULED
    elif plan.waiting_for:
        plan.reason = Reason.WAITING_FOR_FORECAST
    else:
        plan.reason = Reason.TOO_EXPENSIVE
    return plan


ROUND_RESET_GAP = timedelta(hours=6)
ROUND_MAX_STEP = timedelta(minutes=5)
ROUND_MIN_REMAINING = timedelta(minutes=1)


@dataclass(slots=True)
class ChargeRound:
    """Charging time already given in the current round.

    A fixed charging time (say 2 h) is what the car needs per round, not "2 h from
    now, re-planned every quarter". Without this the plan slides: each quarter that
    charges is replaced by a new one, so the charger stays on far longer than asked.

    The time is booked as it happens. A round ends when nothing has charged for
    ``ROUND_RESET_GAP``; the next round then starts with the full time again. One
    booking step is capped so a restart or a stalled update cannot add hours.

    When the charger can tell whether a car is plugged in (``connected``; None =
    unknown), time is only booked with a car connected, plugging in starts a new
    round at once, and a car that reports it is full ends the round early.
    """

    charged: timedelta = field(default_factory=timedelta)
    last_tick: datetime | None = None
    last_charging: datetime | None = None
    connected: bool | None = None
    finished: bool = False

    def advance(self, now: datetime, charging: bool, connected: bool | None = None, finished: bool = False) -> None:
        """Book the time since the previous call. ``charging`` is the decision made then."""
        if connected and self.connected is False:
            # The car was just plugged in: it needs a full charge again.
            self.reset()
        if connected is not None:
            self.connected = connected
        if connected is False:
            charging = False
        if charging and finished:
            self.finished = True
        if charging:
            if self.last_tick is not None and now > self.last_tick:
                self.charged += min(now - self.last_tick, ROUND_MAX_STEP)
            self.last_charging = now
        elif self.last_charging is not None and now - self.last_charging >= ROUND_RESET_GAP:
            self.reset()
        self.last_tick = now

    def reset(self) -> None:
        self.charged = timedelta()
        self.last_charging = None
        self.finished = False

    def remaining(self, duration: timedelta) -> timedelta:
        if self.finished:
            return timedelta()
        left = duration - self.charged
        return left if left >= ROUND_MIN_REMAINING else timedelta()


def merge_ranges(slots: list[PriceSlot], extra: list[tuple[datetime, datetime]] | None = None) -> list[tuple[datetime, datetime]]:
    """Join touching or overlapping intervals into ranges, sorted by start."""
    intervals = sorted([(s.start, s.end) for s in slots] + list(extra or []))
    merged: list[tuple[datetime, datetime]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def needed_duration_from_soc(
    soc: float,
    target: float,
    battery_kwh: float,
    charger_kw: float,
    efficiency: float = 0.9,
) -> timedelta:
    """Charging time to go from ``soc`` to ``target`` percent."""
    if charger_kw <= 0 or battery_kwh <= 0 or efficiency <= 0:
        return timedelta()
    missing = max(0.0, min(target, 100.0) - max(soc, 0.0))
    hours = missing / 100.0 * battery_kwh / (charger_kw * efficiency)
    return timedelta(hours=hours)


class CarPlug(StrEnum):
    """Is the car with the charging-time sensor the one in the charger?"""

    YES = "yes"  # the car says it is plugged in
    ASSUMED = "assumed"  # the car's data is older than the plug-in, so it may well be
    NO = "no"  # the car says it is not plugged in, with data newer than the plug-in
    AWAY = "away"  # the car is not at home


def car_plug_state(
    home: bool | None,
    plug_on: bool | None,
    car_updated: datetime | None,
    plugged_at: datetime | None,
) -> CarPlug:
    """Decide whether the charger's car is this car.

    Car clouds often hand out cached data, so "not plugged in" only counts when the
    car reported it after the charger saw a car being plugged in.
    """
    if home is False:
        return CarPlug.AWAY
    if plug_on is True or plug_on is None:
        return CarPlug.YES if plug_on else CarPlug.ASSUMED
    if car_updated is not None and plugged_at is not None and car_updated > plugged_at:
        return CarPlug.NO
    return CarPlug.ASSUMED


def remaining_from_car(car_needed: timedelta, charged: timedelta, charged_at_reading: timedelta) -> timedelta:
    """The car's own estimate minus what was charged after the car reported it."""
    left = car_needed - max(charged - charged_at_reading, timedelta())
    return left if left >= ROUND_MIN_REMAINING else timedelta()


def car_hours_with_margin(car_needed: timedelta, margin_pct: float, step: timedelta = timedelta(minutes=15)) -> float:
    """The car's estimate plus a margin, rounded up to whole quarters, in hours."""
    padded = car_needed * (1 + margin_pct / 100.0)
    steps = -(-padded // step)  # ceiling division of timedeltas
    return steps * step.total_seconds() / 3600


def soc_duration(soc: float, limit: float, battery_kwh: float, power_kw: float) -> timedelta:
    """Time from ``soc`` to ``limit`` (both %) at ``power_kw`` into a ``battery_kwh`` pack.

    Losses are not counted here; the car's margin covers them.
    """
    if battery_kwh <= 0 or power_kw <= 0 or limit <= soc:
        return timedelta()
    return timedelta(hours=(limit - soc) / 100.0 * battery_kwh / power_kw)


@dataclass
class CarCandidate:
    """One configured car, as seen right now."""

    name: str
    plug: CarPlug
    power_kw: float | None = None
    # The car's own report is newer than the plug-in (not cached from before it).
    fresh: bool = False


# A measured charging power counts as this car's when it is this close to the car's
# usual power and clearly closer than to any other car's – and only when the cars' usual
# powers are far enough apart to tell them apart at all (2.9.0): a Kona drawing 9–10.3 kW
# and a Tesla at 11 kW are not, and a power reading between them is noise, not evidence.
POWER_MATCH_KW = 1.0
POWER_MATCH_GAP_KW = 0.5
POWER_MIN_SEPARATION_KW = 1.5
_NO_IDENTITY = {"", "none", "ingen", "unknown", "unavailable", "empty", "tom", "off"}
_GUEST_WORDS = ("gäst", "guest", "okänd", "unknown car")


def powers_separated(powers: list[float], min_kw: float = POWER_MIN_SEPARATION_KW) -> bool:
    """Whether the cars' usual charging powers are far enough apart to tell them apart."""
    ordered = sorted(p for p in powers if p)
    return len(ordered) >= 2 and min(b - a for a, b in zip(ordered, ordered[1:], strict=False)) >= min_kw


def pick_car(
    cars: list[CarCandidate],
    measured_kw: float | None = None,
    identity: str | None = None,
    guest: bool = False,
) -> tuple[int | None, str]:
    """Which configured car is in the charger: (index or None, reason).

    Strongest first:
    1. car_reported – a car itself reported "plugged in" after the plug-in.
    2. elimination – every other car is ruled out (it reported "not plugged in" after the
       plug-in, or is away) and no guest car is around: the remaining one it is.
    3. power – the measured power fits one car, only when the cars' usual powers are far
       enough apart (POWER_MIN_SEPARATION_KW). It never overrides a car's own report.
    4. identity – a "which car" sensor (for example a camera) names one car.
    5. car – an older "plugged in" from exactly one car.
    6. only – the only car not ruled out (not with a guest car around).
    With a guest car around and nothing better, nobody is picked (the fixed time applies).
    """
    ident = (identity or "").strip().casefold()
    guest = guest or any(w in ident for w in _GUEST_WORDS)
    possible = [i for i, car in enumerate(cars) if car.plug not in (CarPlug.NO, CarPlug.AWAY)]
    reported = [i for i in possible if cars[i].plug == CarPlug.YES and cars[i].fresh]
    if len(reported) == 1:
        return reported[0], "car_reported"
    # NO already means "reported after the plug-in" (see car_plug_state), so it is firm.
    if len(possible) == 1 and len(cars) > 1 and not guest:
        return possible[0], "elimination"
    if measured_kw is not None and measured_kw > 0 and len(possible) >= 2:
        if powers_separated([cars[i].power_kw for i in possible if cars[i].power_kw]):
            known = sorted((abs(cars[i].power_kw - measured_kw), i) for i in possible if cars[i].power_kw)
            if known[0][0] <= POWER_MATCH_KW and known[1][0] - known[0][0] >= POWER_MATCH_GAP_KW:
                return known[0][1], "power"
    if not possible:
        return None, "none"
    if ident and ident not in _NO_IDENTITY and not guest:
        named = [i for i in possible if cars[i].name and cars[i].name.strip().casefold() in ident]
        if len(named) == 1:
            return named[0], "identity"
    plugged = [i for i in possible if cars[i].plug == CarPlug.YES]
    if len(plugged) == 1:
        return plugged[0], "car"
    if len(possible) == 1 and not guest:
        return possible[0], "only"
    return None, "guest_possible" if guest else "ambiguous"


def pick_sync_car(active: str | None, cars: list[tuple[str, bool | None, bool]]) -> str | None:
    """Which car's charging time the "copy from the car" button may use.

    ``cars`` holds (name, at home, has a charging time). The car in the charger
    when one is identified, and only if it has a time; otherwise the only car at
    home with a time. Never a car that is away, and never a guess between two.
    """
    if active is not None:
        return active if any(name == active and has_time for name, _home, has_time in cars) else None
    at_home = [name for name, home, has_time in cars if home is not False and has_time]
    return at_home[0] if len(at_home) == 1 else None


# How much each reason for picking a car can be trusted. During one plug-in the
# pick only moves to a car with an equally strong or stronger reason, so a camera
# or a power reading near two cars' values cannot flip it back and forth.
PICK_RANK = {"car_reported": 6, "elimination": 5, "power": 4, "identity": 3, "car": 2, "only": 1}


def keep_session_car(
    previous: tuple[str, str] | None,
    picked: tuple[str | None, str],
    possible: set[str],
) -> tuple[str | None, str]:
    """(car name, reason) after weighing a new pick against this plug-in's earlier one."""
    if previous is None or previous[0] not in possible:
        return picked
    new_rank = PICK_RANK.get(picked[1], 0) if picked[0] is not None else 0
    if picked[0] == previous[0] or new_rank >= PICK_RANK.get(previous[1], 0):
        return picked
    return previous


def report_time(plug_changed: datetime | None, awake_seen: datetime | None) -> datetime | None:
    """When the car's plug report was last known to be current.

    Without a timestamp sensor: when the plug sensor last changed, or – later – when
    the car was seen awake (online), because an awake car reports its plug as it is.
    """
    if awake_seen is not None and (plug_changed is None or awake_seen > plug_changed):
        return awake_seen
    return plug_changed
