"""The endurance rule set and the judge (ADR-0058)."""

import csv
import hashlib
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from lagom_orchestration.endurance import rules
from lagom_orchestration.endurance.aqi import Aqi
from lagom_orchestration.endurance.indices import Wbgt
from lagom_orchestration.endurance.rules import (
    CAUTION,
    FAVOURABLE,
    NOT_JUDGED,
    RULES_PATH,
    UNFAVOURABLE,
    Rule,
    RuleSet,
    RuleSetError,
    judge,
    load_rules,
)

RULESET = load_rules()
RUNNING, CYCLING = "running", "cycling"


def hourly(count: int, start: str = "2026-12-02T00:00") -> np.ndarray:
    return np.datetime64(start, "s") + np.arange(count) * np.timedelta64(1, "h")


def frame(rows: int = 1, **columns: Any) -> dict[str, np.ndarray]:
    """Benign hours in one city: every rule that applies is judged and none fires. A column
    in `columns` is a value (every row) or an array."""
    data: dict[str, Any] = {
        "city_id": np.full(rows, "madrid"),
        "valid_at": hourly(rows),
        "latitude": 40.4,
        "longitude": -3.7,
        "acsm_heat_region": 2,
        "temperature_c": 15.0,
        "relative_humidity_pct": 50.0,
        "surface_pressure_hpa": 1000.0,
        "wind_speed_kmh": 0.0,
        "wind_gusts_kmh": 0.0,
        "precipitation_mm": 0.0,
        "uv_index": 0.0,
        "shortwave_radiation_wm2": 0.0,
        "direct_radiation_wm2": 0.0,
        "pm2_5_ugm3": 0.0,
        "pm10_ugm3": 0.0,
        "ozone_ugm3": 0.0,
        "nitrogen_dioxide_ugm3": 0.0,
        "sulphur_dioxide_ugm3": 0.0,
        "carbon_monoxide_ugm3": 0.0,
    }
    data.update(columns)
    result: dict[str, np.ndarray] = {}
    for name, value in data.items():
        array = np.asarray(value)
        result[name] = np.broadcast_to(array, rows).copy() if array.ndim == 0 else array
    return result


def levels(result: Any, sport: str) -> list[int]:
    return result.verdicts[sport].level.tolist()


# The three indices are computed by indices.py and aqi.py, which have their own tests. Here
# the judge is tested on exact limits, so each index is replaced by a column that carries it:
# the WBGT is the shortwave radiation, the AQI the PM2.5, and the wind chill the temperature.
CARRIER = {
    "wbgt_c": "shortwave_radiation_wm2",
    "us_aqi": "pm2_5_ugm3",
    "wind_chill_c": "temperature_c",
}


@pytest.fixture
def carried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rules, "wbgt", lambda t, rh, p, w, shortwave, *rest: Wbgt(np.asarray(shortwave), 0)
    )
    monkeypatch.setattr(
        rules,
        "us_aqi",
        lambda city, when, pm2_5, *rest: Aqi(
            np.asarray(pm2_5), np.full(len(pm2_5), ""), np.zeros(len(pm2_5), dtype=bool)
        ),
    )
    monkeypatch.setattr(rules, "wind_chill_c", lambda temperature, wind: np.asarray(temperature))


# ----------------------------------------------------------------------------- the seed


def test_the_committed_rules_load_with_a_version_from_their_bytes() -> None:
    assert len(RULESET.rules) == 20
    assert RULESET.version == hashlib.sha256(RULES_PATH.read_bytes()).hexdigest()[:12]
    assert len(RULESET.version) == 12


def test_model_a_has_the_rules_with_only_conventional_inputs_and_b_has_every_rule() -> None:
    a = {rule.rule_id for rule in RULESET.for_model("A")}

    assert a == {
        "cold_wind_chill",
        "rain",
        "wind_running",
        "gust_running",
        "wind_cycling",
        "gust_cycling",
    }
    assert RULESET.for_model("B") == RULESET.rules
    assert {rule.rule_id for rule in RULESET.rules} - a == {"heat_wbgt", "air_us_aqi", "uv"}
    with pytest.raises(ValueError, match="model must be"):
        RULESET.for_model("C")


def test_every_rule_has_its_source() -> None:
    for rule in RULESET.rules:
        assert rule.citation and rule.source_url.startswith("https://") and rule.note, rule


