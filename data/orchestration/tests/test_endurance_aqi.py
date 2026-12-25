"""The US AQI of an hour: EPA's TAD, May 2024 (ADR-0058)."""

import numpy as np
import pytest

from lagom_orchestration.endurance.aqi import (
    CARBON_MONOXIDE_8H,
    NITROGEN_DIOXIDE_1H,
    OZONE_8H,
    PM2_5,
    PM10,
    SULPHUR_DIOXIDE_1H,
    pm_nowcast,
    sub_index,
    trailing_mean,
    truncate,
    ugm3_to_ppb,
    us_aqi,
)

NAN = np.nan


def index_of(pollutant, concentration: float) -> float:  # type: ignore[no-untyped-def]
    return float(sub_index(pollutant, concentration)[0])


# --------------------------------------------------------------------------- the table


def test_the_tads_worked_examples() -> None:
    # TAD, "Using the table and the equation": an 8-hour O3 of 0.07853333 ppm is truncated
    # to 0.078 and gives 125.5, rounded to 126; PM2.5 35.9 gives 102 and CO 8.4 gives 90.
    assert index_of(OZONE_8H, 0.07853333) == 126
    assert index_of(OZONE_8H, 0.078) == 126
    assert index_of(PM2_5, 35.9) == 102
    assert index_of(CARBON_MONOXIDE_8H, 8.4) == 90


# Table 6 of the TAD, typed from it: the last concentration of a category gives the
# category's top index, the next one the next category's first.
TABLE_6 = [
    (PM2_5, 0.0, 0), (PM2_5, 9.0, 50), (PM2_5, 9.1, 51), (PM2_5, 35.4, 100), (PM2_5, 35.5, 101),
    (PM2_5, 55.4, 150), (PM2_5, 55.5, 151), (PM2_5, 125.4, 200), (PM2_5, 125.5, 201),
    (PM2_5, 225.4, 300), (PM2_5, 225.5, 301), (PM2_5, 325.4, 500),
    (PM10, 0, 0), (PM10, 54, 50), (PM10, 55, 51), (PM10, 154, 100), (PM10, 155, 101),
    (PM10, 254, 150), (PM10, 255, 151), (PM10, 354, 200), (PM10, 355, 201), (PM10, 424, 300),
    (PM10, 425, 301), (PM10, 604, 500),
    (OZONE_8H, 0.000, 0), (OZONE_8H, 0.054, 50), (OZONE_8H, 0.055, 51), (OZONE_8H, 0.070, 100),
    (OZONE_8H, 0.071, 101), (OZONE_8H, 0.085, 150), (OZONE_8H, 0.086, 151),
    (OZONE_8H, 0.105, 200), (OZONE_8H, 0.106, 201), (OZONE_8H, 0.200, 300),
    (CARBON_MONOXIDE_8H, 0.0, 0), (CARBON_MONOXIDE_8H, 4.4, 50), (CARBON_MONOXIDE_8H, 4.5, 51),
    (CARBON_MONOXIDE_8H, 9.4, 100), (CARBON_MONOXIDE_8H, 9.5, 101),
    (CARBON_MONOXIDE_8H, 12.4, 150), (CARBON_MONOXIDE_8H, 12.5, 151),
    (CARBON_MONOXIDE_8H, 15.4, 200), (CARBON_MONOXIDE_8H, 15.5, 201),
    (CARBON_MONOXIDE_8H, 30.4, 300), (CARBON_MONOXIDE_8H, 30.5, 301),
    (CARBON_MONOXIDE_8H, 50.4, 500),
    (SULPHUR_DIOXIDE_1H, 0, 0), (SULPHUR_DIOXIDE_1H, 35, 50), (SULPHUR_DIOXIDE_1H, 36, 51),
    (SULPHUR_DIOXIDE_1H, 75, 100), (SULPHUR_DIOXIDE_1H, 76, 101),
    (SULPHUR_DIOXIDE_1H, 185, 150), (SULPHUR_DIOXIDE_1H, 186, 151),
    (SULPHUR_DIOXIDE_1H, 304, 200),
    (NITROGEN_DIOXIDE_1H, 0, 0), (NITROGEN_DIOXIDE_1H, 53, 50), (NITROGEN_DIOXIDE_1H, 54, 51),
    (NITROGEN_DIOXIDE_1H, 100, 100), (NITROGEN_DIOXIDE_1H, 101, 101),
    (NITROGEN_DIOXIDE_1H, 360, 150), (NITROGEN_DIOXIDE_1H, 361, 151),
    (NITROGEN_DIOXIDE_1H, 649, 200), (NITROGEN_DIOXIDE_1H, 650, 201),
    (NITROGEN_DIOXIDE_1H, 1249, 300), (NITROGEN_DIOXIDE_1H, 1250, 301),
    (NITROGEN_DIOXIDE_1H, 2049, 500),
]  # fmt: skip


