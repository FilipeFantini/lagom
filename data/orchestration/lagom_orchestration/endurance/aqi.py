"""The US AQI of each hour, from the pollutants' concentrations (ADR-0058).

The engine computes the index itself instead of reading Open-Meteo's `us_aqi`, so that a
reconstruction of the concentrations (model C, phase 3) is judged the same way as the
forecast. The method is EPA's *Technical Assistance Document for the Reporting of Daily
Air Quality - the Air Quality Index (AQI)*, May 2024 ("TAD" below): Table 6's breakpoints,
Equation 1, and the NowCast section. What differs from EPA's reporting, and why:

- **Units.** Open-Meteo gives micrograms per cubic metre; the breakpoints of the gases are
  in ppb or ppm. The conversion is at 25 C and 1 atm, where a mole of gas fills 24.45 L:
  ppb = ug/m3 x 24.45 / molar mass (O3 48.00, NO2 46.01, SO2 64.07, CO 28.01 g/mol), and
  ppm = ppb / 1000. PM is in ug/m3 as given.
- **Averaging, hour by hour.** EPA's AQI for a day uses 24-hour PM and 8-hour O3 and CO
  averages; the hourly NowCast is its way to report the current hour. For each hour judged,
  from that city's hourly series ending at the hour:
  PM2.5 and PM10 by the PM NowCast (12 hours, weights from the range of the window, "2 of the
  last 3 hours must be valid"); O3 and CO by the mean of the hour and the 7 before (EPA's
  own O3 NowCast needs a two-week regression of 1-hour on 8-hour data, which a forecast does
  not have; the 8-hour mean is the averaging the 8-hour breakpoints are defined on); NO2 and
  SO2 by the hour's value (their breakpoints are for 1 hour). The 8-hour windows must be
  complete, else the hour is not judged. NowCast is defined for observed series: applying it
  to a forecast is this project's assumption.
- **No 1-hour ozone.** The TAD lets an area also use 1-hour O3 above 0.125 ppm; this does not.
- **Lookup.** Truncation as the TAD says (O3 to 3 decimals in ppm, PM2.5 to 1, PM10 to an
  integer, CO to 1, SO2 and NO2 to an integer), the two breakpoints around the value,
  Equation 1, and rounding to the nearest integer. The AQI is the largest of the six
  sub-indices, and the pollutant that gave it is returned.
- **Above the tables.** The 8-hour O3 table ends at 0.200 ppm (TAD footnote 2: higher values
  are indexed by 1-hour O3, from AQI 301), and the 1-hour SO2 table at 304 ppb (footnote 3:
  higher values are indexed by 24-hour SO2, from AQI 200). Their sub-index is then the
  lowest the TAD guarantees (301, and 200), flagged as a lower bound, instead of a number
  invented from a table that does not reach it. The other pollutants' tables run to AQI 500
  and beyond by Equation 1 on the last band (TAD footnote 4).
- **Not judged.** If any of the six sub-indices cannot be computed for an hour (a missing or
  negative concentration, an incomplete window), the hour's AQI is NaN, not the largest of
  the others: a clean sub-index must not hide a pollutant that is unknown.
"""

from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import ArrayLike, NDArray

Floats = NDArray[np.float64]

# A mole of an ideal gas at 25 C and 1 atm, in litres (the EPA's convention for the AQI).
MOLAR_VOLUME_L = 24.45
MOLAR_MASS = {"o3": 48.00, "no2": 46.01, "so2": 64.07, "co": 28.01}  # g/mol

NOWCAST_HOURS = 12
NOWCAST_MIN_WEIGHT = 0.5
NOWCAST_VALID_OF_LAST_3 = 2
EIGHT_HOURS = 8

# Truncation is done on floats, where 0.29 x 100 is 28.999999999999996: a nudge far below
# any real difference of concentration keeps a value that is exactly on a grid point (a
# breakpoint, say) from falling to the one below.
_EPSILON = 1e-9


@dataclass(frozen=True)
class Pollutant:
    name: str
    # Digits kept after the decimal point when the concentration is truncated (TAD, IV.1).
    decimals: int
    # Table 6 as (concentration low, concentration high, index low, index high) of each
    # category, Good to Hazardous.
    bands: tuple[tuple[float, float, int, int], ...]
    # Above this truncated concentration the table does not define the index: it is the
    # given one, at least (TAD footnotes 2 and 3).
    table_ends: tuple[float, int] | None = None


