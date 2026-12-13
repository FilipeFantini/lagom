# ADR-0061 — Alerts from Grafana to Telegram

- **Status:** Accepted
- **Date:** 2026-12-13
- **Decided by:** the operator, in conversation on 2026-12-13:
  - alerts go to Telegram, sent by Grafana Alerting; Grafana becomes the alert
    engine, no longer a viewer only;
  - Healthchecks.io stays only as the external dead-man's switch, which
    reports the node going silent through its own Telegram integration, with
    no token in the cluster;
  - Telegram over e-mail through SMTP, weighed by the operator: a leaked bot
    token lets someone send messages as the bot and nothing more, and a
    revoke in BotFather ends it;
  - the bot's credentials are sealed by the operator, as the SealedSecret
    `grafana-telegram` in `observability`.
- **Amends:**
  - [ADR-0059](0059-observability-every-stage-and-the-node.md): its
    requirement "Alerts by e-mail, no notification token in the cluster", its
    rejection of alternative F (Telegram), and decisions 3, 5 and 8 (below).
  - [ADR-0033](0033-dagster-alerts-through-healthchecks.md): its check stays
    as built until the next change moves job failures to Grafana (decision 5);
    from then on Healthchecks.io holds only the dead-man's switch.
- **Revisits:** [ADR-0018](0018-pipeline-heartbeat.md)'s rejection of Grafana
  for having "no way to reach a person": with a contact point, it has one.

**2026-12-13 amendment: Healthchecks.io keeps e-mail, and the message is HTML.**
Decided by the operator in conversation on 2026-12-13, after the first alerts
reached the chat. The decisions below are left as accepted; these replace them
where they differ.

- **Healthchecks.io alarms by e-mail, not Telegram** (decision 4). The operator
  does not add its Telegram integration: each signal reaches the operator once,
  by one channel. Grafana's chat carries what the cluster sees; Healthchecks.io's
  e-mail carries what only an outside observer sees, the node or Grafana going
  silent. Until decision 5 is built, the check's `/fail` still e-mails a failed
  run, which Grafana does not alert on yet, so the two do not repeat each other.
- **The message uses Telegram's HTML mode** (decision 2). The first message,
  Grafana's no-data alert while the metrics were not collected yet, printed the
  rule's `summary` with its labels blank, and the plain-text layout was hard to
  read. The rule's name is bold, the summary follows, then severity and start
  time in italics and a short *Open in Grafana* link. A no-data or query-error
  alert gets its own sentence naming the rule, not the rule's `summary`. Every
  value goes through the template's `html` escape.

## Context and problem

[ADR-0059](0059-observability-every-stage-and-the-node.md) planned a metrics
stack in the cluster with Grafana as a viewer, and kept every alarm on
Healthchecks.io by e-mail so that no notification token would enter the
cluster. That leaves the node's own failures without an alarm: memory running
out on a node without swap, a disk filling with WAL that cannot be archived, a
container killed for memory, a Pod that keeps restarting, an Argo CD
Application that stops syncing. The panel would show them to someone who
looks; nobody is told.

Healthchecks.io cannot carry these. It alarms on a missing or failed ping, so
every condition would need code in the cluster that evaluates it and pings,
which is an alert engine written by hand. Grafana already evaluates queries
against VictoriaMetrics, and its alerting sends notifications; what stopped it
was the token, and the operator has now accepted one.

## Requirements and constraints

- **A push on the phone,** readable at a glance: what fired, how severe, which
  object, the value, and a link to the panel.
- **One engine for every alert in the cluster,** so infrastructure now and
  pipeline results next are written, grouped and silenced the same way.
- **The node's silence is reported from outside,** because an engine on the
  node goes silent with it.
- **Least exposure for the credential:** sealed in Git, read by one Pod, never
  logged, and revocable in one step.
- **Everything from Git:** rules, contact point and notification policy are
  files; nothing edited in Grafana's UI persists.
- **The memory budget:** no new resident process for alerting.

## Alternatives considered

**A. Grafana Alerting to Telegram.** Grafana evaluates rules written in
PromQL against VictoriaMetrics, every minute, and sends to a Telegram bot. No
new process: alerting runs inside the Grafana Pod. The token is the bot's: a
leak lets someone post as the bot to chats it is in, and BotFather revokes
it. **Chosen.**

**B. E-mail through SMTP, with a transactional provider.** The message lands
where the operator already reads alarms. Rejected by the operator: the SMTP
credential sends mail from the domain, so a leak can send phishing as
`ofantini.com`; it needs SPF and DKIM records in the zone; and an e-mail is
read later, not pushed.

**C. ntfy.** A push app with a free public server. Rejected: on the public
server the topic name is the credential, and whoever learns it reads every
alert as well as sends; a server of our own is another resident process.

**D. A Discord webhook.** Rejected: the webhook URL is a credential of the
same reach as a bot token, and it needs a Discord server only for this.

**E. A Telegram sender in Dagster's code location.** Rejected: it would see
only the pipeline, not the node; it would go down with Dagster, which is
among the things to watch; and it would be an alert engine in Python, beside
the one Grafana has.

**F. vmalert and Alertmanager.** VictoriaMetrics' rule evaluator and
Prometheus' notifier, with rules in plain Prometheus files that `promtool`
tests. Rejected for now: two more resident processes and their memory, for
what the Grafana Pod already does. The trade-off accepted: Grafana's rule
files are its own format, and their queries are checked by extracting them,
not by `promtool test rules`.

## Decision

1. **Grafana is the alert engine.** Its rules, the contact point and the
   notification policy are provisioned from
   [`infra/grafana/`](../../infra/grafana/); its database is an `emptyDir`, so
   nothing made in the UI survives a restart. Each rule states its threshold
   and the reason for it beside the query.
