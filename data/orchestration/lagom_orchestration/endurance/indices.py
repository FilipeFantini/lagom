"""The weather indices the endurance rules compare (ADR-0057 decision 5, ADR-0058).

An index is computed from raw variables, here and nowhere else, so that the same function
judges the forecast, the history and (phase 3) a reconstruction of them. Everything is
numpy over equal-length arrays, one element for each (city, hour); none of it reads the
clock or the lake. A NaN in, or an index that cannot be computed, is a NaN out: the rules
read it as "not judged" (rules.py) and nothing fills it.

- the cosine of the solar zenith angle, which WBGT needs, by the NOAA solar position
  equations;
- WBGT, the wet bulb globe temperature, by Liljegren et al. (2008) through ECMWF's
  thermofeel;
- the wind chill, by the 2001 JAG/TI formula.

The US AQI is in aqi.py.
"""

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray
from thermofeel import calculate_wbgt_liljegren

Floats = NDArray[np.float64]

# Open-Meteo's radiation is the mean of the preceding hour, so the sun it came from is the
# sun at the middle of that hour: half an hour before the hour's own timestamp.
RADIATION_MIDPOINT = np.timedelta64(30, "m")

# The wind chill formula is defined for air at or below 10 C and wind at or above 4.8 km/h
# (Environment Canada, "Wind chill and the Wind Chill Index").
WIND_CHILL_MAX_TEMPERATURE_C = 10.0
WIND_CHILL_MIN_WIND_KMH = 4.8


def cos_zenith(latitude: ArrayLike, longitude: ArrayLike, when: ArrayLike) -> Floats:
    """The cosine of the sun's zenith angle: 1 with the sun overhead, 0 at the horizon,
    negative at night.

    `latitude` and `longitude` are degrees (north and east positive), `when` an array of
    UTC times (numpy `datetime64`). NOAA's general solar position equations
    (https://gml.noaa.gov/grad/solcalc/solareqns.PDF): the fractional year gives the sun's
    declination and the equation of time (Spencer 1971's Fourier series), which with the
    longitude give the true solar time and so the hour angle. There is no refraction
    correction: the cosine is for the geometric sun, which is what the globe model needs.
    The series is good to a fraction of a degree, far inside the error of an hourly
    forecast's radiation.
    """
    lat = np.radians(np.asarray(latitude, dtype=float))
    lon = np.asarray(longitude, dtype=float)
    instant = np.asarray(when).astype("datetime64[s]")
    day = instant.astype("datetime64[D]")
    year_start = instant.astype("datetime64[Y]").astype("datetime64[D]")
    year_end = (instant.astype("datetime64[Y]") + np.timedelta64(1, "Y")).astype("datetime64[D]")
    seconds = (instant - day) / np.timedelta64(1, "s")
    day_of_year = (day - year_start) / np.timedelta64(1, "D") + 1
    days_in_year = (year_end - year_start) / np.timedelta64(1, "D")

    gamma = 2 * np.pi / days_in_year * (day_of_year - 1 + (seconds / 3600 - 12) / 24)
    equation_of_time = 229.18 * (
        0.000075
        + 0.001868 * np.cos(gamma)
        - 0.032077 * np.sin(gamma)
        - 0.014615 * np.cos(2 * gamma)
        - 0.040849 * np.sin(2 * gamma)
    )  # minutes
    declination = (
        0.006918
        - 0.399912 * np.cos(gamma)
        + 0.070257 * np.sin(gamma)
        - 0.006758 * np.cos(2 * gamma)
        + 0.000907 * np.sin(2 * gamma)
        - 0.002697 * np.cos(3 * gamma)
        + 0.00148 * np.sin(3 * gamma)
    )  # radians
    # True solar time in minutes: UTC, the equation of time, and 4 minutes for each degree
    # of longitude east of Greenwich. The sun is at its highest at 720.
    solar_minutes = seconds / 60 + equation_of_time + 4 * lon
    hour_angle = np.radians(solar_minutes / 4 - 180)
    result: Floats = np.sin(lat) * np.sin(declination) + np.cos(lat) * np.cos(declination) * np.cos(
        hour_angle
    )
    return result


@dataclass(frozen=True)
class Wbgt:
    """WBGT in degrees Celsius, NaN where an input is missing or the solver did not converge,
    and how many hours were NaN for the second reason."""

    values: Floats
    not_converged: int