@pytest.mark.parametrize(("pollutant", "concentration", "expected"), TABLE_6)
def test_the_breakpoints_of_table_6(pollutant, concentration: float, expected: int) -> None:  # type: ignore[no-untyped-def]
    value, lower_bound = sub_index(pollutant, concentration)

    assert float(value) == expected
    assert not lower_bound


def test_the_engines_table_is_table_6() -> None:
    # The lookup above cannot see a limit that is off by one step: it gives the right index at
    # the limit itself and a slightly wrong one inside the category. So the limits are compared.
    pollutants = (
        PM2_5,
        PM10,
        OZONE_8H,
        CARBON_MONOXIDE_8H,
        SULPHUR_DIOXIDE_1H,
        NITROGEN_DIOXIDE_1H,
    )
    limits = [
        (pollutant, concentration, index)
        for pollutant in pollutants
        for low, high, low_index, high_index in pollutant.bands
        for concentration, index in ((low, low_index), (high, high_index))
    ]

    assert limits == TABLE_6


def test_a_concentration_is_truncated_not_rounded_before_the_lookup() -> None:
    assert index_of(PM2_5, 35.49) == 100  # 35.4, not 35.5
    assert index_of(PM2_5, 35.79) == 101  # 35.7 gives 101.49; uncut it would give 102
    assert index_of(PM10, 54.9) == 50  # 54, not 55
    assert index_of(OZONE_8H, 0.0709) == 100  # 0.070, not 0.071
    assert index_of(CARBON_MONOXIDE_8H, 4.49) == 50
    assert index_of(NITROGEN_DIOXIDE_1H, 53.99) == 50


def test_truncation_is_not_fooled_by_floating_point() -> None:
    # 0.29 * 100 is 28.999999999999996 in floating point
    assert truncate(0.29, 2) == 0.29
    assert truncate(0.055, 3) == 0.055
    assert truncate(35.4, 1) == 35.4


def test_above_the_tables_that_end_the_sub_index_is_a_flagged_lower_bound() -> None:
    # 8-hour O3 above 0.200 ppm: TAD footnote 2, AQI 301 or more, from 1-hour O3.
    assert index_of(OZONE_8H, 0.2005) == 300  # truncated to 0.200: still in the table
    value, flag = sub_index(OZONE_8H, 0.201)
    assert (float(value), bool(flag)) == (301, True)
    value, flag = sub_index(OZONE_8H, 0.45)
    assert (float(value), bool(flag)) == (301, True)
    # 1-hour SO2 above 304 ppb: footnote 3, AQI 200 or more, from 24-hour SO2.
    value, flag = sub_index(SULPHUR_DIOXIDE_1H, 304.9)  # truncated to 304: still in the table
    assert (float(value), bool(flag)) == (200, False)
    value, flag = sub_index(SULPHUR_DIOXIDE_1H, 305)
    assert (float(value), bool(flag)) == (200, True)


def test_the_other_tables_carry_on_past_aqi_500_by_equation_1() -> None:
    # TAD footnote 4: above the concentration of 500, Equation 1 on the last category.
    assert index_of(PM2_5, 400.0) > 500
    assert index_of(PM2_5, 400.0) == pytest.approx(
        round((500 - 301) / (325.4 - 225.5) * (400.0 - 225.5) + 301)
    )


def test_a_missing_or_negative_concentration_has_no_sub_index() -> None:
    assert np.isnan(index_of(PM2_5, NAN))
    assert np.isnan(index_of(OZONE_8H, -0.001))


def test_units_follow_the_epa_convention_at_25_c() -> None:
    # ppb = ug/m3 x 24.45 / molar mass
    assert ugm3_to_ppb(48.0, "o3") == pytest.approx(24.45)
    assert ugm3_to_ppb(100.0, "no2") == pytest.approx(53.14, abs=0.01)
    assert ugm3_to_ppb(64.07, "so2") == pytest.approx(24.45)
    assert ugm3_to_ppb(1000.0, "co") / 1000 == pytest.approx(0.873, abs=0.001)  # ppm


# ----------------------------------------------------------------------------- NowCast


def test_nowcast_of_a_stable_series_is_about_the_12_hour_mean() -> None:
    series = np.array([[20.0, 20.5, 19.5, 20.0, 20.5, 19.5, 20.0, 20.5, 19.5, 20.0, 20.5, 19.5]])

    value = pm_nowcast(series)[0, -1]

    assert value == pytest.approx(series.mean(), rel=0.01)
    assert pm_nowcast(np.full((1, 12), 20.0))[0, -1] == pytest.approx(20.0)


