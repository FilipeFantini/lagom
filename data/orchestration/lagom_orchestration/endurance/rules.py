"""The endurance rule set and the judge that applies it (ADR-0057 decisions 5 and 6, ADR-0058).

The rules are a dbt seed, `data/warehouse/seeds/endurance_rules.csv`: one row for each rule
and severity, with its limit and its citation. This module reads that file (so the engine and
the warehouse never hold two copies), checks it, and judges hours with it.

**An hour's level**, for one city, sport and model, from the rules that apply to it (the
sport matches or is `all`, the heat region is the city's or `all`). Each rule compares one
variable (WBGT, US AQI, wind chill, rain, UV, wind, gusts), computed from the raw columns the
rule's `inputs` name. A rule whose variable is NaN, because an input is null or an index could
not be computed, is *unjudged*: no fill and no default.

- `unfavourable` if any judged rule reaches its unfavourable limit: certain, whatever is
  unjudged;
- else, if any rule is unjudged, the level is None ("not judged"), never favourable: an
  hour is favourable only when every rule that applies was looked at and none fired;
- else `caution` if any judged rule reaches its caution limit, else `favourable`.

**Models.** B applies every rule. A, the conventional baseline, applies the rules whose
inputs are all conventional variables (`CONVENTIONAL`): the membership is read off the seed,
not configured, so a new rule lands in the right models by what it needs. Model C (phase 3)
will judge B's rules on reconstructed inputs, through the same function.

**Version.** `rule_version` is the first 12 hex characters of the SHA-256 of the seed file's
bytes: any edit is a new version, and nothing has to be remembered.

Nothing here reads the clock or the lake: the hours are in the frame the caller passes.
"""

import csv
import hashlib
import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import ArrayLike, NDArray

from lagom_orchestration.endurance.aqi import us_aqi
from lagom_orchestration.endurance.indices import wbgt, wind_chill_c

# lagom_orchestration/endurance/rules.py, in the repository and in the image (/app).
REPO = Path(__file__).resolve().parents[4]
RULES_PATH = REPO / "data" / "warehouse" / "seeds" / "endurance_rules.csv"

COLUMNS = (
    "rule_id",
    "severity",
    "variable",
    "comparator",
    "limit_value",
    "sport",
    "heat_region",
    "inputs",
    "citation",
    "source_url",
    "note",
)
SEVERITIES = ("caution", "unfavourable")
SPORTS = ("running", "cycling")
HEAT_REGIONS = ("1", "2", "3")
COMPARATORS: dict[str, Callable[[Any, Any], Any]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<=": operator.le,
}
# The raw columns of fct_forecast_hourly each variable is computed from. The seed repeats
# them in `inputs` (which decides the models), and loading fails if the two disagree.
VARIABLE_INPUTS: dict[str, frozenset[str]] = {
    "wbgt_c": frozenset(
        {
            "temperature_c",
            "relative_humidity_pct",
            "surface_pressure_hpa",
            "wind_speed_kmh",
            "shortwave_radiation_wm2",
            "direct_radiation_wm2",
        }
    ),
    "us_aqi": frozenset(
        {
            "pm2_5_ugm3",
            "pm10_ugm3",
            "ozone_ugm3",
            "nitrogen_dioxide_ugm3",
            "sulphur_dioxide_ugm3",
            "carbon_monoxide_ugm3",
        }
    ),
    "wind_chill_c": frozenset({"temperature_c", "wind_speed_kmh"}),
    "precipitation_mm": frozenset({"precipitation_mm"}),
    "uv_index": frozenset({"uv_index"}),
    "wind_speed_kmh": frozenset({"wind_speed_kmh"}),
    "wind_gusts_kmh": frozenset({"wind_gusts_kmh"}),
}
# What model A may use: temperature, precipitation and wind (ADR-0057, decision 5).
CONVENTIONAL = frozenset({"temperature_c", "precipitation_mm", "wind_speed_kmh", "wind_gusts_kmh"})
MODELS = ("A", "B")

# The levels of a judged hour, as the integers `Verdict.level` holds, and not judged.
NOT_JUDGED, FAVOURABLE, CAUTION, UNFAVOURABLE = -1, 0, 1, 2
LEVEL_NAMES: dict[int, str | None] = {
    NOT_JUDGED: None,
    FAVOURABLE: "favourable",
    CAUTION: "caution",
    UNFAVOURABLE: "unfavourable",
}
SEVERITY_LEVEL = {"caution": CAUTION, "unfavourable": UNFAVOURABLE}