PM2_5 = Pollutant(
    "pm2_5",
    1,
    (
        (0.0, 9.0, 0, 50),
        (9.1, 35.4, 51, 100),
        (35.5, 55.4, 101, 150),
        (55.5, 125.4, 151, 200),
        (125.5, 225.4, 201, 300),
        (225.5, 325.4, 301, 500),
    ),
)
PM10 = Pollutant(
    "pm10",
    0,
    (
        (0, 54, 0, 50),
        (55, 154, 51, 100),
        (155, 254, 101, 150),
        (255, 354, 151, 200),
        (355, 424, 201, 300),
        (425, 604, 301, 500),
    ),
)
OZONE_8H = Pollutant(
    "o3",
    3,
    (
        (0.000, 0.054, 0, 50),
        (0.055, 0.070, 51, 100),
        (0.071, 0.085, 101, 150),
        (0.086, 0.105, 151, 200),
        (0.106, 0.200, 201, 300),
    ),
    table_ends=(0.200, 301),
)
CARBON_MONOXIDE_8H = Pollutant(
    "co",
    1,
    (
        (0.0, 4.4, 0, 50),
        (4.5, 9.4, 51, 100),
        (9.5, 12.4, 101, 150),
        (12.5, 15.4, 151, 200),
        (15.5, 30.4, 201, 300),
        (30.5, 50.4, 301, 500),
    ),
)
SULPHUR_DIOXIDE_1H = Pollutant(
    "so2",
    0,
    (
        (0, 35, 0, 50),
        (36, 75, 51, 100),
        (76, 185, 101, 150),
        (186, 304, 151, 200),
    ),
    table_ends=(304, 200),
)
NITROGEN_DIOXIDE_1H = Pollutant(
    "no2",
    0,
    (
        (0, 53, 0, 50),
        (54, 100, 51, 100),
        (101, 360, 101, 150),
        (361, 649, 151, 200),
        (650, 1249, 201, 300),
        (1250, 2049, 301, 500),
    ),
)
# The order of Table 6's columns: the first of equal sub-indices names the pollutant.
POLLUTANTS = (OZONE_8H, PM2_5, PM10, CARBON_MONOXIDE_8H, SULPHUR_DIOXIDE_1H, NITROGEN_DIOXIDE_1H)


def ugm3_to_ppb(micrograms_per_m3: ArrayLike, gas: str) -> Floats:
    """A gas's concentration in ppb, from ug/m3 at 25 C and 1 atm."""
    return np.asarray(micrograms_per_m3, dtype=float) * MOLAR_VOLUME_L / MOLAR_MASS[gas]


def truncate(values: ArrayLike, decimals: int) -> Floats:
    """`values` cut (not rounded) to `decimals` places, as the TAD says before the lookup."""
    scale = 10.0**decimals
    result: Floats = np.floor(np.asarray(values, dtype=float) * scale + _EPSILON) / scale
    return result


def sub_index(pollutant: Pollutant, concentration: ArrayLike) -> tuple[Floats, NDArray[np.bool_]]:
    """The AQI of one pollutant (TAD Equation 1) and whether it is only a lower bound.

    `concentration` is in the table's unit and already averaged. NaN or negative gives NaN.
    """
    c = truncate(concentration, pollutant.decimals)
    c = np.where(np.asarray(concentration, dtype=float) < 0, np.nan, c)
    bands = np.array(pollutant.bands, dtype=float)
    low_c, high_c, low_i, high_i = bands.T
    # The category whose low breakpoint is the largest not above the value; the table's
    # last band carries on above its end (TAD footnote 4).
    band = np.clip(np.searchsorted(low_c, np.nan_to_num(c), side="right") - 1, 0, len(bands) - 1)
    raw = (high_i[band] - low_i[band]) / (high_c[band] - low_c[band]) * (c - low_c[band]) + low_i[
        band
    ]
    index = np.floor(raw + 0.5)
    lower_bound = np.zeros(c.shape, dtype=bool)
    if pollutant.table_ends is not None:
        limit, floor_index = pollutant.table_ends
        lower_bound = c > limit
        index = np.where(lower_bound, float(floor_index), index)
    return np.where(np.isnan(c), np.nan, index), lower_bound


def trailing_mean(series: Floats, hours: int) -> Floats:
    """The mean of each hour and the `hours - 1` before it, along the last axis; NaN unless
    all of them are present (an hour before the series starts is absent)."""
    padded = np.concatenate([np.full(series.shape[:-1] + (hours - 1,), np.nan), series], axis=-1)
    result: Floats = sliding_window_view(padded, hours, axis=-1).mean(axis=-1)
    return result


