# Android MCP Automation (v1, MIT)

Core 1.21.23+ includes the public **automation** MCP tool group. It is built into
Core instead of a separate shell-privileged ZIP so that scripts can only call
the already activated generic Android controller, respect its tool settings
and never instantiate another display driver. It requires the existing
authorized generic secondary-display controller. No app-specific adapters,
code injection, arbitrary shell, network from scripts, or accessibility bypass.

## AI maintenance cycle

1. Read the desired app's actual screen through the normal Android MCP tools.
2. Write a JSON script (see [example](../../examples/automation/inspect.json),
   disabled and using fictional package/labels). Call `automation_check`
   with its entire JSON as the string `script`.
3. Save with `automation_save(id, expectedRevision, script)`: use 0 for new
   rules, current revision for updates. Save does not execute. `automation_get`
   returns exact source; `automation_list` lists metadata/last run;
   `automation_set_enabled(id, expectedRevision, enabled)` toggles a rule without deleting it.
   On the phone, open More → Automation rules to use the same persistent switch.
   `automation_delete` requires the exact revision and removes history.
4. Enable by setting `enabled: true` in a reviewed version.
   On an authorized device call `automation_run` with `id`, its exact
   `expectedRevision`, a unique `key`, and `allowActions` (true only when
   each UI mutation, including any outside effect, is authorized).
   The script opens the app's authorized secondary screen if not active,
   otherwise uses the active generic screen. It does not transfer the primary
   screen or force-stop existing apps.
5. Read the result. If failed, inspect the actual screen and fix the source at
   the current revision. Do not replay a possibly submitted operation; first
   establish the result. A new revision does not invalidate consumed run keys.

### Compact review and discovery (Core 1.21.30+)

Use `automation_review({})` instead of separate list / due / get calls. It returns
each rule's exact revision, source SHA-256, enabled flag, package installation
status, schedule state (disabled, unscheduled, waiting, due, consumed), and
the current daily claim when available. Only due, not-confirmed-absent rules
include source. A caller that actually cached and reviewed exact source may
pass `knownHashes: {"rule-id": "<64 hex digits>"}`; omit a hash if the cached
source is unavailable or untrusted. The revision is still checked by run,
and a changed hash returns the full source again. "Consumed" is not a claim
of successful completion: inspect the daily run result. An absent package
must not be opened, and unknown package status is not proof of installation.
This tool is read-only and does not replace lock/takeover/scope checks.
For routine ticks pass `compact: true`: only installed, enabled, due or
already-consumed-today rules are returned, with `totalRules` and counts for
disabled, unscheduled, waiting, not-installed and unknown package states.
The default full review remains available for audits. Compact mode cannot
alter any rule, and consumed rules remain visible to check today's result.

Failure results include a compact `failure` object: phase (`stage`), exact
JSON pointer to the failing step (e.g. `/steps/1/then/0`), operation, and
counts/readiness of the last verified target screen when present. It never
contains node labels, screen text or input values. A `startAttempted` flag
means the app launch was attempted even if it did not return successfully;
opening an app can itself trigger external behavior. Do not equate zero
explicit UI actions with proof of no side effects.

If the last two or more consecutive stopped runs observed the same structural
failure at the same step/phase without an explicit action or uncertain action,
and the exact rule revision and app installation stamp are unchanged,
`automation_review` returns a `maintenance` hint with
`recommendation: "inspect_before_repeat"`. Use it to avoid blind retries and
inspect the exact failed condition before editing. The hint does not change
daily keys, the enabled switch, or authorize actions. It resets when the
revision or package stamp changes or the failure is no longer consecutive.
A screen waiting for its window cannot select either branch of an `if`.


For discovery work, use a local package checkpoint rather than repeatedly
opening apps that already failed a previous attempt:

1. `automation_discovery_list({"packages":["org.example.demo"],"compact":true,"limit":3})`
   returns up to three eligible candidates with exact checkpoint revision and
   opaque packageStamp; counts summarize skipped apps. Omit compact for the
   full audit, or omit packages to inspect previously recorded candidates.
2. Only after inspecting a real, authorized app, record the observed outcome:

   ```json
   {
     "package": "org.example.demo",
     "expectedRevision": 0,
     "packageStamp": "<stamp from discovery_list>",
     "outcome": "blocked",
     "reason": "login_required"
   }
   ```

   Call `automation_discovery_record` with the above object (these are fictional
   identifiers). Use the exact checkpoint revision and package stamp; stale
   observations are rejected, including an app updated during exploration.
   Outcome values: candidate, verified, blocked, no_feature, unavailable,
   transient. Reason codes: none, login_required, consent_required,
   update_required, captcha_required, no_controls, partial_screen,
   navigation_unconfirmed, feature_absent, unsafe_or_cost, manual_review,
   busy, offline, locked, operation_stopped, other.
3. By default, transient outcomes retry after an hour, candidates after a day,
   blocked/unavailable/no-feature after seven days, and verified discovery
   after 30 days. An explicit `retryAfterHours` between 1 and 720 overrides the
   default. An installed app's version/install stamp change ends its cooldown.
   Uninstalled or unknown-status packages are always excluded. Neither a
   discovery record nor an eligible result authorizes running an app or UI
   action; the normal authorization, rule checks and postconditions still apply.