def edit_rules(tmp_path: Path, edit: Callable[[list[dict[str, str]]], None]) -> Path:
    with RULES_PATH.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or ())
        rows = list(reader)
    edit(rows)
    path = tmp_path / "endurance_rules.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def row_of(rule_id: str, severity: str) -> int:
    """Index in the seed's rows (line number minus 2)."""
    return next(
        index
        for index, rule in enumerate(RULESET.rules)
        if (rule.rule_id, rule.severity) == (rule_id, severity)
    )


def test_a_version_changes_with_any_edit_and_not_without_one(tmp_path: Path) -> None:
    copy = tmp_path / "copy.csv"
    shutil.copy(RULES_PATH, copy)
    edited = edit_rules(tmp_path, lambda rows: rows[0].update(note=rows[0]["note"] + " "))

    assert load_rules(copy).version == RULESET.version
    assert load_rules(edited).version != RULESET.version


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda r: r[6].update(variable="aqi"), "unknown variable 'aqi'"),
        (lambda r: r[6].update(comparator="=="), "unknown comparator '=='"),
        (lambda r: r[6].update(sport="swimming"), "unknown sport 'swimming'"),
        (lambda r: r[6].update(severity="severe"), "unknown severity 'severe'"),
        (lambda r: r[6].update(heat_region="4"), "unknown heat_region '4'"),
        (lambda r: r[6].update(limit_value="a lot"), "limit_value 'a lot' is not a number"),
        (lambda r: r[6].update(inputs="pm2_5_ugm3"), "inputs"),
        (lambda r: r[6].update(citation=""), "needs a citation"),
        (lambda r: r[6].update(source_url="http://example.org"), "https source_url"),
        (lambda r: r[6].update(rule_id=""), "empty rule_id"),
    ],
)
def test_a_malformed_row_fails_naming_the_row(
    tmp_path: Path, edit: Callable[[list[dict[str, str]]], None], message: str
) -> None:
    path = edit_rules(tmp_path, edit)

    # row index 6 is the seed's line 8: air_us_aqi, caution
    with pytest.raises(RuleSetError, match=rf"endurance_rules\.csv:8.*{message}"):
        load_rules(path)


def test_a_caution_not_less_severe_than_the_unfavourable_limit_fails(tmp_path: Path) -> None:
    rain = row_of("rain", "caution")
    cold = row_of("cold_wind_chill", "caution")

    def too_high(rows: list[dict[str, str]]) -> None:
        rows[rain]["limit_value"] = "7.6"  # equal to the unfavourable limit, with >

    def too_low(rows: list[dict[str, str]]) -> None:
        rows[cold]["limit_value"] = "-30"  # colder than the unfavourable -28, with <=

    for edit, row in ((too_high, rain), (too_low, cold)):
        with pytest.raises(RuleSetError, match=rf":{row + 2} .*not less severe"):
            load_rules(edit_rules(tmp_path, edit))


def test_a_duplicate_key_fails_naming_both_rows(tmp_path: Path) -> None:
    uv = row_of("uv", "caution")

    def duplicate(rows: list[dict[str, str]]) -> None:
        rows.append(dict(rows[uv]))

    with pytest.raises(RuleSetError, match=rf":22 .*duplicate of the row at line {uv + 2}"):
        load_rules(edit_rules(tmp_path, duplicate))


def test_a_rule_with_two_variables_fails(tmp_path: Path) -> None:
    rain = row_of("rain", "unfavourable")

    def other_variable(rows: list[dict[str, str]]) -> None:
        rows[rain].update(variable="uv_index", inputs="uv_index")

    with pytest.raises(RuleSetError, match=rf":{rain + 2} .*one variable and comparator"):
        load_rules(edit_rules(tmp_path, other_variable))


def test_a_wrong_header_or_no_rule_fails(tmp_path: Path) -> None:
    wrong = tmp_path / "wrong.csv"
    wrong.write_text("rule_id,severity\nrain,caution\n")
    empty = tmp_path / "empty.csv"
    empty.write_text(",".join(rules.COLUMNS) + "\n")

    with pytest.raises(RuleSetError, match="header must be"):
        load_rules(wrong)
    with pytest.raises(RuleSetError, match="no rules"):
        load_rules(empty)


# ------------------------------------------------------------------- each rule's limit


def reached(comparator: str, value: float, limit: float) -> bool:
    return {">": value > limit, ">=": value >= limit, "<=": value <= limit}[comparator]


