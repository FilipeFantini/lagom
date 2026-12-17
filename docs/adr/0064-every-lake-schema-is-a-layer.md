# ADR-0064 — Every lake schema is a layer: the endurance verdicts move to gold

- **Status:** Accepted
- **Date:** 2026-12-16
- **Decided by:** the operator, in conversation on 2026-12-16: the lake
  follows the medallion layers, and the verdicts go to gold.
- **Amends:** [ADR-0058](0058-the-endurance-rule-set.md), decision 9: where
  its two tables live and their names. What is kept, and for how long, stands.

## Context and problem

The lake has bronze (dlt's loads), silver and gold (dbt's models), and `seeds`
(dbt's reference tables, ADR-0058 decision 1). The endurance rule engine's
verdicts, written by the Python asset `endurance/verdicts`, went to a fifth
schema, `endurance`. No decision chose it: it was chosen while implementing
ADR-0058 (#193), and nothing checked it. dbt's own nodes cannot leave the
layers, because `macros/generate_schema_name.sql` stops a node with no layer,
but a Python asset, a dbt source and a dlt dataset name their schema
themselves.

The verdicts are computed from gold (`fct_forecast_hourly`,
`dim_endurance_city`) and the rule seed, and gold models read them. They are
business output: gold.

## Requirements and constraints

- Gold models read the tables through a dbt source; the source moves with them.
- `verdict_kept` is permanent, so the move cannot lose a row, and it happens in
  prod with no manual step ([ADR-0060](0060-one-environment-merge-to-prod.md)).
- No schema outside the layers again, checked by a test, not by memory.

## Decision

1. **The lake's schemas are bronze, silver, gold and `seeds`, and no other.**
   A table written by Python goes in the layer its data belongs to.
2. **The verdicts are gold:** `gold.endurance_verdict_by_issue` (was
   `endurance.verdict_hourly`) and `gold.endurance_verdict_kept` (was
   `endurance.verdict_kept`). A table written by Python in gold is named for
   its project, without the `dim_` or `fct_` prefix, which belongs to dbt's
   models and their enforced contracts. `by_issue` sets it apart from the
   model `fct_endurance_verdict_hourly`, which holds only each city's newest
   issue.
3. **The move is one transaction, done by the first live run after the
   change.** The verdict step copies both tables into gold, compares the
   counts and drops the schema `endurance`, or changes nothing. Gold tables
   that already hold rows while `endurance` still exists stop the step: it
   does not choose between the two. The move's code is removed once prod has
   run it.
4. **`test_lake_schemas.py` holds every place a schema is named:** the dbt
   project and its sources and models, each source's dlt dataset, and every
   Python constant whose name ends in `_SCHEMA`. The only exception is the old
   name the move reads, until the move is removed.

## Consequences

- The Atlas and the gold models are unchanged: they read the same columns
  through the source, under its new name.
- The source's freshness check reads the new table. Between the deploy and the
  first live run (every two hours, at :20) the table does not exist yet, so the
  deploy is timed for the half hour before a live run.
- `lake_maintenance` trims `endurance_verdict_by_issue`; until the move, it
  finds no such table, which it already treats as "no live run yet".

## Risks, cost, and reversal

- **Risk: the move fails in prod.** The transaction rolls back, the step
  fails loudly with a Telegram message, and the next run tries again; the old
  tables stay readable. Tested on a local DuckLake: a failure injected before
  the commit leaves the old tables whole and gold empty.
- **Cost:** none in money. The copy rewrites a few MB of Parquet once; the old
  files go with the snapshots that reference them, after 7 days.
- **Reversal:** a new decision and the same move in the other direction.

## Notes after acceptance

- **2026-12-16 — moved.** The live run of 22:20 UTC moved 16,054,864 rows
  into `gold.endurance_verdict_by_issue` and 630,112 into
  `gold.endurance_verdict_kept`, and dropped the schema `endurance`; every
  later run found nothing to move. The move's code, its tests and the
  exception in `test_lake_schemas.py` were removed on 2026-12-17, so no
  schema outside the layers is named anywhere.