def pm_nowcast(series: Floats) -> Floats:
    """EPA's PM NowCast of each hour of a series (TAD, "How the NowCast is calculated").

    Along the last axis, for each hour and the 11 before it: the weight is 1 - (largest -
    smallest) / largest of the valid values, but at least 0.5 (and 1 if the largest is 0);
    each value counts its weight raised to the hours ago it was (0 for the current hour); the
    NowCast is the weighted mean. Missing hours are left out of both sums. At least 2 of the
    last 3 hours must be valid, else the hour is NaN. A steady series gives a weight near 1
    and so about the mean of 12 hours; a quickly changing one gives 0.5 and about a 3-hour
    mean, weighted to the latest.
    """
    padded = np.concatenate(
        [np.full(series.shape[:-1] + (NOWCAST_HOURS - 1,), np.nan), series], axis=-1
    )
    window = sliding_window_view(padded, NOWCAST_HOURS, axis=-1)  # oldest ... current
    valid = np.isfinite(window)
    largest = np.where(valid, window, -np.inf).max(axis=-1)
    smallest = np.where(valid, window, np.inf).min(axis=-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        weight = np.where(largest > 0, 1 - (largest - smallest) / largest, 1.0)
    weight = np.clip(np.nan_to_num(weight, nan=1.0), NOWCAST_MIN_WEIGHT, 1.0)
    hours_ago = np.arange(NOWCAST_HOURS - 1, -1, -1)
    weights = np.where(valid, weight[..., None] ** hours_ago, 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        result = (np.where(valid, window, 0.0) * weights).sum(axis=-1) / weights.sum(axis=-1)
    enough = valid[..., -3:].sum(axis=-1) >= NOWCAST_VALID_OF_LAST_3
    nowcast: Floats = np.where(enough, result, np.nan)
    return nowcast


@dataclass(frozen=True)
class Aqi:
    """The AQI of each hour. NaN in `values` is "not judged", with an empty `pollutant`."""

    values: Floats
    # The pollutant of the largest sub-index.
    pollutant: NDArray[np.str_]
    # True where some pollutant was above its table (its sub-index is the lowest the TAD
    # guarantees), so the true AQI may be higher than `values`.
    lower_bound: NDArray[np.bool_]


def us_aqi(
    city_id: ArrayLike,
    valid_at: ArrayLike,
    pm2_5_ugm3: ArrayLike,
    pm10_ugm3: ArrayLike,
    ozone_ugm3: ArrayLike,
    nitrogen_dioxide_ugm3: ArrayLike,
    sulphur_dioxide_ugm3: ArrayLike,
    carbon_monoxide_ugm3: ArrayLike,
) -> Aqi:
    """The US AQI of each (city, hour), from the concentrations in ug/m3.

    The arrays are rows of any order, one for each city and hour (UTC, on the hour). Each
    city's series is laid on an hourly grid first, so a missing hour breaks the windows that
    contain it instead of shifting them. A repeated (city, hour) is an error.
    """
    cities, city = np.unique(np.asarray(city_id), return_inverse=True)
    stamps = np.asarray(valid_at).astype("datetime64[s]")
    hours = stamps.astype("datetime64[h]")
    if (hours.astype("datetime64[s]") != stamps).any():
        raise ValueError("valid_at must be on the hour")
    hour = (hours - hours.min()) / np.timedelta64(1, "h")
    hour = hour.astype(np.int64)
    width = int(hour.max()) + 1
    cell = city.astype(np.int64) * width + hour
    if len(np.unique(cell)) != len(cell):
        raise ValueError("a city and hour appear more than once")

    def on_grid(values: ArrayLike) -> Floats:
        grid = np.full((len(cities), width), np.nan)
        grid.reshape(-1)[cell] = np.asarray(values, dtype=float)
        return grid

    ozone_ppm = ugm3_to_ppb(on_grid(ozone_ugm3), "o3") / 1000
    carbon_monoxide_ppm = ugm3_to_ppb(on_grid(carbon_monoxide_ugm3), "co") / 1000
    concentrations = {
        OZONE_8H: trailing_mean(ozone_ppm, EIGHT_HOURS),
        PM2_5: pm_nowcast(on_grid(pm2_5_ugm3)),
        PM10: pm_nowcast(on_grid(pm10_ugm3)),
        CARBON_MONOXIDE_8H: trailing_mean(carbon_monoxide_ppm, EIGHT_HOURS),
        SULPHUR_DIOXIDE_1H: ugm3_to_ppb(on_grid(sulphur_dioxide_ugm3), "so2"),
        NITROGEN_DIOXIDE_1H: ugm3_to_ppb(on_grid(nitrogen_dioxide_ugm3), "no2"),
    }
    sub_indices = [sub_index(p, concentrations[p]) for p in POLLUTANTS]
    indices = np.stack([i for i, _ in sub_indices])  # (pollutant, city, hour)
    flags = np.stack([f for _, f in sub_indices])
    judged = ~np.isnan(indices).any(axis=0)
    # `where=` keeps a not-judged hour's NaN from being compared.
    winner = np.argmax(np.where(np.isnan(indices), -1.0, indices), axis=0)
    values = np.where(judged, indices.max(axis=0, initial=-1.0), np.nan)
    names = np.array([p.name for p in POLLUTANTS])
    pollutant = np.where(judged, names[winner], "")
    return Aqi(
        values=values[city, hour],
        pollutant=pollutant[city, hour],
        lower_bound=(flags.any(axis=0) & judged)[city, hour],
    )
