# ADR-0062 — Healthchecks.io watches the platform; the pipelines report to Telegram

- **Status:** Accepted
- **Date:** 2026-12-16
- **Decided by:** the operator, in conversation on 2026-12-16:
  - Healthchecks.io e-mails only when the node or the cluster stops, and
    nothing about it changes when a project or a job is added;
  - the pipelines report to Telegram: a failure at once, the successes in
    one daily summary.
- **Supersedes:** [ADR-0059](0059-observability-every-stage-and-the-node.md),
  decision 3 (one Healthchecks.io check per job). It was built and never
  merged (#224, closed).
- **Amends:**
  - [ADR-0033](0033-dagster-alerts-through-healthchecks.md): its two sensors
    no longer call Healthchecks.io. The failure sensor sends to Telegram, and
    the heartbeat after `usgs` is gone.
  - [ADR-0061](0061-alerts-from-grafana-to-telegram.md): decision 4 is built
    as a Watchdog rule. In decision 5, a failed run is sent by Dagster itself,
    not by a Grafana rule on metrics. The push to VictoriaMetrics stays
    planned, for dashboards.

## Context and problem

Every Dagster failure went to one Healthchecks.io check named after `usgs`.
Its subject named the wrong job, and a later `usgs` success cleared another
job's failure. ADR-0059 answered with one check per job. The operator does
not want that: every new job would need a check created by hand. The
operator wants Healthchecks.io for one thing only, the platform going silent.
Pipeline news belongs in the chat where Grafana already sends infrastructure
alerts.

## Requirements and constraints

- Adding a project or a job changes nothing outside Git.
- The dead-man's switch stays outside the node, and it alarms when nothing on
  the node can.
- A failure message says which job failed and why, as the Healthchecks.io
  body did: the error, redacted and cut to size.
- No new resident process: the node's budget
  ([Platform](../platform.md#resource-budget)).

## Alternatives considered

- **One check per job (ADR-0059, decision 3).** Rejected by the operator: a
  check to create for every job.
- **Pipeline failures as Grafana rules on run metrics (ADR-0061, decision 5).**
  A rule fires on a number. It cannot carry the error text, which is what the
  operator reads first. The metrics remain useful for dashboards and stay
  planned for them (#202).
- **Healthchecks.io pinged by a CronJob on the node.** It would show the
  cluster alive while Grafana or VictoriaMetrics is down. A Watchdog sent by
  Grafana proves the alert path itself works.

## Decision

1. **Watchdog.** Grafana evaluates a rule that always fires
   (`vector(1)` on VictoriaMetrics). A route sends it only to a webhook
   contact point, the Healthchecks.io check's ping URL, every 5 minutes. When
   the node, the cluster, Grafana or VictoriaMetrics stops, the pings stop and
   Healthchecks.io e-mails. A failed query puts the rule in Error, which
   sends no ping. The *Overview* alert list hides it (`severity: none`).
2. **One check.** The existing check (`lagom-usgs-prod`) becomes the
   platform's. The operator changes its schedule in the console once: a
   *Simple* 5-minute period with a 10-minute grace, and optionally a rename.
   Its URL is sealed for Grafana as `grafana-healthchecks` in `observability`.
3. **A failed run goes to Telegram,** sent by Dagster's failure sensor to the
   bot that Grafana uses, at once: the job, the run ID and the error, redacted
   and cut to Telegram's limit.
4. **A daily summary of runs goes to Telegram.** For each job: the successes
   and failures of the last 24 hours, and the last success. A job with no
   success in 24 hours is named first. A sensor sends it once a day, with no
   run Pod.
5. **Dagster stops calling Healthchecks.io.** `HEARTBEAT_URL` stays in prod's
   values only until the image that no longer reads it is deployed, so no
   deploy is left without an alarm. Then it is removed with its Secret
   (done on 2026-12-16, once the new image ran).

## Consequences

**Positive.** A new job reports with no step outside Git. The e-mail from
Healthchecks.io now means one thing: the platform is silent. Failures name
the right job.

**Negative, and what it costs.**

- The bot's token is in two namespaces, `observability` and `prod`. A leak
  lets someone post as the bot, and a revoke in BotFather ends it
  (ADR-0061).
- A job that stops being scheduled, with no failure, shows only in the daily
  summary, up to a day late. The summary names every job in `Definitions`, so
  a silent one is visible.

## Risks, cost, and reversal

If Telegram is unreachable, the failure sensor's tick fails and shows in
Dagster. The Watchdog does not depend on Telegram. To reverse, revert the
change: the check's URL is unchanged, so its old cron schedule can be put
back in the console.
