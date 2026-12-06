# Shared House

A Home Assistant integration that runs a household chore roster, including part-time residents (for example, week on/week off).

Members can be grouped into units, such as a couple, who share one chore list and take turns as one. Chore groups rotate weekly between the units at home that week. Groups have a weight, so when there are fewer units than groups, the load is balanced. Each unit gets a to-do list showing today's daily chores and this week's weekly ones. Ticking an item records who did it, and events let your automations do the reminding.

## Install

Marketplace → ⋮ → Custom repositories → add this repository (category Integration) → install → restart.
Then Settings → Devices & services → Add integration → **Shared House**.

## Configure

The setup asks for a name and the date the first roster week starts. Weeks begin on that weekday, so use a part-time resident's changeover day.

**Configure → Members** (YAML):

```yaml
- name: Alex
  person: person.alex
  unit: big_kids          # same unit = one shared chore list, one turn in the rotation
  unit_name: The Big Kids # optional; defaults to "Alex & Sam"
- name: Sam
  person: person.sam
  unit: big_kids
  notify: false           # shares the list, but reminders go to Alex
- name: Riley
  person: person.riley
  residency: alternate_weeks
  home_from: 2026-12-07   # any week start when he's home
```

`id` defaults to the slugified name, and `unit` to the member's own id. `changeover_chores` overrides the default departure chores, which appear on the last day of an `alternate_weeks` member's home week.

**Configure → Chore groups** comes pre-filled (Kitchen; Bathrooms & Bins; Floors, Linen & Pet):

```yaml
- name: Kitchen
  weight: 3
  chores:
    - {id: unload, name: Unload the dishwasher, frequency: daily, due: "09:00", done: Empty and ready for the day}
    - {id: fridge, name: Clear old leftovers}             # weekly, due on the week's last day
    - {id: run, name: Run it when full, frequency: as_needed}  # a standing duty, not a to-do item
- name: Bins
  chores:
    - {name: Wheelie bins out, weekday: tue}
    - {name: Second bathroom, frequency: fortnightly, week: 1}  # week 1 = the first roster week, then every second week
```

## Reminders

Give members a `notify_target` (their `notify.mobile_app_*` service) and the integration nags by itself:

1. **Digest** at `digest`: today's items per unit, plus "New week: you've got …" on the first day of the week.
2. **Due**: at the chore's `due`, or `default_due` for chores without one. Weekly and fortnightly chores also get a **heads-up** the day before.
3. **Nudge**: `nudge_after` minutes after the due reminder, or when a snooze ends.
4. **Escalate**: `escalate_after` minutes past due, sent to `escalate_to`, but never for that member's own unit.

Nothing is sent during quiet hours. Due and nudge reminders wait until the member is home (their person entity), and members with `notify: false` never get anything. Notifications have **Done** and **Snooze** buttons. Done credits whoever tapped it.

```yaml
# Configure → Settings → Reminders (all optional, defaults shown)
digest: "07:30"
default_due: "18:00"
nudge_after: 60
escalate_after: 180
quiet_start: "21:00"
quiet_end: "07:00"
escalate_to: null      # e.g. alex
snooze: 60
```

## Covers and hand-offs

When someone from another unit ticks your item, it's a **cover**: it's recorded, the owner is told ("Riley did … for you"), and it's counted in the weekly tallies. Ticks within your own unit aren't covers. `reassign_chore` hands an item to another unit beforehand, and that isn't counted as a cover. At each week rollover, everyone with a `notify_target` gets last week's summary: done, missed and covers per unit.

## Owned groups and monthly chores

A group with `owner:` (a unit or member id) never rotates. It stays with that unit whenever they're home, and it doesn't count towards the rotation's balance. Use it for chores that belong to one household unit, like the main ensuite.

```yaml
- name: Alex & Sam's own
  owner: big_kids
  chores:
    - {name: Ensuite}                                   # weekly
    - {name: Small bins, frequency: fortnightly}
    - {name: Windows, frequency: monthly, day: 1}        # the roster week holding the 1st (day 1–28)
```

## Sensor-triggered chores

Give a chore `when:` and it appears only while a sensor says it's needed, on the list of whoever holds its group. It ticks itself off when the sensor clears.

```yaml
- name: Empty the litter bin
  when: binary_sensor.litter_box_wastebin      # active while "on"
  window: 12                                   # hours to do it (default 12)
  for: 10                                      # minutes the sensor must hold before it counts (default 10)
- name: Robot: refill clean water
  when:
    - {entity: sensor.robot_main_clean_water_tank_status, not: [installed], label: Main}
    - {entity: sensor.robot_tower_clean_water_tank_status, not: [installed], label: Tower}
- name: Top up litter
  when: {entity: sensor.litter_box_litter_level, below: 30}
```

Each `when` entry is an `entity` plus one test: `state` (default `on`), `not` (a list of normal states), or `below`/`above`. A sensor that's `unknown` or `unavailable` is ignored, so flaky devices don't create or clear chores. If a sensor trips during quiet hours, the clock starts when they end: a bin flagged at 3am is due by 7pm. A due time that would land in quiet hours moves to the next morning. The reminders are the usual ladder, starting with a "Needed" notification.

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

## Services

- `shared_house.complete_chore` (`chore`, optional `unit`, which takes a unit or member id): ticks today's open item for that chore and credits whoever made the call, worked out from their HA user and person. Good for an NFC tag on the dishwasher.
- `shared_house.swap` (`unit_a`, `unit_b`, which take unit or member ids): swaps two units' groups for the current week.
- `shared_house.reassign_chore` (`chore`, `to`, optional `unit`): hands today's open item to another unit.

## Events

`shared_house_chore_completed` (with `cover`), `shared_house_chore_reopened`, `shared_house_chore_overdue`, `shared_house_chore_reassigned`, `shared_house_reminder` (with `level`), `shared_house_week_started`, `shared_house_week_summary`. Chore events carry `unit` (`id`, `name`, `members`, and `persons`, the people to notify, which leaves out members with `notify: false`), `chore`, `group`, `summary`, `due` and, when completed, `completed_by`.


## Development

```sh
uv venv -p 3.14 && uv pip install pytest-homeassistant-custom-component && pytest
```