Checkpoints are app-private, device-specific and limited to 256 packages. Only
package identifiers, coarse outcomes, revisions, timestamps and installation
stamps are persisted: no screenshots, screen text, account details or secrets.
They are independent of rule enabled state, run claims and daily scheduling.
A package update does not enable rules, clear a consumed run key or override
a human disable. The registry's internal per-route guard transfers just
revision and enabled state instead of retransmitting the full rule.

### Version 1 JSON language

Root: `version: 1`, `package` (Android package), `enabled` (boolean),
`steps` array; optional `dailyAt` (HH:mm, 24-hour) and IANA `zone`, both
required for a daily schedule.

| op | fields | behavior |
| --- | --- | --- |
| expect | target | require exactly one enabled node matching any exact label |
| wait | target, ms | wait up to 400–5000 ms for that condition |
| if | target, then, optional else | branch on presence; ambiguity or partial screen stops |
| click | target, expect, optional ms | click a unique actionable node; require a new postcondition |
| input | target, text, expect, optional ms | replace unique editable field; verify a new postcondition |
| back | target, expect, optional ms | return only if the current page condition is unique; verify new page |

Selectors are arrays of one to five exact text/description alternatives, not
regex or coordinates. Multiple matching nodes are an error even across
alternatives. Each action gets a fresh revision; a postcondition must be
absent before the action and uniquely present afterwards. The result reports
status and counts, not screen text or input content. Scripts are data, not
arbitrary executable code. No automatic AI model calls are made inside Core.
Maximum 16 parsed steps, branch nesting 2, 16 KiB source, 24 reads, 23 seconds
between tool calls (individual driver calls can time out independently).
The existing device action budget is authoritative; the runner spaces its
actions by at least 3.1 seconds. Unsupported/partial pages (over 100 visible
nodes), missing selectors, ambiguous nodes, takeover, disabled routes and
scope revocation fail closed. Apps that expose no usable semantic UI, or
cannot run on a secondary display, require another supported interface or
manual control. This does not guarantee arbitrary apps can be automated.

## Daily scheduling

`automation_due` lists today's enabled rules after local scheduled time,
using each configured IANA time zone. It returns a deterministic daily key,
so the same day is not run twice. The caller remains responsible for starting
the MCP service and triggering the daily run. No hidden on-device background
scheduler is installed. Example: use a local cron/systemd timer or your
existing MCP agent scheduler. For HTTP, the optional Python 3 script
`tick.py` uses only the loopback, authenticated MCP endpoint.

Set `ANDROID_MCP_TOKEN` via your existing secret manager, not in source code.
Review the script and exact revision before allowing execution:

```sh
python3 extensions/automation/tick.py --allow morning:1
python3 extensions/automation/tick.py --execute --allow morning:1
```

Call every minute from an authorized timer if desired. Revision changes stop
the timer until its allowlist is explicitly updated. Never expose the loopback
service publicly. A locked/paused phone stops UI operations; the timer cannot
unlock it or request transfer. On an unknown outcome, inspect the actual app
and lastRun before authorizing a new key. Scheduled operations that send,
publish, purchase, delete or otherwise affect external accounts need explicit
user authorization; use a draft/review workflow instead when not authorized.

Rules and compact run claims persist in the app-private Android MCP registry, shared by the phone UI and MCP. Earlier shell-private rules and run claims migrate on reconnect. In-flight execution rechecks the active revision before each UI route; disabling a rule prevents further routes, but cannot undo an already submitted action.
At most 32 rules, 128 claims/rule in a 90-day retention window. Claims are
written before UI operations; process/network failure therefore does not
silently retry. Rule deletion removes deduplication history; do not delete a
rule to retry a task. No credentials or personalized examples are bundled.

## Tests

`./test.sh` includes AutomationTest: malformed rules, CAS edits, cross-process
persistence/replay, schedule time zone, ambiguous/partial/wrong-target pages,
branching, uncertain action and disabled/replaced plugin routes.

### Core 1.21.31: daily preflight and diagnostics

For a due daily key, `automation_run` returns `status: deferred, claimed: false` if the package is absent/unknown, the screen is locked/off, the target already has a display, device state is unknown, or the package lease is busy. This is not a completed run: the key stays due, and a later scheduler tick may check again after conditions change. Do not immediately loop. A fresh display is required for daily runs; manually invoked non-daily keys retain the previous existing-display behavior. The package lease prevents concurrent MCP calls for the same explicit package or an approved single-package profile within the same Core process; it cannot infer ownership outside that process. Once claimed, all outcomes—including a race, lost response or uncertain action—remain consumed and must not be automatically replayed. New fixed, privacy-preserving diagnoses include `control_busy`, `app_busy`, `device_locked`, `unavailable_page`, `no_controls`, `takeover_changed` and `route_timeout`. Only explicit wait/postcondition reads can retry temporary unavailable windows within existing time/read limits; submit operations are never retried. Legacy short tool names remain operator opt-in via `--aliases=android` (or an explicit list of previously authorized groups); no alias enables a plugin or expands its approved scope.
