# Shared House

A Home Assistant integration that runs a household chore roster, including part-time residents (for example, week on/week off).

Members can be grouped into units, such as a couple, who share one chore list and take turns as one. Chore groups rotate weekly between the units at home that week. Groups have a weight, so when there are fewer units than groups, the load is balanced. Each unit gets a to-do list showing today's daily chores and this week's weekly ones. Ticking an item records who did it, and events let your automations do the reminding.

## Install

Marketplace → ⋮ → Custom repositories → add this repository (category Integration) → install → restart.
Then Settings → Devices & services → Add integration → **Shared House**.

## Configure

Everything is set up with forms on the integration's page (Settings → Devices & services → Shared House):

- **+ Add member:** name, person, who they share chores with (their unit), whether they live there full time or week on/week off, and the phone that gets their reminders.
- **+ Add chore group:** name, effort (used to balance the rotation), and whether it rotates or always belongs to one unit.
- **Chores live inside their group.** Open a group to get *Group details*, *Add a chore*, *Edit a chore* or *Remove chores*. Each chore has how often (daily, weekly, fortnightly, monthly, standing duty, or when a sensor says so) and when it's due. Chores in the **Changeover day** group appear on the last day of a part-time member's week.
- **Configure:** the roster week's start day and the reminder times.

Every change is checked against the whole roster before it's saved. Each group and each unit also gets its own device (the group's "who has it" sensor; the unit's list, tally and residency), shown under its settings item. Older installs convert automatically.

## Reminders

Give members a `notify_target` (their `notify.mobile_app_*` service) and the integration nags by itself:

1. **Digest** at `digest`: today's items per unit, plus "New week: you've got …" on the first day of the week.
2. **Due**: at the chore's `due`, or `default_due` for chores without one. Weekly and fortnightly chores also get a **heads-up** the day before.
3. **Nudge**: `nudge_after` minutes after the due reminder, or when a snooze ends.
4. **Escalate**: `escalate_after` minutes past due, sent to `escalate_to`, but never for that member's own unit.

Nothing is sent during quiet hours. Due and nudge reminders wait until the member is home (their person entity), and members with `notify: false` never get anything. Notifications have **Done** and **Snooze** buttons. Done credits whoever tapped it.

Defaults: digest 07:30, default due 18:00, nudge after 60 min, escalate after 180 min, quiet 21:00–07:00, snooze 60 min, no escalation contact.

## Covers and hand-offs

When someone from another unit ticks your item, it's a **cover**: it's recorded, the owner is told ("Riley did … for you"), and it's counted in the weekly tallies. Ticks within your own unit aren't covers. `reassign_chore` hands an item to another unit beforehand, and that isn't counted as a cover. At each week rollover, everyone with a `notify_target` gets last week's summary: done, missed and covers per unit.

## Owned groups and monthly chores

A group whose **Who does it** is set to a unit never rotates. It stays with that unit whenever they're home, and it doesn't count towards the rotation's balance. Use it for chores that belong to one household unit, like the main ensuite. A **monthly** chore shows up in the roster week that holds its day of the month (1–28).

## Sensor-triggered chores

Choose **When a sensor says so** and the chore appears only while its sensors flag it, on the list of whoever holds its group. It ticks itself off when they clear. Pick one or more sensors and what "needed" means: *is on*, *isn't normal* (list the normal states, e.g. `installed, no_warning`), or *is below/above a value*. Labels such as `Main, Tower` show which device asked.

A sensor that's `unknown` or `unavailable` is ignored, and blips shorter than the hold time don't count. **Time to do it** sets the window. If a sensor trips during quiet hours, the clock starts when they end: a bin flagged at 3am with a 12-hour window is due by 7pm. A due time that would land in quiet hours moves to the next morning. The reminders are the usual ladder, starting with a "Needed" notification.

## Switch days

The roster week switches at the end of its last day. Week-on/week-off members can set **Leaves on switch day around** and **Back on switch day around**. On the last day of their week a leaver keeps daily chores due before they go, and their changeover jobs and unfinished weekly chores are due by then; later chores go to next week's holder. On the day someone comes back, daily chores due from their arrival time are theirs. Evening-before chores follow the same rule. Without these times everything switches at midnight.

Unfinished weekly, fortnightly and monthly chores of anyone still here next week don't vanish: they stay on their list marked "(from last week)" for another week before counting as missed. A leaver's unfinished chores count as missed when their week ends.

## Evening-before chores

A daily chore that's due early (Spotty's breakfast at 6am) can be done the night before. In the chore's timing, set **Can be done the evening before, from** (e.g. 18:00) and optionally an **Evening-before reminder** (e.g. 21:00). From that time tomorrow's chore shows on tonight's list as "… · for tomorrow"; ticking it covers the morning. The reminder goes to whoever is on tonight if it isn't done, even during quiet hours, since it's a time you chose. It goes to whoever has the chore tomorrow, as long as they are home tonight; the night before someone arrives, whoever has it tonight does it (and it shows as a cover).

## Jobs and credit

Paid house jobs, separate from chores: maintenance, repairs, garden work, anything you'd otherwise pay someone for.