def test_nowcast_of_a_rising_series_weighs_the_latest_hours_by_one_half() -> None:
    # Eleven clean hours and then 100: the range over the largest is 1, so the weight
    # (1 - 1) is raised to its floor, 0.5, and the NowCast is 100 / (1 + 0.5 + 0.25 + ...).
    series = np.array([[0.0] * 11 + [100.0]])

    assert pm_nowcast(series)[0, -1] == pytest.approx(100 / (2 - 2**-11))


def test_nowcast_with_two_valid_hours_by_hand() -> None:
    # Two valid hours, 20 an hour ago and 10 now: range 10 over 20 gives weight 0.5, so
    # (10 x 1 + 20 x 0.5) / (1 + 0.5) = 13.33.
    series = np.full((1, 12), NAN)
    series[0, -2:] = [20.0, 10.0]

    assert pm_nowcast(series)[0, -1] == pytest.approx(20 / 1.5)


def test_nowcast_weighs_by_the_smallest_over_the_largest_above_one_half() -> None:
    # 20 an hour ago and 16 now: range 4 over 20 gives weight 0.8, above the floor of 0.5, so
    # (16 x 1 + 20 x 0.8) / (1 + 0.8) = 17.78. At the floor it would be 17.33.
    series = np.full((1, 12), NAN)
    series[0, -2:] = [20.0, 16.0]

    assert pm_nowcast(series)[0, -1] == pytest.approx(32 / 1.8)


def test_nowcast_does_not_see_the_hour_before_its_twelve() -> None:
    series = np.array([[500.0] + [20.0] * 12])

    assert pm_nowcast(series)[0, -1] == pytest.approx(20.0)


def test_nowcast_needs_two_of_the_last_three_hours() -> None:
    steady = np.full((1, 12), 30.0)
    one_missing = steady.copy()
    one_missing[0, -1] = NAN  # the current hour: 2 of 3 are still valid
    two_missing = steady.copy()
    two_missing[0, -2:] = NAN
    old_missing = steady.copy()
    old_missing[0, :9] = NAN  # the last three are valid, the older nine are left out

    assert pm_nowcast(one_missing)[0, -1] == pytest.approx(30.0)
    assert np.isnan(pm_nowcast(two_missing)[0, -1])
    assert pm_nowcast(old_missing)[0, -1] == pytest.approx(30.0)


def test_nowcast_of_clean_air_is_zero_and_the_start_of_a_series_is_not_judged() -> None:
    series = np.zeros((1, 14))

    result = pm_nowcast(series)[0]

    assert np.isnan(result[0])  # one hour is not 2 of 3
    assert result[1:].tolist() == [0.0] * 13


def test_a_trailing_mean_needs_every_hour_of_the_window() -> None:
    series = np.array([[1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, NAN, 11.0, 12.0]])

    result = trailing_mean(series, 8)[0]

    assert np.isnan(result[:7]).all()
    assert result[7] == pytest.approx(4.5)  # hours 0 to 7
    assert result[8] == pytest.approx(5.5)
    assert np.isnan(result[9:]).all()  # the missing hour 9 spoils the windows to hour 16


# --------------------------------------------------------------------------- the AQI


def hourly(count: int, start: str = "2026-12-02T00:00") -> np.ndarray:
    return np.datetime64(start, "s") + np.arange(count) * np.timedelta64(1, "h")


def aqi_of(count: int = 24, **concentrations: float | np.ndarray):  # type: ignore[no-untyped-def]
    """One city's hourly series; a pollutant is a number (constant) or an array of hours."""
    values = {"pm2_5": 5.0, "pm10": 10.0, "ozone": 60.0, "no2": 15.0, "so2": 5.0, "co": 200.0}
    values.update(concentrations)
    columns = [np.broadcast_to(np.asarray(v, dtype=float), count) for v in values.values()]
    return us_aqi(np.full(count, "madrid"), hourly(count), *columns)


def test_a_clean_series_is_good_once_every_window_is_complete() -> None:
    result = aqi_of(24)

    # The 8-hour O3 and CO windows are complete from the eighth hour.
    assert np.isnan(result.values[:7]).all()
    assert (result.pollutant[:7] == "").all()
    assert (result.values[7:] <= 50).all()
    assert not result.lower_bound.any()


def test_ozone_is_the_8_hour_mean_in_ppm_and_names_the_pollutant() -> None:
    ozone_ugm3 = 0.078 * 1000 * 48.0 / 24.45  # 0.078 ppm

    result = aqi_of(24, ozone=ozone_ugm3)

    assert result.values[7:].tolist() == [126.0] * 17
    assert (result.pollutant[7:] == "o3").all()