class RuleSetError(ValueError):
    """The rule file is malformed; the message names the row."""


@dataclass(frozen=True)
class Rule:
    rule_id: str
    severity: str
    variable: str
    comparator: str
    limit: float
    sport: str
    heat_region: str
    inputs: frozenset[str]
    citation: str
    source_url: str
    note: str
    line: int

    @property
    def in_model_a(self) -> bool:
        return self.inputs <= CONVENTIONAL


@dataclass(frozen=True)
class RuleSet:
    rules: tuple[Rule, ...]
    version: str

    def for_model(self, model: str) -> tuple[Rule, ...]:
        """B has every rule; A the rules whose inputs are all conventional."""
        if model == "B":
            return self.rules
        if model == "A":
            return tuple(rule for rule in self.rules if rule.in_model_a)
        raise ValueError(f"model must be one of {MODELS}, got {model!r}")


def _fail(path: Path, rule: Rule | None, line: int, message: str) -> RuleSetError:
    who = f" (rule {rule.rule_id}, {rule.severity})" if rule is not None else ""
    return RuleSetError(f"{path.name}:{line}{who}: {message}")


def load_rules(path: Path = RULES_PATH) -> RuleSet:
    """Read and check the rule file. Any problem raises `RuleSetError` naming the row."""
    content = path.read_bytes()
    version = hashlib.sha256(content).hexdigest()[:12]
    reader = csv.DictReader(content.decode("utf-8").splitlines())
    if tuple(reader.fieldnames or ()) != COLUMNS:
        raise RuleSetError(f"{path.name}: header must be {','.join(COLUMNS)}")
    rules: list[Rule] = []
    for row in reader:
        line = reader.line_num
        try:
            limit = float(row["limit_value"])
        except (TypeError, ValueError):
            raise _fail(
                path, None, line, f"limit_value {row['limit_value']!r} is not a number"
            ) from None
        rule = Rule(
            rule_id=row["rule_id"],
            severity=row["severity"],
            variable=row["variable"],
            comparator=row["comparator"],
            limit=limit,
            sport=row["sport"],
            heat_region=row["heat_region"],
            inputs=frozenset(row["inputs"].split()),
            citation=row["citation"],
            source_url=row["source_url"],
            note=row["note"],
            line=line,
        )
        _check_row(path, rule)
        rules.append(rule)
    if not rules:
        raise RuleSetError(f"{path.name}: no rules")
    _check_rules_together(path, rules)
    return RuleSet(rules=tuple(rules), version=version)


def _check_row(path: Path, rule: Rule) -> None:
    def fail(message: str) -> RuleSetError:
        return _fail(path, rule, rule.line, message)

    if not rule.rule_id:
        raise fail("empty rule_id")
    if rule.severity not in SEVERITIES:
        raise fail(f"unknown severity {rule.severity!r}, expected one of {SEVERITIES}")
    if rule.variable not in VARIABLE_INPUTS:
        raise fail(f"unknown variable {rule.variable!r}, expected one of {tuple(VARIABLE_INPUTS)}")
    if rule.comparator not in COMPARATORS:
        raise fail(f"unknown comparator {rule.comparator!r}, expected one of {tuple(COMPARATORS)}")
    if rule.sport not in (*SPORTS, "all"):
        raise fail(f"unknown sport {rule.sport!r}, expected one of {(*SPORTS, 'all')}")
    if rule.heat_region not in (*HEAT_REGIONS, "all"):
        raise fail(f"unknown heat_region {rule.heat_region!r}, expected 1, 2, 3 or all")
    if rule.inputs != VARIABLE_INPUTS[rule.variable]:
        raise fail(
            f"inputs {sorted(rule.inputs)} are not what the engine computes {rule.variable} "
            f"from: {sorted(VARIABLE_INPUTS[rule.variable])}"
        )
    if not (rule.citation and rule.source_url.startswith("https://")):
        raise fail("a rule needs a citation and an https source_url")