@pytest.mark.parametrize(
    "rule",
    RULESET.rules,
    ids=[f"{r.rule_id}-{r.severity}-{r.sport}-{r.heat_region}" for r in RULESET.rules],
)
@pytest.mark.usefixtures("carried")
def test_each_rule_at_just_below_and_just_above_its_limit(rule: Rule) -> None:
    sports = (RUNNING, CYCLING) if rule.sport == "all" else (rule.sport,)
    region = 2 if rule.heat_region == "all" else int(rule.heat_region)
    for value in (rule.limit - 0.01, rule.limit, rule.limit + 0.01):
        result = judge(
            frame(**{CARRIER.get(rule.variable, rule.variable): value, "acsm_heat_region": region}),
            RULESET,
            "B",
        )
        for sport in sports:
            (level,) = levels(result, sport)
            if rule.severity == "unfavourable":
                assert (level == UNFAVOURABLE) == reached(rule.comparator, value, rule.limit)
            elif reached(rule.comparator, value, rule.limit):
                assert level >= CAUTION
            else:
                assert level == FAVOURABLE


@pytest.mark.usefixtures("carried")
def test_the_limits_of_the_operators_decisions_by_example() -> None:
    rain = frame(4, precipitation_mm=[2.5, 2.6, 7.6, 7.7])
    uv = frame(3, uv_index=[7.9, 8.0, 11.0])
    aqi = frame(4, pm2_5_ugm3=[100, 101, 150, 151])  # the carrier is the AQI itself
    cold = frame(4, temperature_c=[-9.9, -10.0, -27.9, -28.0])

    assert levels(judge(rain, RULESET, "B"), RUNNING) == [
        FAVOURABLE,
        CAUTION,
        CAUTION,
        UNFAVOURABLE,
    ]
    assert levels(judge(uv, RULESET, "B"), RUNNING) == [FAVOURABLE, CAUTION, CAUTION]  # no worse
    assert levels(judge(aqi, RULESET, "B"), CYCLING) == [FAVOURABLE, CAUTION, CAUTION, UNFAVOURABLE]
    assert levels(judge(cold, RULESET, "B"), RUNNING) == [
        FAVOURABLE,
        CAUTION,
        CAUTION,
        UNFAVOURABLE,
    ]


@pytest.mark.usefixtures("carried")
def test_the_same_wbgt_is_caution_in_region_1_and_favourable_in_region_3() -> None:
    data = frame(3, shortwave_radiation_wm2=16.0, acsm_heat_region=[1, 2, 3])

    result = judge(data, RULESET, "B")

    assert levels(result, RUNNING) == [CAUTION, FAVOURABLE, FAVOURABLE]
    assert result.verdicts[RUNNING].deciding_rules == [("heat_wbgt",), (), ()]


@pytest.mark.usefixtures("carried")
def test_each_region_has_its_own_caution_and_unfavourable_limits() -> None:
    caution = frame(3, shortwave_radiation_wm2=[19.0] * 3, acsm_heat_region=[1, 2, 3])
    unfavourable = frame(3, shortwave_radiation_wm2=[26.0] * 3, acsm_heat_region=[1, 2, 3])
    both = frame(3, shortwave_radiation_wm2=[28.0] * 3, acsm_heat_region=[1, 2, 3])

    assert levels(judge(caution, RULESET, "B"), RUNNING) == [CAUTION, CAUTION, CAUTION]
    assert levels(judge(unfavourable, RULESET, "B"), RUNNING) == [UNFAVOURABLE, CAUTION, CAUTION]
    assert levels(judge(both, RULESET, "B"), RUNNING) == [UNFAVOURABLE] * 3


@pytest.mark.usefixtures("carried")
def test_a_gust_of_45_is_caution_for_cycling_and_favourable_for_running() -> None:
    result = judge(frame(wind_gusts_kmh=45.0), RULESET, "B")

    assert levels(result, CYCLING) == [CAUTION]
    assert result.verdicts[CYCLING].deciding_rules == [("gust_cycling",)]
    assert levels(result, RUNNING) == [FAVOURABLE]


@pytest.mark.usefixtures("carried")
def test_wind_and_gusts_that_both_sports_share_and_the_ones_they_do_not() -> None:
    wind = judge(frame(wind_speed_kmh=45.0), RULESET, "B")
    gust = judge(frame(wind_gusts_kmh=55.0), RULESET, "B")

    assert levels(wind, RUNNING) == levels(wind, CYCLING) == [UNFAVOURABLE]
    assert wind.verdicts[RUNNING].deciding_rules == [("wind_running",)]
    assert wind.verdicts[CYCLING].deciding_rules == [("wind_cycling",)]
    assert gust.verdicts[RUNNING].deciding_rules == [("gust_running",)]
    assert gust.verdicts[CYCLING].deciding_rules == [("gust_cycling",)]


