"""The ACSM heat-region seed and the cities' Koppen classes (ADR-0058)."""

import csv
from pathlib import Path

from lagom_orchestration.endurance.rules import REPO

SEEDS = REPO / "data" / "warehouse" / "seeds"

# The 30 classes of the legend of Beck et al. (2023, Scientific Data 10, 724).
LEGEND = set(
    "Af Am Aw BWh BWk BSh BSk Csa Csb Csc Cwa Cwb Cwc Cfa Cfb Cfc Dsa Dsb Dsc Dsd "
    "Dwa Dwb Dwc Dwd Dfa Dfb Dfc Dfd ET EF".split()
)


def read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_the_heat_region_seed_has_each_class_once_with_the_operators_mapping() -> None:
    rows = read(SEEDS / "endurance_acsm_heat_regions.csv")
    regions = {row["koppen_class"]: int(row["acsm_heat_region"]) for row in rows}

    assert len(rows) == len(regions) == 30
    assert set(regions) == LEGEND
    assert {c for c, r in regions.items() if r == 3} == {"Af", "Am", "Aw", "Cfa", "Cwa", "BWh"}
    assert {c for c, r in regions.items() if r == 1} == {"Cfb", "Cfc"}
    assert {c for c, r in regions.items() if r == 2} == (
        LEGEND - {"Af", "Am", "Aw", "Cfa", "Cwa", "BWh"} - {"Cfb", "Cfc"}
    )


def test_every_city_has_a_class_of_the_legend_and_so_a_region() -> None:
    cities = read(REPO / "data" / "sources" / "open_meteo" / "cities.csv")
    seeded = {row["koppen_class"] for row in read(SEEDS / "endurance_acsm_heat_regions.csv")}

    assert len(cities) == 203
    assert {city["koppen_class"] for city in cities} <= LEGEND
    assert {city["koppen_class"] for city in cities} <= seeded