def test_a_midday_ozone_peak_is_averaged_over_eight_hours() -> None:
    ozone = np.full(24, 40.0)
    ozone[12] = 300.0  # one hour at 0.153 ppm: an hourly rule would say 'unhealthy'

    result = aqi_of(24, ozone=ozone)

    # (7 x 40 + 300) / 8 = 72.5 ug/m3 = 0.0369 ppm: 'good'
    assert result.values[12] <= 50
    assert result.values[19] <= 50


def test_pm_is_the_nowcast() -> None:
    result = aqi_of(24, pm2_5=60.0)  # 60.0 ug/m3 steady: Unhealthy, 151 + 49/69.9 x 4.5

    assert result.values[7:].tolist() == [154.0] * 17
    assert (result.pollutant[7:] == "pm2_5").all()


def test_the_largest_sub_index_decides_and_names_the_pollutant() -> None:
    # NO2 of 1,000 ug/m3 is 532 ppb: Unhealthy (361-649), 151 + 49/288 x 171 = 180.
    result = aqi_of(24, no2=1000.0, pm2_5=40.0)

    assert result.values[10] == 180.0
    assert result.pollutant[10] == "no2"


def test_a_missing_pollutant_makes_the_hour_not_judged_not_the_max_of_the_rest() -> None:
    no2 = np.full(24, 15.0)
    no2[12] = NAN

    result = aqi_of(24, pm2_5=300.0, no2=no2)

    assert np.isnan(result.values[12])  # PM2.5 alone would be a very high AQI
    assert result.values[11] > 300 and result.values[13] > 300


def test_a_missing_hour_breaks_the_windows_it_belongs_to() -> None:
    count = 24
    keep = np.arange(count) != 12  # no row for hour 12
    rows = int(keep.sum())

    def full(value: float) -> np.ndarray:
        return np.full(rows, value)

    result = us_aqi(
        np.full(rows, "x"), hourly(count)[keep], full(5.0), full(10.0), full(60.0),
        full(15.0), full(5.0), full(200.0),
    )  # fmt: skip

    by_hour = dict(zip(np.flatnonzero(keep).tolist(), result.values.tolist(), strict=True))
    assert all(np.isfinite(by_hour[h]) for h in range(7, 12))  # complete windows before it
    # the 8-hour windows of hours 13 to 19 each contain the missing hour 12
    assert all(np.isnan(by_hour[h]) for h in range(13, 20))
    assert all(np.isfinite(by_hour[h]) for h in range(20, 24))


def test_the_rows_may_come_in_any_order_and_cities_are_independent() -> None:
    count = 20
    rng = np.random.default_rng(1)
    cities = np.repeat(["a", "b"], count)
    when = np.tile(hourly(count), 2)
    columns = [
        rng.uniform(lo, hi, 2 * count)
        for lo, hi in ((5, 80), (5, 150), (20, 200), (5, 80), (1, 60), (100, 900))
    ]
    in_order = us_aqi(cities, when, *columns)  # fmt: skip

    shuffle = rng.permutation(2 * count)
    shuffled = us_aqi(cities[shuffle], when[shuffle], *[c[shuffle] for c in columns])
    alone = us_aqi(cities[:count], when[:count], *[c[:count] for c in columns])

    inverse = np.argsort(shuffle)
    assert np.array_equal(shuffled.values[inverse], in_order.values, equal_nan=True)
    assert np.array_equal(in_order.values[:count], alone.values, equal_nan=True)


def test_ozone_above_its_8_hour_table_is_flagged_not_invented() -> None:
    ozone_ugm3 = 0.25 * 1000 * 48.0 / 24.45  # 0.25 ppm

    result = aqi_of(24, ozone=ozone_ugm3)

    assert result.values[7:].tolist() == [301.0] * 17
    assert result.lower_bound[7:].all()
    assert (result.pollutant[7:] == "o3").all()


def test_sulphur_dioxide_above_its_1_hour_table_is_flagged() -> None:
    so2_ugm3 = 400 * 64.07 / 24.45  # 400 ppb

    result = aqi_of(24, so2=so2_ugm3)

    assert result.values[7] == 200.0
    assert result.lower_bound[7]


def test_a_repeated_hour_or_an_hour_off_the_hour_is_an_error() -> None:
    ones = np.ones(2)
    same = np.array(["2026-12-02T00:00", "2026-12-02T00:00"], dtype="datetime64[s]")
    half = np.array(["2026-12-02T00:00", "2026-12-02T01:30"], dtype="datetime64[s]")

    with pytest.raises(ValueError, match="more than once"):
        us_aqi(np.array(["x", "x"]), same, ones, ones, ones, ones, ones, ones)
    with pytest.raises(ValueError, match="on the hour"):
        us_aqi(np.array(["x", "x"]), half, ones, ones, ones, ones, ones, ones)
