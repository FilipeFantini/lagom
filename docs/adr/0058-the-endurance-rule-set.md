# ADR-0058 — The endurance rule set: limits with sources, one engine, and what is kept

- **Status:** Accepted, by the operator in conversation on 2026-12-02, from
  the two rounds of decisions recorded in
  [#174](https://github.com/FilipeFantini/lagom/issues/174) and the sources
  this record cites. The rule engine and the seeds are built in the pull
  request that adds this record; the stored verdicts and their gold are built
  in the same one, in a second step.
- **Amended by:** [ADR-0064](0064-every-lake-schema-is-a-layer.md): decision 9's
  tables live in gold, as `endurance_verdict_by_issue` and `endurance_verdict_kept`.
- **Date:** 2026-12-02
- **Decided by:** the operator, in conversation on 2026-12-02: a healthy,
  recreational adult who is not acclimatized; heat by WBGT; air quality by
  the US AQI hour by hour; cold by wind chill; three levels per hour; the
  mapping of climates to ACSM heat regions; and the retention below.
- **Amends:** [ADR-0057](0057-outdoor-endurance-monitor.md), decision 5: the
  derived indices are WBGT, the US AQI and wind chill, computed by the
  engine; UTCI is dropped, and WBGT is computed by `thermofeel` at run time
  instead of by our own numpy. The *pythermalcomfort in the image*
  alternative stays rejected: thermofeel is pure numpy and 35 KB. Decision 4
  gains the retention rule of decision 9 here.

## Context and problem

ADR-0057 decided that one rule engine applies one rule set to three inputs
(model A, conventional variables; B, all variables; C, B's variables
reconstructed by PCA) and that the rules are a versioned seed with a limit,
sport, severity and citation per rule. It did not choose the limits. Model B
is "the operational reference", so each of its limits needs a source a reader
can open, and the choices that no source makes (wind, how a table's tiers
become three levels) need an owner. The pages recommend; they do not
guarantee safety, so the audience and the way doubt is shown also need
deciding.

## Requirements and constraints

- Every limit cites a primary source; where none exists the record says so and
  the operator decides.
- The audience is a healthy, recreational adult who is not acclimatized. Where
  a source gives tiers, the rule takes the most conservative one that applies
  to the general population, not to sensitive groups or trained athletes.
- Three levels per hour, favourable, caution and unfavourable. An hour is
  favourable only when no rule fires, so phase 3's False Favourable Rate
  stays binary.
- One implementation for A, B and C. Open-Meteo gives no longwave radiation,
  no soil or surface temperature, and the forecast's air quality ends two
  days before its weather.
- Memory: the engine runs in the 1 GiB of a run, next to dbt.
- A verdict is reproducible: the rule set it came from is named.
- R2's free 10 GB is for the whole account ([ADR-0057](0057-outdoor-endurance-monitor.md)).

## Alternatives considered

**UTCI for cold and heat** (ADR-0057's first idea). UTCI needs longwave
radiation, which Open-Meteo does not provide, and it models a person
walking, not an athlete. For endurance exercise in the cold, the risk is
frostbite of exposed skin, which wind chill measures and Environment Canada
tiers. UTCI would also count heat twice beside WBGT.

**ACSM's fit, acclimatized tiers** (27.9, 30.1 and 32.3 °C, the figures often
quoted). They are for trained, acclimatized athletes; the audience is not.
Table 7's column for *nonacclimatized, unfit, high-risk individuals* is the
conservative one, and has bands by climate category, which the cities' climate
gives.

**Heat from air temperature alone for model A.** No source defines exercise
heat risk from air temperature alone. A judging a rule it cannot compute, or
one invented to fill the gap, would make the A × B comparison measure our
invention. A applies the rules whose inputs are conventional; heat is B's.

**The European AQI as the air rule.** The EEA's bands (revised in 2024 to the
WHO 2021 guidelines, hourly) were compared. Its general-population advice,
"reducing intense activities outdoors" from *Poor*, starts at PM2.5 above
50 µg/m³ an hour, which agrees with EPA's *Unhealthy* from 55.5 µg/m³ and
supports the unfavourable limit. EPA's index carries a message for everyone
at each level and the NowCast, which gives an hourly value from the EPA's
own method; so it decides, and the pages show `european_aqi` as context.

**Open-Meteo's `us_aqi` column.** It cannot be computed on model C's
reconstruction, and its averaging is Open-Meteo's. The engine computes the
index from the concentrations, so all three models are judged alike.

**A rule table in the engine's code.** The rules would be invisible to the
warehouse and the pages. A seed is versioned with the repository, read by
both, and shown with its citations.

**Keeping every issue of every forecast for ever,** or **keeping only each
hour's final verdict.** See decision 9.

## Decision

1. **The rule set is a dbt seed,** `data/warehouse/seeds/endurance_rules.csv`:
   one row for each rule, sport, heat region and severity, with the variable,
   comparator, limit, the raw columns the variable is computed from
   (`inputs`), the citation, its URL and a note. Another seed,
   `endurance_acsm_heat_regions.csv`, maps each Köppen class to an ACSM
   region. Both have explicit column types in `dbt_project.yml` and tests in
   `_seeds.yml`, and live in a schema of their own, `seeds`.