@pytest.mark.usefixtures("carried")
def test_the_deciding_rules_are_those_at_the_level_in_the_seeds_order() -> None:
    data = frame(precipitation_mm=8.0, wind_speed_kmh=25.0, uv_index=9.0)  # rain unfav, 2 caution

    result = judge(data, RULESET, "B")

    assert levels(result, RUNNING) == [UNFAVOURABLE]
    assert result.verdicts[RUNNING].deciding_rules == [("rain",)]
    caution_only = judge(frame(wind_speed_kmh=25.0, uv_index=9.0), RULESET, "B")
    assert caution_only.verdicts[RUNNING].deciding_rules == [("uv", "wind_running")]
    assert caution_only.verdicts[RUNNING].level_names() == ["caution"]


# ------------------------------------------------------------------- the not-judged level


@pytest.mark.usefixtures("carried")
def test_an_unjudged_rule_and_a_caution_give_no_level() -> None:
    data = frame(precipitation_mm=np.array([None], dtype=object), uv_index=9.0)

    result = judge(data, RULESET, "B")

    verdict = result.verdicts[RUNNING]
    assert levels(result, RUNNING) == [NOT_JUDGED]
    assert verdict.level_names() == [None]
    assert verdict.unjudged_rules == [("rain",)]
    assert verdict.deciding_rules == [()]  # no level was set


@pytest.mark.usefixtures("carried")
def test_an_unjudged_rule_and_an_unfavourable_give_unfavourable() -> None:
    data = frame(precipitation_mm=np.nan, wind_speed_kmh=45.0)

    verdict = judge(data, RULESET, "B").verdicts[RUNNING]

    assert verdict.level.tolist() == [UNFAVOURABLE]
    assert verdict.deciding_rules == [("wind_running",)]
    assert verdict.unjudged_rules == [("rain",)]  # still reported, for the page to say


@pytest.mark.usefixtures("carried")
def test_an_hour_with_an_unjudged_rule_is_never_favourable() -> None:
    data = frame(3, uv_index=np.array([np.nan, 0.0, 0.0]), wind_gusts_kmh=[0.0, np.nan, 0.0])

    result = judge(data, RULESET, "B")

    assert levels(result, RUNNING) == [NOT_JUDGED, NOT_JUDGED, FAVOURABLE]
    # gusts are not a cycling-and-running rule alike: running has gusts, cycling too
    assert result.verdicts[RUNNING].unjudged_rules == [("uv",), ("gust_running",), ()]
    assert result.verdicts[CYCLING].unjudged_rules == [("uv",), ("gust_cycling",), ()]


@pytest.mark.usefixtures("carried")
def test_a_null_air_quality_is_unjudged_through_the_same_path() -> None:
    data = frame(2, pm2_5_ugm3=np.array([5.0, np.nan]))

    result = judge(data, RULESET, "B")

    assert levels(result, CYCLING) == [FAVOURABLE, NOT_JUDGED]
    assert result.verdicts[CYCLING].unjudged_rules == [(), ("air_us_aqi",)]


def test_a_rule_that_does_not_apply_to_a_region_is_not_unjudged_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A rule set whose only heat rule is for region 3: in region 1 it does not apply, so a
    # NaN WBGT there is no reason to withhold a level.
    only_region_3 = RuleSet(
        tuple(r for r in RULESET.rules if r.rule_id == "heat_wbgt" and r.heat_region == "3"), "x"
    )
    monkeypatch.setattr(
        rules, "wbgt", lambda t, rh, p, w, shortwave, *rest: Wbgt(np.full(2, np.nan), 0)
    )

    result = judge(frame(2, acsm_heat_region=[1, 3]), only_region_3, "B")

    assert levels(result, RUNNING) == [FAVOURABLE, NOT_JUDGED]


def test_the_solvers_non_converged_hours_are_exposed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "wbgt", lambda *a: Wbgt(np.array([np.nan, 10.0]), 1))
    monkeypatch.setattr(
        rules, "us_aqi", lambda *a: Aqi(np.zeros(2), np.full(2, ""), np.zeros(2, bool))
    )

    b = judge(frame(2), RULESET, "B")
    a = judge(frame(2), RULESET, "A")

    assert b.wbgt_not_converged == 1
    assert levels(b, RUNNING) == [NOT_JUDGED, FAVOURABLE]  # the hour whose WBGT is NaN
    assert a.wbgt_not_converged == 0