def _check_rules_together(path: Path, rules: list[Rule]) -> None:
    seen: dict[tuple[str, str, str, str], Rule] = {}
    by_id: dict[str, Rule] = {}
    for rule in rules:
        key = (rule.rule_id, rule.severity, rule.sport, rule.heat_region)
        if key in seen:
            raise _fail(
                path, rule, rule.line, f"duplicate of the row at line {seen[key].line} ({key})"
            )
        seen[key] = rule
        first = by_id.setdefault(rule.rule_id, rule)
        if (first.variable, first.comparator) != (rule.variable, rule.comparator):
            raise _fail(
                path,
                rule,
                rule.line,
                f"a rule has one variable and comparator, as at line {first.line}",
            )
    # A caution must be reached before the unfavourable limit of the same rule, for the
    # same sport and heat region: otherwise caution could never be the answer.
    for (rule_id, severity, sport, region), rule in seen.items():
        if severity != "caution":
            continue
        other = seen.get((rule_id, "unfavourable", sport, region))
        if other is None:
            continue
        less_severe = (
            rule.limit > other.limit if rule.comparator == "<=" else rule.limit < other.limit
        )
        if not less_severe:
            raise _fail(
                path,
                rule,
                rule.line,
                f"the caution limit {rule.limit} is not less severe than the unfavourable "
                f"limit {other.limit} at line {other.line}",
            )


@dataclass(frozen=True)
class Verdict:
    """The judgement of every hour of the frame, for one sport."""

    # NOT_JUDGED (-1), FAVOURABLE (0), CAUTION (1) or UNFAVOURABLE (2), for each row.
    level: NDArray[np.int8]
    # The rule_ids that set the level: for each row, those at the level it got (none for
    # favourable and not judged), in the order of the seed.
    deciding_rules: list[tuple[str, ...]]
    # The rule_ids that apply to the row and could not be judged, in the order of the seed.
    unjudged_rules: list[tuple[str, ...]]

    def level_names(self) -> list[str | None]:
        return [LEVEL_NAMES[int(level)] for level in self.level]


@dataclass(frozen=True)
class Judgement:
    verdicts: dict[str, Verdict]  # by sport
    # Hours where WBGT had every input and the solver still did not converge (0 when model A
    # is judged, which does not compute it).
    wbgt_not_converged: int


def _column(frame: Mapping[str, ArrayLike], name: str) -> NDArray[Any]:
    try:
        return np.asarray(frame[name])
    except KeyError:
        raise ValueError(f"the frame has no column {name!r}") from None


def _floats(frame: Mapping[str, ArrayLike], name: str) -> NDArray[np.float64]:
    """A column as floats; a null (None or NaN) is NaN."""
    return np.asarray(_column(frame, name), dtype=float)


def compute_variables(
    frame: Mapping[str, ArrayLike], needed: set[str]
) -> tuple[dict[str, NDArray[np.float64]], int]:
    """The rule variables in `needed`, for each row of `frame`, and the WBGT hours that did
    not converge. A null input gives a NaN variable."""
    variables: dict[str, NDArray[np.float64]] = {}
    not_converged = 0
    if "wbgt_c" in needed:
        heat = wbgt(
            _floats(frame, "temperature_c"),
            _floats(frame, "relative_humidity_pct"),
            _floats(frame, "surface_pressure_hpa"),
            _floats(frame, "wind_speed_kmh"),
            _floats(frame, "shortwave_radiation_wm2"),
            _floats(frame, "direct_radiation_wm2"),
            _floats(frame, "latitude"),
            _floats(frame, "longitude"),
            _column(frame, "valid_at"),
        )
        variables["wbgt_c"], not_converged = heat.values, heat.not_converged
    if "us_aqi" in needed:
        variables["us_aqi"] = us_aqi(
            _column(frame, "city_id"),
            _column(frame, "valid_at"),
            _floats(frame, "pm2_5_ugm3"),
            _floats(frame, "pm10_ugm3"),
            _floats(frame, "ozone_ugm3"),
            _floats(frame, "nitrogen_dioxide_ugm3"),
            _floats(frame, "sulphur_dioxide_ugm3"),
            _floats(frame, "carbon_monoxide_ugm3"),
        ).values
    if "wind_chill_c" in needed:
        variables["wind_chill_c"] = wind_chill_c(
            _floats(frame, "temperature_c"), _floats(frame, "wind_speed_kmh")
        )
    for raw in ("precipitation_mm", "uv_index", "wind_speed_kmh", "wind_gusts_kmh"):
        if raw in needed:
            variables[raw] = _floats(frame, raw)
    return variables, not_converged