2. **The rules.**

   | Rule | Caution | Unfavourable | Source |
   |---|---|---|---|
   | Heat: WBGT, all sports | above 18.3 / 17.0 / 15.0 °C in regions 3 / 2 / 1 | above 27.8 / 26.5 / 24.5 °C | ACSM Expert Consensus Statement on Exertional Heat Illness (Roberts et al., *Curr Sports Med Rep* 22(4):134-149, 2023), Table 7, column *Training and noncontinuous activity, nonacclimatized, unfit, high-risk individuals*: "Increased risk" and "Cancel exercise or competition" |
   | Air: US AQI | above 100 | above 150 | US EPA, *Technical Assistance Document for the Reporting of Daily Air Quality - the AQI*, May 2024, Tables 5 and 6 |
   | Cold: wind chill | at or below -10 °C | at or below -28 °C | Environment and Climate Change Canada, *Wind chill and the Wind Chill Index* |
   | Rain | above 2.5 mm/h | above 7.6 mm/h | AMS *Glossary of Meteorology*, "Rain" (moderate 0.26-0.76 cm/h, heavy above) |
   | UV index | 8 or more | none | US EPA, *UV Index Scale* (after WHO): "Extra protection needed" |
   | Wind, running | mean 20 km/h or more | mean 41 or more, or a gust of 52 or more | Hong Kong Observatory, *Beaufort Wind Scale*: force 4 at 20, force 6 at 41, force 7 at 52 |
   | Wind, cycling | mean 20 or more, or a gust of 41 or more | mean 41 or more, or a gust of 52 or more | as above |

   ACSM's table prints bands 0.1 °C apart (for region 3, "Increased risk" is
   18.4-22.2 and "Cancel" 27.9-30.0), so each limit is the upper bound of the
   band below with a strict comparison: a continuous value between two printed
   bands falls in the upper one. No sport body publishes wind limits: the
   mapping of the Beaufort scale to levels is the project's, by the
   operator's decision. Caution means discomfort, not risk, and cycling
   counts gusts earlier because crosswinds unbalance a rider. Open-Meteo's
   wind is at 10 m, as the scale's. Its `precipitation` includes the water of
   snow, and the rain rule counts it. Pollen is shown on the pages, not a
   rule: it is null outside Europe and matters to allergic people only.

3. **Heat by WBGT, by Liljegren et al. (2008) through thermofeel 2.3.0.** It
   is ECMWF's library (Apache-2.0, numpy only, 35 KB) and solves the energy
   balance of a globe and a wet bulb from temperature, humidity, pressure,
   10 m wind, shortwave and direct radiation and the sun's angle. The sun's
   angle is computed in numpy from latitude, longitude and time, at the
   middle of the preceding hour, because Open-Meteo's radiation is that
   hour's mean. A WBGT that does not converge is not a number: the hour is
   "not judged", and the count is reported.