# ------------------------------------------------------------------- models A and B


def test_model_a_needs_only_conventional_columns_and_judges_no_heat() -> None:
    own = ("city_id", "valid_at", "temperature_c", "precipitation_mm", "wind_speed_kmh")
    full = frame(2, wind_speed_kmh=[5.0, 45.0])
    conventional = {name: full[name] for name in (*own, "wind_gusts_kmh")}

    result = judge(conventional, RULESET, "A")

    assert levels(result, RUNNING) == [FAVOURABLE, UNFAVOURABLE]
    with pytest.raises(ValueError, match="the frame has no column"):
        judge(conventional, RULESET, "B")


def test_model_a_ignores_a_hot_hour_that_b_would_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "wbgt", lambda *a: Wbgt(np.array([35.0]), 0))
    monkeypatch.setattr(
        rules, "us_aqi", lambda *a: Aqi(np.zeros(1), np.full(1, ""), np.zeros(1, bool))
    )

    assert levels(judge(frame(), RULESET, "A"), RUNNING) == [FAVOURABLE]
    assert levels(judge(frame(), RULESET, "B"), RUNNING) == [UNFAVOURABLE]


def test_a_missing_or_invalid_heat_region_fails_naming_the_row() -> None:
    with pytest.raises(ValueError, match=r"acsm_heat_region must be 1, 2 or 3.*row 1.*madrid"):
        judge(frame(2, acsm_heat_region=np.array([2.0, np.nan])), RULESET, "B")
    with pytest.raises(ValueError, match="acsm_heat_region must be 1, 2 or 3"):
        judge(frame(1, acsm_heat_region=4), RULESET, "B")


def test_columns_of_different_lengths_fail() -> None:
    data = frame(3)
    data["uv_index"] = data["uv_index"][:2]

    with pytest.raises(ValueError, match="differ in length"):
        judge(data, RULESET, "B")