def _heat_regions(frame: Mapping[str, ArrayLike]) -> NDArray[np.float64]:
    regions = _floats(frame, "acsm_heat_region")
    bad = ~np.isin(regions, (1.0, 2.0, 3.0))
    if bad.any():
        row = int(np.flatnonzero(bad)[0])
        raise ValueError(
            f"acsm_heat_region must be 1, 2 or 3 for a heat rule: row {row} "
            f"(city {_column(frame, 'city_id')[row]!r}) has {regions[row]}"
        )
    return regions


def judge(frame: Mapping[str, ArrayLike], ruleset: RuleSet, model: str) -> Judgement:
    """Judge every row of `frame` for each sport with the rules of `model` ("A" or "B").

    `frame` is a columnar table, equal-length arrays: `city_id` and `valid_at` (UTC, on the
    hour), the columns the model's rules take as `inputs`, and, for WBGT, the city's
    `latitude` and `longitude`, and for a rule by heat region its `acsm_heat_region`
    (that is, `fct_forecast_hourly` joined to `dim_endurance_city`). Rows of one city must
    be hourly series, which the air quality's windows need; a missing hour is a gap, not a
    shift. Model A needs only its own columns.
    """
    rules = ruleset.for_model(model)
    sizes = {len(np.asarray(column)) for column in frame.values()}
    if len(sizes) != 1:
        raise ValueError(f"the frame's columns differ in length: {sorted(sizes)}")
    rows = sizes.pop()
    variables, not_converged = compute_variables(frame, {rule.variable for rule in rules})
    # The regions are read, and checked, only when a rule is by region: model A needs no column
    # of them. Otherwise no row has one, and no rule asks.
    by_region = any(rule.heat_region != "all" for rule in rules)
    regions = _heat_regions(frame) if by_region else np.full(rows, np.nan)
    verdicts = {sport: _judge_sport(rules, sport, variables, regions, rows) for sport in SPORTS}
    return Judgement(verdicts=verdicts, wbgt_not_converged=not_converged)


def _judge_sport(
    rules: tuple[Rule, ...],
    sport: str,
    variables: Mapping[str, NDArray[np.float64]],
    regions: NDArray[np.float64],
    rows: int,
) -> Verdict:
    rule_ids = list(dict.fromkeys(rule.rule_id for rule in rules if rule.sport in (sport, "all")))
    unfavourable = np.zeros((len(rule_ids), rows), dtype=bool)
    caution = np.zeros((len(rule_ids), rows), dtype=bool)
    unjudged = np.zeros((len(rule_ids), rows), dtype=bool)
    for index, rule_id in enumerate(rule_ids):
        mine = [r for r in rules if r.rule_id == rule_id and r.sport in (sport, "all")]
        value = variables[mine[0].variable]
        judged = ~np.isnan(value)
        applies = np.zeros(rows, dtype=bool)
        for rule in mine:
            if rule.heat_region == "all":
                applies_here = np.ones(rows, dtype=bool)
            else:
                applies_here = regions == float(rule.heat_region)
            applies |= applies_here
            reached = applies_here & judged & COMPARATORS[rule.comparator](value, rule.limit)
            if rule.severity == "unfavourable":
                unfavourable[index] |= reached
            else:
                caution[index] |= reached
        unjudged[index] = applies & ~judged

    any_unfavourable = unfavourable.any(axis=0)
    any_unjudged = unjudged.any(axis=0)
    level = np.where(
        any_unfavourable,
        UNFAVOURABLE,
        np.where(any_unjudged, NOT_JUDGED, np.where(caution.any(axis=0), CAUTION, FAVOURABLE)),
    ).astype(np.int8)
    deciding = [
        tuple(
            rule_id
            for index, rule_id in enumerate(rule_ids)
            if (unfavourable if code == UNFAVOURABLE else caution)[index, row]
        )
        if code in (CAUTION, UNFAVOURABLE)
        else ()
        for row, code in enumerate(level.tolist())
    ]
    unjudged_ids = [
        tuple(rule_id for index, rule_id in enumerate(rule_ids) if unjudged[index, row])
        for row in range(rows)
    ]
    return Verdict(level=level, deciding_rules=deciding, unjudged_rules=unjudged_ids)
