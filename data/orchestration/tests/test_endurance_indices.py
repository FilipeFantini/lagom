"""The endurance indices: the sun's angle, WBGT and the wind chill (ADR-0058)."""

from typing import Any

import numpy as np
import pytest
from pythermalcomfort.models import wind_chill_temperature
from thermofeel import calculate_wbt

from lagom_orchestration.endurance import indices
from lagom_orchestration.endurance.indices import cos_zenith, wbgt, wind_chill_c


def at(*stamps: str) -> np.ndarray:
    return np.array(stamps, dtype="datetime64[s]")


# ------------------------------------------------------------------------------- sun


def test_the_sun_is_overhead_at_the_equator_at_noon_on_the_equinox() -> None:
    # 2026-03-20 12:00 UTC at 0 N 0 E: the declination is about 0 (the equinox was at
    # 14:46 UTC) and the equation of time a few minutes, so the sun is a few tenths of a
    # degree from the zenith.
    value = cos_zenith(0.0, 0.0, at("2026-03-20T12:00"))

    assert value == pytest.approx(1.0, abs=0.002)


def test_the_solstice_sun_at_the_equator_is_at_the_obliquity_from_the_zenith() -> None:
    # By hand: at solar noon the zenith angle is |latitude - declination|, and the
    # declination at the December solstice is -23.44 degrees: cos(23.44 deg) = 0.9175.
    # At 12:00 UTC on 0 E the equation of time (+2 minutes) moves the sun by half a degree
    # of hour angle, which costs 0.00004 in the cosine.
    value = cos_zenith(0.0, 0.0, at("2026-12-21T12:00"))

    assert value == pytest.approx(np.cos(np.radians(23.44)), abs=0.002)


def test_the_midsummer_sun_over_madrid_at_solar_noon() -> None:
    # By hand: solar noon is 12:00 UTC, plus 4 minutes for each of 3.70 degrees west
    # (14.8), plus 1.8 for the equation of time on 21 June (about -1.8 minutes): 12:16.6.
    # The zenith angle is then 40.4165 - 23.44 = 16.98 degrees, whose cosine is 0.9564.
    value = cos_zenith(40.4165, -3.70256, at("2026-06-21T12:17"))

    assert value == pytest.approx(0.9564, abs=0.002)


def test_the_sun_is_below_the_horizon_at_night_and_in_the_polar_night() -> None:
    values = cos_zenith(
        [0.0, 69.65, 40.4165],
        [0.0, 18.96, -3.70256],
        # midnight in Greenwich; Tromso at noon in December (the polar night); Madrid
        # before dawn
        at("2026-12-21T00:00", "2026-12-21T12:00", "2026-06-21T02:00"),
    )

    assert (values <= 0).all()
    assert values[0] == pytest.approx(-np.cos(np.radians(23.44)), abs=0.002)
    # and the same instant on the other side of the Earth is day
    assert cos_zenith(0.0, 180.0, at("2026-12-21T00:00"))[0] > 0.9


def test_the_midnight_sun_over_tromso_is_a_few_degrees_above_the_horizon() -> None:
    # Lower culmination at 21 June: the elevation is latitude + declination - 90 =
    # 69.65 + 23.44 - 90 = 3.09 degrees, and the cosine of the zenith its sine, 0.054.
    # Solar midnight in Tromso (18.96 E) is at 22:44 UTC the day before.
    value = cos_zenith(69.65, 18.96, at("2026-06-20T22:44"))

    assert value == pytest.approx(np.sin(np.radians(3.09)), abs=0.004)


def test_the_year_boundary_and_a_leap_year_do_not_jump() -> None:
    new_year = cos_zenith(
        40.0,
        0.0,
        at("2024-12-31T12:00", "2025-01-01T12:00", "2024-02-29T12:00", "2024-03-01T12:00"),
    )

    assert abs(new_year[0] - new_year[1]) < 0.005
    assert abs(new_year[2] - new_year[3]) < 0.005


def test_the_sun_broadcasts_over_arrays_and_scalars() -> None:
    hours = np.datetime64("2026-06-21T00:00") + np.arange(24) * np.timedelta64(1, "h")

    values = cos_zenith(40.0, 0.0, hours)

    assert values.shape == (24,)
    assert values.argmax() in (12, 13)
    assert (values > 0).sum() == 15  # about 14 h 50 min of daylight at 40 N at the solstice


# ------------------------------------------------------------------------------- WBGT


def one(
    temperature_c: float = 30.0,
    relative_humidity_pct: float = 50.0,
    surface_pressure_hpa: float = 1000.0,
    wind_speed_kmh: float = 10.0,
    shortwave_radiation_wm2: float = 600.0,
    direct_radiation_wm2: float = 400.0,
    latitude: float = 40.0,
    longitude: float = 0.0,
    valid_at: str = "2026-06-21T12:00",
) -> float:
    result = wbgt(
        [temperature_c],
        [relative_humidity_pct],
        [surface_pressure_hpa],
        [wind_speed_kmh],
        [shortwave_radiation_wm2],
        [direct_radiation_wm2],
        [latitude],
        [longitude],
        at(valid_at),
    )
    return float(result.values[0])