def wbgt(
    temperature_c: ArrayLike,
    relative_humidity_pct: ArrayLike,
    surface_pressure_hpa: ArrayLike,
    wind_speed_kmh: ArrayLike,
    shortwave_radiation_wm2: ArrayLike,
    direct_radiation_wm2: ArrayLike,
    latitude: ArrayLike,
    longitude: ArrayLike,
    valid_at: ArrayLike,
) -> Wbgt:
    """The wet bulb globe temperature of each hour, by Liljegren et al. (2008).

    thermofeel 2.3.0's `calculate_wbgt_liljegren` solves the energy balance of a globe
    thermometer and of a naturally ventilated wet bulb by iteration and combines them with
    the air temperature (0.7 Tnw + 0.2 Tg + 0.1 Ta). Its inputs and what this function gives:

    - temperature in kelvin (from Celsius), humidity in percent, pressure in hPa;
    - wind at 10 m in m/s (from km/h): it scales it to 2 m by the Liljegren profile and
      floors it at 0.62 m/s, its own guard against a calm that would make the wet bulb
      diverge;
    - `ssrd`, the shortwave radiation on a horizontal surface, which Open-Meteo gives as
      the mean of the preceding hour, so the sun angle is that of the middle of the hour
      (`valid_at` minus 30 minutes). thermofeel names it "instantaneous"; the mean is the
      best a forecast has, and it is the project's choice;
    - `fdir`, the fraction of it that is direct: the direct radiation (also horizontal,
      the preceding hour's mean) over the shortwave where that is positive, else 0.
      thermofeel clamps it to [0, 0.9];
    - the cosine of the zenith angle. At night it is at most 0 and the radiation 0: thermofeel
      then drops the direct beam and the globe and the wet bulb relax to the air's own
      energy balance, so the WBGT is close to the shade value 0.7 Tnw + 0.3 Ta.

    Its answer is in kelvin; NaN means the iteration did not converge in 500 steps. An hour
    with a NaN or a negative radiation is NaN without calling it (a NaN would otherwise hold
    the whole batch to the 500 steps); those hours are not counted as non-converged.
    """
    t, rh, pressure, wind, shortwave, direct, lat, lon = np.broadcast_arrays(
        *(
            np.asarray(a, dtype=float)
            for a in (
                temperature_c,
                relative_humidity_pct,
                surface_pressure_hpa,
                wind_speed_kmh,
                shortwave_radiation_wm2,
                direct_radiation_wm2,
                latitude,
                longitude,
            )
        )
    )
    when = np.asarray(valid_at).astype("datetime64[s]") - RADIATION_MIDPOINT
    complete = np.isfinite(t + rh + pressure + wind + shortwave + direct + lat + lon)
    # A negative radiation is not a measurement: not judged, like a missing one.
    complete &= (shortwave >= 0) & (direct >= 0)
    values = np.full(t.shape, np.nan)
    if complete.any():
        sun = shortwave[complete]
        fdir = np.where(sun > 0, direct[complete] / np.where(sun > 0, sun, 1.0), 0.0)
        # A humidity of 0 % makes its dew point -inf, and the solver NaN: that NaN is what is
        # counted below, so numpy's divide and invalid warnings add nothing.
        with np.errstate(divide="ignore", invalid="ignore"):
            kelvin = calculate_wbgt_liljegren(
                t2_k=t[complete] + 273.15,
                rh=rh[complete],
                pressure=pressure[complete],
                va=wind[complete] / 3.6,
                ssrd=sun,
                fdir=fdir,
                cossza=cos_zenith(lat[complete], lon[complete], when[complete]),
            )
        values[complete] = kelvin - 273.15
    return Wbgt(values=values, not_converged=int((complete & np.isnan(values)).sum()))


def wind_chill_c(temperature_c: ArrayLike, wind_speed_kmh: ArrayLike) -> Floats:
    """The wind chill in degrees Celsius, by the 2001 JAG/TI formula (Environment Canada).

    WC = 13.12 + 0.6215 T - 11.37 V^0.16 + 0.3965 T V^0.16, T in Celsius, V in km/h at 10 m.
    It is defined for T at or below 10 C and V at or above 4.8 km/h. Outside that the
    function returns T: no wind cooling is counted. That is this project's choice, not the
    formula's: no cold rule fires above -10 C anyway, and below 4.8 km/h the formula has
    no meaning. A missing temperature or wind is NaN.
    """
    t = np.asarray(temperature_c, dtype=float)
    v = np.asarray(wind_speed_kmh, dtype=float)
    in_domain = (t <= WIND_CHILL_MAX_TEMPERATURE_C) & (v >= WIND_CHILL_MIN_WIND_KMH)
    # Where the formula does not apply the wind is replaced by 1, so that a NaN or a
    # negative speed raises no warning; the `where` below discards those hours anyway.
    wind_term = np.where(in_domain, v, 1.0) ** 0.16
    chill = 13.12 + 0.6215 * t - 11.37 * wind_term + 0.3965 * t * wind_term
    result: Floats = np.where(in_domain, chill, t)
    # A missing wind is a missing wind chill, not "no wind".
    return np.where(np.isnan(v), np.nan, result)