- **Add a job:** Settings → Devices & services → Shared House → Add job. Give it a type, a priority (urgent jobs go to the top of the board and alert straight away), a fixed price or hours at the house rate, who can do it (empty = anyone), and when it comes up: once (optional deadline), on a schedule (every N days/weeks/months), or N after it was last done.
- **Job board** (`todo.<house>_job_board`): tick a job to claim it, or tick one someone else has to join them (credit is split evenly); tick your own claim again to let it go.
- **Your jobs** (`todo.<house>_<unit>_jobs`): tick when done to send it for sign-off; delete it to hand it back. Claims lapse after a few days.
- **Hourly jobs pay for hours actually worked.** The board shows the estimate (`≈$60`). When an hourly job is ticked done, everyone on it is asked how long it took (reply `2.5`, `2h30` or `90m`); credit is their hours × the house rate, so shared jobs split by time worked. Anyone who doesn't answer within 3 hours is counted at their share of the estimate. Sign-off shows hours logged against the estimate and flags anything over 1.5×. Fixed-price jobs pay their price, split evenly.
- **Sign-off:** the approver gets Approve / Adjust / Not yet buttons. Adjust takes an amount (`40`) or hours (`2.5h`). The `Job approvals` list works too: tick to approve, delete to send back. Jobs under the auto-approve limit are credited straight away.
- **Credit** is recorded per person in a ledger (`sensor.<house>_<member>_credit`, with the unit total and recent entries as attributes). Units marked as not earning credit (usually whoever pays for the house) log their jobs as money saved instead (`sensor.<house>_jobs_saved`).
- **Chores first:** with it on, nobody can take a job while their unit has overdue chores.
- **Pull, not push:** by default only urgent jobs alert people when they go on the board; the rest wait for someone to look. "Tell people about new jobs" changes that.
- Settings → Configure → Jobs and credit sets the hourly rate, auto-approve limit, approver, claim length and who doesn't earn credit.

## Roster calendar

`calendar.<house>_roster` shows each roster week: who holds each group, who's home, and when part-time members are home. To change a week, add an all-day event called **"<member> away"** or **"<member> home"** (for example "Riley away"). It applies to every roster week it covers for at least 4 days. The rotation, to-do lists and reminders follow the change. Delete the event to undo it. The generated events can't be edited.

## Entities

| Entity | What |
| --- | --- |
| `todo.<house>_<unit>_chores` | Today's daily and this week's weekly items; state is the count still open |
| `sensor.<house>_<group>` | Which unit has the group this week (attributes: `unit_id`, `persons`, `chores`) |
| `calendar.<house>_roster` | Weekly roster and residency; create "<member> away/home" events to override |
| `sensor.<house>_<unit>_this_week` | Chores done this week (attributes: `missed`, `covered_for_others`, `covered_by_others`, `open`) |
| `binary_sensor.<house>_<member>_home_this_week` | Residency this week (attributes: `home_next_week`, `unit`, `groups`, `duties`) |
| `todo.<house>_job_board` | Jobs up for grabs; tick to claim or join |
| `todo.<house>_<unit>_jobs` | A unit's claimed jobs; tick when done, delete to hand back |
| `todo.<house>_job_approvals` | Finished jobs waiting for sign-off |
| `sensor.<house>_<member>_credit` | Job credit balance (attributes: `unit_total`, `recent`) |
| `sensor.<house>_jobs_saved` | Value of jobs done by units that don't earn credit |

## Services

- `shared_house.complete_chore` (`chore`, optional `unit`, which takes a unit or member id): ticks today's open item for that chore and credits whoever made the call, worked out from their HA user and person. Good for an NFC tag on the dishwasher.
- `shared_house.swap` (`unit_a`, `unit_b`, which take unit or member ids): swaps two units' groups for the current week.
- `shared_house.reassign_chore` (`chore`, `to`, optional `unit`): hands today's open item to another unit.
- `shared_house.claim_job`, `release_job`, `complete_job` (`job`, optional `member`, defaulting to the caller; `complete_job` also takes `hours`): the job board steps.
- `shared_house.log_hours` (`job`, `hours`, optional `member`): logs actual hours on a finished hourly job.
- `shared_house.approve_job` (`job`, optional `amount`) and `reject_job` (`job`, optional `reason`): sign-off, approver only.
- `shared_house.acknowledge_week` (optional `unit`, defaulting to the caller's): records that a unit has seen this week's chores, as the briefing's Got it button does.
- `shared_house.reopen_job` (`job`): undoes the last sign-off of a job, reversing its credit or saving (both stay in the ledger), and puts it back on the board. Approver only.
- `shared_house.adjust_credit` (`member`, `amount`, `note`): a ledger entry outside any job; negative takes credit away.

## Events

`shared_house_chore_completed` (with `cover`), `shared_house_chore_reopened`, `shared_house_chore_overdue`, `shared_house_chore_reassigned`, `shared_house_reminder` (with `level`), `shared_house_week_started`, `shared_house_week_summary`. Chore events carry `unit` (`id`, `name`, `members`, and `persons`, the people to notify, which leaves out members with `notify: false`), `chore`, `group`, `summary`, `due` and, when completed, `completed_by`.

`shared_house_job` (with `type`: opened, claimed, released, submitted, approved, rejected; plus `job`, `name`, `members`, `amount`) and `shared_house_credit` for manual adjustments.


## Development

```sh
uv venv -p 3.14 && uv pip install pytest-homeassistant-custom-component && pytest
```

## Dashboards

Example dashboards are in [`dashboards/`](dashboards/).