def test_more_radiation_gives_a_higher_wbgt() -> None:
    values = [one(shortwave_radiation_wm2=s, direct_radiation_wm2=0.7 * s) for s in (0, 200, 600)]

    assert values == sorted(values)
    assert values[2] - values[0] > 3  # sun on a globe is worth degrees, not tenths


def test_more_humidity_gives_a_higher_wbgt() -> None:
    values = [one(relative_humidity_pct=h) for h in (20, 50, 80)]

    assert values == sorted(values)
    assert values[2] - values[0] > 3


def test_more_wind_gives_a_lower_wbgt_in_the_sun() -> None:
    values = [one(wind_speed_kmh=w) for w in (3, 10, 30)]

    assert values == sorted(values, reverse=True)


@pytest.mark.parametrize(
    ("temperature_c", "humidity"), [(15, 50), (25, 80), (30, 40), (5, 90), (-10, 60)]
)
def test_at_night_wbgt_is_close_to_the_shade_combination(
    temperature_c: float, humidity: float
) -> None:
    # With no sun the globe is at the air's temperature and the natural wet bulb near the
    # psychrometric one, so WBGT is about 0.7 Tw + 0.3 T. thermofeel's own natural wet bulb
    # solver is internal to its liljegren module, so the psychrometric wet bulb of its public
    # `calculate_wbt` (Stull's approximation, itself off by a fraction of a degree) stands in:
    # the tolerance is 1.0 degree.
    value = one(
        temperature_c=temperature_c,
        relative_humidity_pct=humidity,
        shortwave_radiation_wm2=0,
        direct_radiation_wm2=0,
        valid_at="2026-06-21T23:00",
    )
    wet_bulb = float(calculate_wbt(np.array([temperature_c + 273.15]), np.array([humidity]))[0])

    assert value == pytest.approx(0.7 * (wet_bulb - 273.15) + 0.3 * temperature_c, abs=1.0)


def test_a_row_gives_the_same_wbgt_alone_and_in_a_batch() -> None:
    sw = np.array([0.0, 150.0, 800.0])
    both = wbgt(
        [20, 28, 36], [60, 40, 70], [1000] * 3, [5, 12, 3], sw, 0.6 * sw, [40] * 3, [0] * 3,
        at("2026-06-21T03:00", "2026-06-21T09:00", "2026-06-21T12:00"),
    )  # fmt: skip

    alone = [
        one(20, 60, 1000, 5, 0, 0, valid_at="2026-06-21T03:00"),
        one(28, 40, 1000, 12, 150, 90, valid_at="2026-06-21T09:00"),
        one(36, 70, 1000, 3, 800, 480, valid_at="2026-06-21T12:00"),
    ]
    assert both.values.tolist() == pytest.approx(alone)


@pytest.mark.parametrize("position", range(8))
def test_a_missing_input_gives_nan_and_is_not_counted_as_non_convergence(position: int) -> None:
    inputs: list[Any] = [[30.0], [50.0], [1000.0], [10.0], [600.0], [400.0], [40.0], [0.0]]
    inputs[position] = [np.nan]

    result = wbgt(*inputs, at("2026-06-21T12:00"))

    assert np.isnan(result.values[0])
    assert result.not_converged == 0


def test_a_negative_radiation_is_not_judged() -> None:
    assert np.isnan(one(shortwave_radiation_wm2=-1.0))
    assert np.isnan(one(direct_radiation_wm2=-1.0))


def test_a_batch_with_a_missing_row_still_computes_the_others() -> None:
    result = wbgt(
        [30.0, np.nan], [50.0, 50.0], [1000.0] * 2, [10.0] * 2, [600.0] * 2, [400.0] * 2,
        [40.0] * 2, [0.0] * 2, np.array(["2026-06-21T12:00"] * 2, dtype="datetime64[s]"),
    )  # fmt: skip

    assert np.isfinite(result.values[0])
    assert np.isnan(result.values[1])