4. **The ACSM region comes from the Köppen class,** after note c of Table 7
   ("humid subtropical and hot desert climates best fit in category 3 and
   marine cooler climates in category 1"), with tropical climates added to
   category 3 by the operator: region 3 for Af, Am, Aw, Cfa, Cwa and BWh;
   region 1 for Cfb and Cfc; region 2 for every other class. The class of
   each of the 203 cities is a column of the city seed, read from the map of
   Beck et al. (2023) at 1 km; the dimension joins the region, and a test
   fails if a class is missing from the seed. The new column meets the city
   table's frozen contract in the lake, chosen by the operator over evolving
   that table or resetting it by hand: when the columns the code declares
   differ from those dlt recorded, the run rebuilds the city table alone
   (dlt's `drop_resources` refresh) and then loads as usual. The table holds
   only `cities.csv` and is replaced on every run, so nothing is lost; rows
   with an undeclared column are still refused.

5. **Cold by wind chill only,** the 2001 JAG/TI formula. It is defined for air
   at or below 10 °C and wind at or above 4.8 km/h; outside that the engine
   counts no wind cooling (it returns the air temperature). That is the
   project's choice: no cold rule fires above -10 °C, and below 4.8 km/h the
   formula has no meaning.

6. **Air quality by the US AQI, hour by hour.** The engine converts µg/m³ to
   the breakpoints' units at 25 °C and 1 atm; PM2.5 and PM10 by EPA's PM
   NowCast (12 hours, weights from the window's range, at least 0.5, 2 of
   the last 3 hours valid); ozone and CO as the mean of the hour and the 7
   before (EPA's own ozone NowCast needs a two-week regression the forecast
   does not have, and the 8-hour mean is what the 8-hour breakpoints are
   defined on); NO2 and SO2 as the hour's value. It truncates as the TAD says,
   interpolates (Equation 1), rounds, and takes the largest sub-index. Above
   the 8-hour ozone table (0.200 ppm) or the 1-hour SO2 table (304 ppb) the
   TAD does not define the index from these values (footnotes 2 and 3); the
   sub-index is the lowest the TAD guarantees, 301 and 200, flagged as a lower
   bound. A pollutant that cannot be computed, or an incomplete window,
   leaves the hour not judged: the largest of the other five would hide it.

7. **The level of an hour.** For one city, sport and model, from the rules
   that apply (the sport matches or is `all`; the heat region is the city's
   or `all`): `unfavourable` if any judged rule reaches its unfavourable
   limit, whatever is unjudged; else, if any rule is unjudged, the level is
   null, never favourable; else `caution` if any judged rule reaches its
   caution limit, else `favourable`. The verdict also names the rules that set
   the level and those left unjudged, so a page can say why. Null inputs
   (the air quality's last two days) make their variables unjudged through the
   same path: no fill, no default.

8. **Models and version.** B has every rule. A has the rules whose `inputs`
   are all in {temperature, precipitation, wind speed, wind gusts}, read off
   the seed, not configured: today wind chill, rain, wind and gusts. Model C
   will judge B's rules on reconstructed inputs. `rule_version` is the first
   12 hex characters of the SHA-256 of the rules file's bytes, so any edit is a
   new version and there is nothing to remember to bump.

9. **Retention of verdicts,** chosen by the operator over "final only" and
   "every issue for ever". The verdicts of every forecast issue are kept for
   the forecasts' own retention (30 days in prod, 7 in staging). Permanently
   kept, for each hour, are its *final* verdict (from the newest issue at or
   before the hour) and its *day-before* verdict (from the newest issue at or
   before 24 hours earlier), each with the input values and `rule_version`.
   That is what the pages and phase 3 need to compare what was recommended
   with what was observed, and it is bounded: one row for each city and hour,
   twice.

   *How the kept verdicts are written.* Issues only grow, so each run of the live job stores
   its issue and replaces, in `endurance.verdict_kept`, the `final` verdict of every hour at
   or after the issue and the `day_before` verdict of every hour at or after the issue plus 24
   hours. An hour before the issue is not in it, so it keeps the last issue at or before it,
   and no job has to close an hour once it has passed. An issue never replaces a kept row of a
   newer one, so storing an old issue late cannot move an hour back. The verdicts of every
   issue are in `endurance.verdict_hourly`, which `lake_maintenance` trims to the forecasts'
   retention; it never touches `verdict_kept`.

## Consequences

**Positive.** Every limit can be opened at its source, and every verdict names
the version of the limits. A and B differ only by the rules A cannot compute,
so A × B measures the extra variables and nothing else. The engine is pure
functions over arrays, tested without a lake or a clock.

**Negative, and what it costs.**

- **thermofeel joins the image** (and numpy, which was not in it): a pinned
  dependency whose output the tests pin, so an upgrade is a decision. The
  test-only pythermalcomfort, with numba, stays in the dev group.
- **The wind mapping is ours.** No source stands behind 20 and 41 km/h as
  levels; the pages must say so.
- **Heat is a model-B rule only.** A has no heat, so on a hot day A says
  favourable where B says unfavourable; that difference is the finding, but
  A is not a model of heat.
- **The seed's `rule_version` changes with a comma.** A reformat is a new
  version; it is harmless and honest.

## Risks, cost, and reversal

- **NowCast is defined for observed series.** Applied to a forecast it is our
  assumption, and the pages say so. Its 12-hour memory also makes the first
  hours of a series, and any gap, not judged.
- **Radiation as an hourly mean** is given to a solver written for an
  instant, with the sun at the middle of the hour: a sunrise or sunset hour is
  approximate, which is smaller than the error of the forecast's radiation.
- **The Köppen class is a 1 km pixel,** not the city: three cities on water
  took the nearest land pixel. A city on the edge of two classes can sit on
  the wrong side of region 1 or 3.
- **The ACSM statement carries a correction notice** about its consensus
  process; its Table 7 is the best published map from WBGT to action for a
  non-acclimatized person, not a safety guarantee. The pages recommend; they do
  not prescribe.
- **Storage.** Keeping every issue's verdict for ever would be about 3 GB a
  year, which R2's free 10 GB cannot hold beside the lake; decision 9 keeps
  two verdicts for each city and hour, a small fraction of that.
- **Cost:** none in money.
- **Reversal.** Each limit is a row: changing it is a commit and a new
  `rule_version`. Dropping the engine means deleting `lagom_orchestration/
  endurance/`, the two seeds and the dimension's two columns (additive,
  [protocol 16.3](../engineering-protocol.md#163-data-contracts-and-schema-evolution)).

**Reconsider when** the operator wants another audience (trained or
acclimatized athletes: Table 7 has columns for them), a sport body publishes
wind limits, EPA or the EEA revises the index, or Open-Meteo adds longwave
radiation (UTCI could then be compared, not added).

Sources, as read for the decisions of 2026-12-02 (issue #174): the ACSM
statement's Table 7, the EPA TAD of May 2024 (its tables and NowCast section
are what the engine implements, and its worked example is a test),
Environment and Climate Change Canada's wind chill page (dated 2025-12-16),
the AMS glossary, EPA's UV index page, the Hong Kong Observatory's Beaufort
scale, and the EEA's index description.
