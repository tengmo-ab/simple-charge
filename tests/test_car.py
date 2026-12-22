"""The car's own charging time: which car is plugged in, and what is left."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from simple_charge.planner import (
    CarCandidate,
    CarPlug,
    ChargeRound,
    car_hours_with_margin,
    car_plug_state,
    keep_session_car,
    pick_car,
    pick_sync_car,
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


# -- several cars -------------------------------------------------------------

from simple_charge.planner import soc_duration  # noqa: E402

KONA = "Kona"
TESLA = "Tesla"


def _cars(kona: CarPlug, tesla: CarPlug) -> list[CarCandidate]:
    return [CarCandidate(KONA, kona, 9.2), CarCandidate(TESLA, tesla, 11.0)]


def test_soc_duration() -> None:
    assert soc_duration(74, 80, 75, 11) == timedelta(hours=0.06 * 75 / 11)
    assert soc_duration(85, 80, 75, 11) == timedelta()
    assert soc_duration(50, 80, 0, 11) == timedelta()


def test_pick_by_power_beats_everything() -> None:
    cars = _cars(CarPlug.YES, CarPlug.ASSUMED)
    assert pick_car(cars, measured_kw=10.9, identity=KONA) == (1, "power")
    assert pick_car(cars, measured_kw=9.1) == (0, "power")


def test_power_far_from_both_is_ignored() -> None:
    cars = _cars(CarPlug.ASSUMED, CarPlug.YES)
    assert pick_car(cars, measured_kw=3.7) == (1, "car")


def test_power_never_picks_a_car_that_is_away() -> None:
    cars = _cars(CarPlug.ASSUMED, CarPlug.AWAY)
    assert pick_car(cars, measured_kw=11.0) == (0, "elimination")


def test_power_never_overrides_a_car_saying_not_plugged_in() -> None:
    assert pick_car(_cars(CarPlug.ASSUMED, CarPlug.NO), measured_kw=11.0) == (0, "elimination")


def test_pick_by_identity() -> None:
    cars = _cars(CarPlug.ASSUMED, CarPlug.ASSUMED)
    assert pick_car(cars, identity="Tesla") == (1, "identity")
    assert pick_car(cars, identity="Ingen") == (None, "ambiguous")
    assert pick_car(cars, identity="Gästbil") == (None, "guest_possible")


def test_pick_by_plug_sensor_and_exclusion() -> None:
    assert pick_car(_cars(CarPlug.ASSUMED, CarPlug.YES)) == (1, "car")
    assert pick_car(_cars(CarPlug.NO, CarPlug.ASSUMED)) == (1, "elimination")
    assert pick_car(_cars(CarPlug.NO, CarPlug.AWAY)) == (None, "none")
    assert pick_car(_cars(CarPlug.YES, CarPlug.YES)) == (None, "ambiguous")


def test_single_car_behaves_as_before() -> None:
    assert pick_car([CarCandidate(KONA, CarPlug.ASSUMED)]) == (0, "only")
    assert pick_car([CarCandidate(KONA, CarPlug.NO)]) == (None, "none")


def test_sync_uses_only_the_car_in_the_charger():
    # Seen live 16 Dec 2026: the Tesla was in the charger but asleep (no battery
    # level yet), and the button copied the Kona's time while the Kona was at work.
    cars = [("Kona", False, True), ("Tesla", True, False)]
    assert pick_sync_car("Tesla", cars) is None
    assert pick_sync_car("Tesla", [("Kona", False, True), ("Tesla", True, True)]) == "Tesla"


def test_sync_without_identified_car_needs_exactly_one_candidate():
    assert pick_sync_car(None, [("Kona", False, True), ("Tesla", True, True)]) == "Tesla"
    assert pick_sync_car(None, [("Kona", True, True), ("Tesla", True, True)]) is None
    assert pick_sync_car(None, [("Kona", None, True)]) == "Kona"
    assert pick_sync_car(None, [("Kona", False, True)]) is None


def test_fresh_own_report_beats_camera_and_unclear_power():
    # Seen live 21-22 Dec 2026: the Kona drew 10.3 kW (between its 9.2 and the
    # Tesla's 11.0), the camera said Tesla, and the Kona itself had reported
    # "plugged in" after the plug-in. The Kona must win.
    cars = [
        CarCandidate("Kona", CarPlug.YES, 9.2, fresh=True),
        CarCandidate("Tesla", CarPlug.ASSUMED, 11.0, fresh=False),
    ]
    assert pick_car(cars, 10.3, "Tesla") == (0, "car_reported")


def test_stale_plugged_in_does_not_beat_the_camera():
    cars = [
        CarCandidate("Kona", CarPlug.YES, 9.2, fresh=False),
        CarCandidate("Tesla", CarPlug.ASSUMED, 11.0, fresh=False),
    ]
    assert pick_car(cars, None, "Tesla") == (1, "identity")


def test_pick_does_not_flip_to_weaker_evidence_during_a_plug_in():
    assert keep_session_car(("Kona", "power"), ("Tesla", "identity"), {"Kona", "Tesla"}) == ("Kona", "power")
    assert keep_session_car(("Kona", "identity"), (None, "ambiguous"), {"Kona", "Tesla"}) == ("Kona", "identity")
    # Stronger evidence may move it, and a car that is ruled out is let go.
    assert keep_session_car(("Tesla", "identity"), ("Kona", "car_reported"), {"Kona", "Tesla"}) == ("Kona", "car_reported")
    assert keep_session_car(("Tesla", "power"), ("Kona", "elimination"), {"Kona"}) == ("Kona", "elimination")
    assert keep_session_car(None, ("Tesla", "identity"), {"Tesla"}) == ("Tesla", "identity")


def test_report_time_counts_an_awake_car() -> None:
    from simple_charge.planner import report_time

    changed = PLUG_IN - timedelta(days=2)  # the cable sensor said "off" two days ago
    awake = PLUG_IN + timedelta(minutes=2)  # the car woke up after the plug-in and still said "off"
    assert report_time(changed, awake) == awake
    assert car_plug_state(True, False, report_time(changed, awake), PLUG_IN) == CarPlug.NO
    assert car_plug_state(True, False, report_time(changed, None), PLUG_IN) == CarPlug.ASSUMED  # asleep: unknown
    assert report_time(None, None) is None


def test_tesla_saying_not_plugged_in_means_the_kona():
    # Seen live 21-22 Dec 2026: the Tesla woke at 21:19 and said "not plugged in",
    # the Kona's cloud data was old, it drew 10.3 kW and the camera said Tesla.
    # With no guest car around the Kona is the only car left.
    cars = [
        CarCandidate("Kona", CarPlug.ASSUMED, 9.7, fresh=False),
        CarCandidate("Tesla", CarPlug.NO, 11.0, fresh=True),
    ]
    assert pick_car(cars, 10.3, "Tesla") == (0, "elimination")


def test_a_guest_car_weakens_elimination():
    cars = [
        CarCandidate("Kona", CarPlug.ASSUMED, 9.7, fresh=False),
        CarCandidate("Tesla", CarPlug.NO, 11.0, fresh=True),
    ]
    assert pick_car(cars, 10.3, guest=True) == (None, "guest_possible")
    assert pick_car(cars, None, "Gästbil") == (None, "guest_possible")
    # The car's own report still counts with a guest around.
    cars[0] = CarCandidate("Kona", CarPlug.YES, 9.7, fresh=True)
    assert pick_car(cars, None, guest=True) == (0, "car_reported")


def test_power_is_ignored_when_the_cars_draw_about_the_same():
    cars = [CarCandidate("Kona", CarPlug.ASSUMED, 9.7), CarCandidate("Tesla", CarPlug.ASSUMED, 11.0)]
    assert pick_car(cars, 10.9) == (None, "ambiguous")
    assert pick_car(cars, 10.9, "Tesla") == (1, "identity")
    cars = [CarCandidate("Kona", CarPlug.ASSUMED, 7.4), CarCandidate("Tesla", CarPlug.ASSUMED, 11.0)]
    assert pick_car(cars, 10.9) == (1, "power")


def test_powers_separated():
    from simple_charge.planner import powers_separated

    assert powers_separated([9.2, 11.0])
    assert not powers_separated([9.7, 11.0])
    assert not powers_separated([11.0])