def test_the_solvers_nan_is_counted_and_never_a_number(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(**kwargs: Any) -> np.ndarray:
        out = np.full(kwargs["t2_k"].shape, 300.0)
        out[1] = np.nan
        return out

    monkeypatch.setattr(indices, "calculate_wbgt_liljegren", fake)

    result = wbgt(
        [30.0, 30.0, np.nan], [50.0] * 3, [1000.0] * 3, [10.0] * 3, [0.0] * 3, [0.0] * 3,
        [40.0] * 3, [0.0] * 3, np.array(["2026-06-21T12:00"] * 3, dtype="datetime64[s]"),
    )  # fmt: skip

    assert result.values[0] == pytest.approx(300.0 - 273.15)
    assert np.isnan(result.values[1]) and np.isnan(result.values[2])
    assert result.not_converged == 1  # the third row was missing an input, not unsolved


def test_the_inputs_reach_thermofeel_in_its_units(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, np.ndarray] = {}

    def fake(**kwargs: Any) -> np.ndarray:
        seen.update(kwargs)
        return np.full(kwargs["t2_k"].shape, 300.0)

    monkeypatch.setattr(indices, "calculate_wbgt_liljegren", fake)

    # Madrid at 12:00 UTC: the radiation is the mean of 11:00-12:00, the sun that of 11:30.
    wbgt(
        [20.0, 20.0], [55.0, 55.0], [950.0, 950.0], [36.0, 36.0], [500.0, 0.0], [400.0, 25.0],
        [40.4165] * 2, [-3.70256] * 2, np.array(["2026-06-21T12:00"] * 2, dtype="datetime64[s]"),
    )  # fmt: skip

    assert seen["t2_k"].tolist() == pytest.approx([293.15] * 2)  # kelvin
    assert seen["rh"].tolist() == [55.0, 55.0]  # percent
    assert seen["pressure"].tolist() == [950.0, 950.0]  # hPa
    assert seen["va"].tolist() == pytest.approx([10.0, 10.0])  # 36 km/h in m/s
    assert seen["ssrd"].tolist() == [500.0, 0.0]
    # the direct fraction of the shortwave, and 0 where there is no shortwave
    assert seen["fdir"].tolist() == pytest.approx([0.8, 0.0])
    expected = cos_zenith(40.4165, -3.70256, at("2026-06-21T11:30"))
    assert seen["cossza"].tolist() == pytest.approx([float(expected[0])] * 2)
    assert "wind_scaling" not in seen  # thermofeel's default, "liljegren"


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # These pin thermofeel 2.3.0's output (and this module's sun angle) at the day they
        # were written: a drift on an upgrade shows here. They are not an external truth.
        (dict(temperature_c=42, relative_humidity_pct=20, surface_pressure_hpa=990,
              wind_speed_kmh=10, shortwave_radiation_wm2=900, direct_radiation_wm2=700,
              latitude=28.65, longitude=77.23, valid_at="2026-05-20T07:00"), 32.76),
        (dict(temperature_c=32, relative_humidity_pct=75, surface_pressure_hpa=1010,
              wind_speed_kmh=8, shortwave_radiation_wm2=800, direct_radiation_wm2=400,
              latitude=1.35, longitude=103.8, valid_at="2026-12-02T05:00"), 34.07),
        (dict(temperature_c=26, relative_humidity_pct=90, surface_pressure_hpa=1010,
              wind_speed_kmh=5, shortwave_radiation_wm2=0, direct_radiation_wm2=0,
              latitude=1.35, longitude=103.8, valid_at="2026-12-02T18:00"), 24.91),
        (dict(temperature_c=-25, relative_humidity_pct=70, surface_pressure_hpa=1000,
              wind_speed_kmh=5, shortwave_radiation_wm2=50, direct_radiation_wm2=10,
              latitude=64.8, longitude=-147.7, valid_at="2026-12-02T21:00"), -24.08),
    ],
)  # fmt: skip
def test_pinned_values_of_thermofeel_2_3_0(kwargs: dict[str, Any], expected: float) -> None:
    assert one(**kwargs) == pytest.approx(expected, abs=0.01)


# ------------------------------------------------------------------------- wind chill


def test_wind_chill_matches_pythermalcomfort_inside_its_domain() -> None:
    temperatures = np.arange(-45.0, 10.1, 2.5)
    speeds = np.array([4.8, 5.5, 8.0, 12.0, 20.0, 30.0, 41.0, 52.0, 80.0, 120.0])
    grid_t, grid_v = np.meshgrid(temperatures, speeds)

    ours = wind_chill_c(grid_t, grid_v)
    reference = wind_chill_temperature(tdb=grid_t, v=grid_v, round_output=False).wct

    assert ours == pytest.approx(reference, abs=1e-9)


def test_wind_chill_known_values() -> None:
    # Environment Canada: -20 C with 30 km/h wind feels like -33 (rounded).
    assert wind_chill_c(-20.0, 30.0) == pytest.approx(-32.6, abs=0.1)
    assert wind_chill_c(-5.0, 5.5) == pytest.approx(-7.5, abs=0.05)  # pythermalcomfort's example


@pytest.mark.parametrize(
    ("temperature", "wind"),
    [(10.1, 30.0), (25.0, 50.0), (-20.0, 4.7), (-20.0, 0.0), (0.0, 0.0)],
)
def test_outside_its_domain_the_wind_chill_is_the_temperature(
    temperature: float, wind: float
) -> None:
    assert wind_chill_c(temperature, wind) == temperature


def test_a_missing_temperature_or_wind_gives_nan() -> None:
    result = wind_chill_c([np.nan, -10.0, 5.0], [20.0, np.nan, np.nan])

    assert np.isnan(result).all()


def test_wind_chill_at_the_edges_of_its_domain_is_defined() -> None:
    assert wind_chill_c(10.0, 4.8) < 10.0
    assert wind_chill_c(10.0, 4.8) == pytest.approx(
        wind_chill_temperature(tdb=10.0, v=4.8, round_output=False).wct
    )