2. **One contact point, Telegram.** The bot token and the chat ID come from
   the Secret `grafana-telegram` (keys `bot-token` and `chat-id`) into
   Grafana's environment, and the contact point reads them with `$__env{…}`;
   no value is in Git. One message per group: firing or resolved, severity,
   the rule, the object, the value and a link to the panel; in English, like
   everything the repository holds. Resolved messages are on. Alerts group by
   rule, so one message lists every object a rule fires for; a group that
   keeps firing repeats every 4 hours.
3. **What alerts in this change, the infrastructure:** node memory available
   low, root disk usage high, a container killed for memory, a Pod restarting
   repeatedly, a resident Deployment, StatefulSet or DaemonSet not fully
   available, an Argo CD Application not Synced or not Healthy, a scrape
   target down, and prod's Postgres down. A rule that cannot be evaluated, or
   whose metric disappears, fires Grafana's own error or no-data alert to the
   same chat, unless the rule's comment says why no series means healthy.
4. **Healthchecks.io is the dead-man's switch.** It is the only part outside
   the node, so it is what reports the node, or Grafana, going silent. In this
   change it is the existing check, pinged after each successful `usgs` run
   ([ADR-0033](0033-dagster-alerts-through-healthchecks.md)); the operator
   adds Healthchecks.io's own Telegram integration to it, which needs no token
   in the cluster.
5. **What alerts in the next change, the pipeline.** ADR-0059 decision 7 is
   built: a sensor pushes every finished run's results to VictoriaMetrics
   (status, duration, rows, watermark, last success, per project, job, stage
   and asset). Rules on them alert on a failed run per job and on an asset
   older than its schedule allows, through this contact point. Then the
   failure sensor's `/fail` ([ADR-0033](0033-dagster-alerts-through-healthchecks.md),
   decision 3) is retired, and the check keeps only its dead-man's ping. Not
   built here.

**Amendments to [ADR-0059](0059-observability-every-stage-and-the-node.md).**

- *Requirement "Alerts by e-mail, no notification token in the cluster":*
  alerts go to Telegram from Grafana; one token, the bot's, is in the cluster,
  sealed. "One e-mail per failure, per job" becomes one message per alert
  group, repeated while it lasts.
- *Decision 3* (one Healthchecks.io check per job): not built. Per-job
  failures and staleness reach the operator from Grafana (decision 5 above);
  Healthchecks.io keeps one check, the dead-man's switch.
- *Decision 5* (Grafana is a viewer): Grafana sends alerts. The rest stands:
  served at `ops.ofantini.com/grafana` behind Access, JWT verified by Grafana
  itself, Viewer role for every authenticated user, no anonymous access and no
  local login, everything provisioned from Git; VictoriaMetrics admits Grafana
  and `prod` ([ADR-0060](0060-one-environment-merge-to-prod.md)).
- *Consequence on node-exporter* ("with the host's network and process
  namespaces, as its chart sets by default"): it runs in its own, so that a
  NetworkPolicy can admit only VictoriaMetrics; a Pod on the host's network
  listens on the node's addresses, where no policy applies. Its network
  collectors are off, and the node's network comes from cAdvisor's root
  cgroup.
- *Decision 8* (a digest needs no token in the cluster): its premise no longer
  holds. The page check still runs outside the cluster, because it must see
  the pages as a visitor does; its channel is decided when it is built. The
  daily digest is not needed for alerting, since each failure now pushes a
  message; the panel's *Overview* is the daily view.

## Consequences

**Positive.**

- The node's own failures reach the phone within minutes, with the object and
  the value.
- One engine and one chat for infrastructure now and the pipeline next.
- No new resident process.

**Negative.**

- **A notification token is in the cluster.** Sealed, read by the Grafana Pod
  only, revocable in BotFather. Its worst use is false messages in the chat.
- **Grafana is now on the alarm's path.** If Grafana or VictoriaMetrics is
  down, no infrastructure rule fires. The Deployment rule cannot report its
  own engine; a scrape-target rule cannot report VictoriaMetrics. Only the
  dead-man's switch covers the node, and in this change it pings twice a day,
  after each `usgs` run, so the node's silence is seen within about 12 hours.
- **Silencing needs Git.** Every user is a Viewer, who cannot create a
  silence, and the database is an `emptyDir`; an alert is paused by a commit
  that sets the rule's `isPaused`, which is a guarded change
  ([runbook](../runbook.md#observability)).
- **Grafana's rule format is its own.** The queries are checked by extracting
  them; the rule files are checked by Grafana loading them.

## Risks, cost, and reversal

- **Unverified until deploy:** the Telegram delivery (checked by Grafana's
  contact point test after the first sync, runbook); Grafana's JWT
  authentication with Access's token behind the sub-path (ADR-0059's risk,
  still open).
- **Risk: a flood.** A node in trouble can fire several rules at once.
  Grouping by rule and a 4-hour repeat bound the count; Telegram
  limits a bot to about one message per second per chat, which Grafana
  retries.
- **Cost:** no money. Grafana's request is 192 MiB, not ADR-0059's 128:
  run locally with these files and its rules firing, Grafana 13.3.2 held
  about 150 MB of anonymous memory and peaked at 340 MB resident while
  starting. How much of that alerting takes was not measured; the node's
  figure replaces it (ADR-0059, decision 6).
- **Reversal:** remove the contact point, policy and rule files from
  `infra/grafana/` and the SealedSecret; revoke the bot in BotFather. Grafana
  returns to a viewer, and Healthchecks.io's checks still alarm by e-mail.
