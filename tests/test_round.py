"""The charging time is per round: charged time is booked and not planned again."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from simple_charge.planner import (
    ROUND_MAX_STEP,
    ROUND_RESET_GAP,
    ChargeRound,
    PlanInput,
    PriceSlot,
    make_plan,
)

TZ = ZoneInfo("Europe/Stockholm")
Q = timedelta(minutes=15)
START = datetime(2026, 11, 5, 20, 0, tzinfo=TZ)
# Real SE3 quarter prices (öre/kWh) for the night 5-6 Nov 2026, 20:00-08:00.
NIGHT = [
    144,
    138,
    134,
    107,
    101,
    98,
    101,
    98,
    89,
    91,
    87,
    95,
    88,
    83,
    82,
    82,
    83,
    79,
    77,
    76,
    81,
    78,
    78,
    78,
    76,
    76,
    57,
    68,
    74,
    73,
    91,
    100,
    114,
    110,
    118,
    124,
    83,
    100,
    119,
    124,
    170,
    225,
    240,
    246,
    246,
    290,
    306,
    315,
]


def night_prices() -> list[PriceSlot]:
    prices = [PriceSlot(START + i * Q, START + (i + 1) * Q, p) for i, p in enumerate(NIGHT)]
    # Rest of the known day: expensive.
    for i in range(len(NIGHT), len(NIGHT) + 64):
        prices.append(PriceSlot(START + i * Q, START + (i + 1) * Q, 250))
    return prices


def simulate(duration: timedelta, use_round: bool, minutes: int = 12 * 60) -> list[datetime]:
    """Run the planner every minute like the coordinator; return the minutes that charged."""
    prices = night_prices()
    rnd = ChargeRound()
    charging = False
    charged: list[datetime] = []
    for m in range(minutes):
        now = START + timedelta(minutes=m)
        rnd.advance(now, charging)
        needed = rnd.remaining(duration) if use_round else duration
        plan = make_plan(PlanInput(now=now, prices=prices, duration=needed, max_price=85, currently_charging=charging))
        charging = plan.charge_now
        if charging:
            charged.append(now)
    return charged


def test_round_charges_exactly_the_first_plan():
    charged = simulate(timedelta(hours=2), use_round=True)
    assert len(charged) == 120
    quarters = sorted({c.replace(minute=c.minute // 15 * 15) for c in charged})
    assert [q.strftime("%H:%M") for q in quarters] == ["00:30", "00:45", "02:00", "02:15", "02:30", "02:45", "03:00", "03:15"]


def test_without_round_the_plan_slides():
    # The behaviour before 2.3.0, kept as a regression marker: far more than 2 h.
    assert len(simulate(timedelta(hours=2), use_round=False)) > 150


def test_round_resets_after_a_long_pause():
    rnd = ChargeRound()
    t = START
    rnd.advance(t, False)
    for _ in range(30):
        t += timedelta(minutes=1)
        rnd.advance(t, True)
    assert rnd.charged == timedelta(minutes=30)
    assert rnd.remaining(timedelta(hours=2)) == timedelta(minutes=90)
    rnd.advance(t + ROUND_RESET_GAP - timedelta(minutes=1), False)
    assert rnd.charged == timedelta(minutes=30)
    rnd.advance(t + ROUND_RESET_GAP, False)
    assert rnd.charged == timedelta()
    assert rnd.remaining(timedelta(hours=2)) == timedelta(hours=2)


def test_one_step_is_capped_after_a_restart():
    rnd = ChargeRound(last_tick=START)
    rnd.advance(START + timedelta(hours=3), True)
    assert rnd.charged == ROUND_MAX_STEP


def test_done_round_needs_nothing_more():
    rnd = ChargeRound(charged=timedelta(hours=2) - timedelta(seconds=20))
    assert rnd.remaining(timedelta(hours=2)) == timedelta()


def test_nothing_is_booked_without_a_car():
    # Seen live 15 Nov 2026: the cheap night slots "charged" an empty outlet and the
    # round was used up before the car was plugged in at 08:26.
    rnd = ChargeRound()
    t = START
    rnd.advance(t, False, connected=False)
    for _ in range(120):
        t += timedelta(minutes=1)
        rnd.advance(t, True, connected=False)
    assert rnd.charged == timedelta()
    assert rnd.remaining(timedelta(hours=2)) == timedelta(hours=2)


def test_plugging_in_starts_a_new_round():
    rnd = ChargeRound()
    t = START
    rnd.advance(t, False, connected=True)
    for _ in range(120):
        t += timedelta(minutes=1)
        rnd.advance(t, True, connected=True)
    assert rnd.remaining(timedelta(hours=2)) == timedelta()
    rnd.advance(t + timedelta(minutes=1), False, connected=False)  # drives away
    assert rnd.remaining(timedelta(hours=2)) == timedelta()
    rnd.advance(t + timedelta(minutes=30), False, connected=True)  # back again
    assert rnd.remaining(timedelta(hours=2)) == timedelta(hours=2)


def test_unknown_status_changes_nothing():
    rnd = ChargeRound()
    t = START
    rnd.advance(t, False, connected=True)
    for _ in range(30):
        t += timedelta(minutes=1)
        rnd.advance(t, True, connected=True)
    # The charger goes offline for a while (None), then answers "connected" again.
    rnd.advance(t + timedelta(minutes=1), False, connected=None)
    rnd.advance(t + timedelta(minutes=2), False, connected=True)
    assert rnd.charged == timedelta(minutes=30)


def test_full_car_ends_the_round_until_plugged_in_again():
    rnd = ChargeRound()
    t = START
    rnd.advance(t, False, connected=True)
    rnd.advance(t + timedelta(minutes=1), True, connected=True)
    rnd.advance(t + timedelta(minutes=2), True, connected=True, finished=True)
    assert rnd.remaining(timedelta(hours=2)) == timedelta()
    # A stale "finished" while not charging does not end a round.
    other = ChargeRound()
    other.advance(t, False, connected=True, finished=True)
    assert other.remaining(timedelta(hours=2)) == timedelta(hours=2)
    rnd.advance(t + timedelta(minutes=3), False, connected=False)
    rnd.advance(t + timedelta(minutes=4), False, connected=True)
    assert rnd.remaining(timedelta(hours=2)) == timedelta(hours=2)


def test_started_round_is_finished_on_known_prices():
    # Seen live 10 Dec 2026: after the first quarters had charged, forecast quarters
    # two days ahead pushed out the rest of the round, and the car got 30 min of 2.75 h.
    prices = night_prices()
    forecast = [PriceSlot(START + timedelta(days=2) + i * Q, START + timedelta(days=2) + (i + 1) * Q, 40, True) for i in range(8)]
    rnd = ChargeRound()
    charging = False
    charged = 0
    for m in range(12 * 60):
        now = START + timedelta(minutes=m)
        rnd.advance(now, charging, connected=True)
        left = rnd.remaining(timedelta(hours=2))
        started = rnd.charged > timedelta() and left > timedelta()
        # The forecast arrives once charging has begun.
        fc = forecast if rnd.charged > timedelta() else []
        plan = make_plan(
            PlanInput(
                now=now,
                prices=prices,
                duration=left,
                forecast=fc,
                max_price=85,
                currently_charging=charging,
                round_started=started,
            )
        )
        charging = plan.charge_now
        charged += charging
    assert charged == 120


def test_forecast_still_counts_before_a_round_starts():
    prices = night_prices()
    forecast = [
        PriceSlot(START + timedelta(hours=30) + i * Q, START + timedelta(hours=30) + (i + 1) * Q, 10, True) for i in range(8)
    ]
    plan = make_plan(PlanInput(now=START, prices=prices, duration=timedelta(hours=2), forecast=forecast, max_price=85))
    assert plan.slots == [] and len(plan.waiting_for) == 8