def random_frame(seed: int, cities: int = 3, hours: int = 48) -> dict[str, np.ndarray]:
    """Random weather and air quality in every region and season, with random nulls, and no air
    quality in the last quarter of each city's hours as in a real forecast."""
    rng = np.random.default_rng(seed)
    count = cities * hours
    wind = rng.gamma(2.0, 8.0, count)
    shortwave = rng.uniform(0, 900, count) * (rng.random(count) < 0.5)

    def air(scale: float) -> np.ndarray:
        values = rng.lognormal(np.log(scale), 0.9, count)
        values[np.tile(np.arange(hours), cities) >= hours * 3 // 4] = np.nan
        return values

    data: dict[str, np.ndarray] = {
        "city_id": np.repeat([f"c{i}" for i in range(cities)], hours),
        "valid_at": np.tile(hourly(hours, "2026-06-21T00:00"), cities),
        "latitude": np.repeat(rng.uniform(-60, 65, cities), hours),
        "longitude": np.repeat(rng.uniform(-180, 180, cities), hours),
        "acsm_heat_region": np.repeat(rng.integers(1, 4, cities), hours),
        "temperature_c": rng.uniform(-35, 42, count),
        "relative_humidity_pct": rng.uniform(5, 100, count),
        "surface_pressure_hpa": rng.uniform(850, 1030, count),
        "wind_speed_kmh": wind,
        "wind_gusts_kmh": wind * rng.uniform(1.0, 2.0, count),
        "precipitation_mm": rng.exponential(1.2, count) * (rng.random(count) < 0.3),
        "uv_index": rng.uniform(0, 11, count),
        "shortwave_radiation_wm2": shortwave,
        "direct_radiation_wm2": shortwave * rng.uniform(0, 0.9, count),
        "pm2_5_ugm3": air(20),
        "pm10_ugm3": air(35),
        "ozone_ugm3": air(80),
        "nitrogen_dioxide_ugm3": air(20),
        "sulphur_dioxide_ugm3": air(8),
        "carbon_monoxide_ugm3": air(300),
    }
    for name in ("temperature_c", "wind_speed_kmh", "uv_index", "precipitation_mm"):
        data[name][rng.random(count) < 0.03] = np.nan  # a hole in the data
    return data


@pytest.mark.parametrize("seed", range(5))
def test_b_is_never_less_severe_than_a_and_equals_a_when_b_only_rules_are_favourable(
    seed: int,
) -> None:
    data = random_frame(seed)
    b_only = RuleSet(tuple(r for r in RULESET.rules if not r.in_model_a), RULESET.version)
    a = judge(data, RULESET, "A")
    b = judge(data, RULESET, "B")
    extra = judge(data, b_only, "B")  # what only B adds, on its own

    for sport in (RUNNING, CYCLING):
        level_a, level_b = a.verdicts[sport].level, b.verdicts[sport].level
        # A unfavourable: certain for B. A caution: B is at least caution, or not judged
        # because of a rule A does not read. A not judged: B too, unless an unfavourable
        # B-only rule decides.
        assert (level_b[level_a == UNFAVOURABLE] == UNFAVOURABLE).all()
        assert np.isin(level_b[level_a == CAUTION], (CAUTION, UNFAVOURABLE, NOT_JUDGED)).all()
        assert np.isin(level_b[level_a == NOT_JUDGED], (NOT_JUDGED, UNFAVOURABLE)).all()
        # ADR-0057 decision 6: with every B-only rule judged and favourable, B equals A.
        quiet = extra.verdicts[sport].level == FAVOURABLE
        assert quiet.sum() > 10
        assert np.array_equal(level_b[quiet], level_a[quiet])
        # ... and it reports the same rules as the reason.
        picked = [
            (ids_a, ids_b)
            for ids_a, ids_b, keep in zip(
                a.verdicts[sport].deciding_rules,
                b.verdicts[sport].deciding_rules,
                quiet,
                strict=True,
            )
            if keep
        ]
        assert all(ids_a == ids_b for ids_a, ids_b in picked)


def test_the_random_hours_reach_every_level() -> None:
    # The property above would be empty if the draws never reached a level.
    seen: dict[str, set[int]] = {"A": set(), "B": set()}
    for seed in range(5):
        for model in ("A", "B"):
            seen[model] |= set(levels(judge(random_frame(seed), RULESET, model), RUNNING))

    assert seen["A"] == {NOT_JUDGED, FAVOURABLE, CAUTION, UNFAVOURABLE}
    assert seen["B"] == {NOT_JUDGED, FAVOURABLE, CAUTION, UNFAVOURABLE}


# ----------------------------------------------------------- with the real indices


def test_a_forecast_judged_with_the_real_indices() -> None:
    # A cold, calm winter night in Madrid, 24 hours. Model A has everything it needs from the
    # first hour. Model B waits for the air quality's 8-hour windows: the first seven hours
    # are not judged, never favourable.
    data = frame(24, temperature_c=4.0, relative_humidity_pct=70.0, wind_speed_kmh=6.0)
    data["valid_at"] = hourly(24, "2026-12-02T18:00")

    a = judge(data, RULESET, "A")
    b = judge(data, RULESET, "B")

    assert levels(a, RUNNING) == [FAVOURABLE] * 24
    assert levels(b, RUNNING) == [NOT_JUDGED] * 7 + [FAVOURABLE] * 17
    assert b.verdicts[RUNNING].unjudged_rules[0] == ("air_us_aqi",)
    assert b.wbgt_not_converged == 0


def test_a_hot_dry_morning_in_delhi_is_unfavourable_by_wbgt() -> None:
    # 20 May, 07:00 UTC (12:30 local), 42 C, 20 % humidity, a clear sky: WBGT about 32.8 C,
    # above region 2's 26.5. Delhi's Koppen class (BSh) puts it in region 2.
    shortwave = np.zeros(24)
    shortwave[7] = 900.0
    data = frame(
        24,
        latitude=28.65,
        longitude=77.23,
        temperature_c=42.0,
        relative_humidity_pct=20.0,
        surface_pressure_hpa=990.0,
        wind_speed_kmh=10.0,
        shortwave_radiation_wm2=shortwave,
        direct_radiation_wm2=shortwave * 700 / 900,
    )
    data["valid_at"] = hourly(24, "2026-05-20T00:00")

    result = judge(data, RULESET, "B")

    assert levels(result, RUNNING)[7] == UNFAVOURABLE
    assert result.verdicts[RUNNING].deciding_rules[7] == ("heat_wbgt",)
    assert levels(judge(data, RULESET, "A"), RUNNING)[7] == FAVOURABLE  # A does not judge heat
