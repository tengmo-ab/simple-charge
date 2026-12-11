"""The car's own charging time: which car is plugged in, and what is left."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from simple_charge.planner import (
    CarPlug,
    ChargeRound,
    car_hours_with_margin,
    car_plug_state,
    remaining_from_car,
)

TZ = ZoneInfo("Europe/Stockholm")
PLUG_IN = datetime(2026, 12, 11, 17, 30, tzinfo=TZ)


def test_car_says_plugged_in():
    assert car_plug_state(True, True, PLUG_IN - timedelta(days=1), PLUG_IN) is CarPlug.YES


def test_cached_not_plugged_is_only_assumed():
    # Seen live 11 Dec 2026: the Kona was plugged in, but its cloud data was from the
    # day before and still said "not plugged in".
    assert car_plug_state(True, False, PLUG_IN - timedelta(hours=20), PLUG_IN) is CarPlug.ASSUMED


def test_fresh_not_plugged_means_another_car():
    assert car_plug_state(True, False, PLUG_IN + timedelta(minutes=2), PLUG_IN) is CarPlug.NO


def test_car_away_is_never_the_one_in_the_charger():
    assert car_plug_state(False, True, PLUG_IN, PLUG_IN) is CarPlug.AWAY


def test_unknown_location_and_plug_are_assumed():
    assert car_plug_state(None, None, None, None) is CarPlug.ASSUMED


def test_margin_rounds_up_to_quarters():
    assert car_hours_with_margin(timedelta(minutes=145), 15) == 3.0  # 166.75 min -> 12 quarters
    assert car_hours_with_margin(timedelta(minutes=120), 0) == 2.0
    assert car_hours_with_margin(timedelta(), 15) == 0


def test_remaining_counts_only_charging_after_the_reading():
    needed = timedelta(minutes=150)
    assert remaining_from_car(needed, timedelta(minutes=40), timedelta(minutes=40)) == needed
    assert remaining_from_car(needed, timedelta(minutes=70), timedelta(minutes=40)) == timedelta(minutes=120)
    assert remaining_from_car(needed, timedelta(hours=5), timedelta()) == timedelta()


def test_stale_car_time_does_not_slide_the_plan():
    # The car's estimate does not change while it charges (cached cloud data). The
    # booked time must still count it down, or the plan slides like before 2.3.0.
    rnd = ChargeRound()
    t = PLUG_IN
    rnd.advance(t, False, connected=True)
    reading_at = rnd.charged
    for _ in range(150):
        t += timedelta(minutes=1)
        rnd.advance(t, True, connected=True)
    assert remaining_from_car(timedelta(minutes=150), rnd.charged, reading_at) == timedelta()
