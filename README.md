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

## Entities

| Entity | What |
| --- | --- |
| `todo.<house>_<unit>_chores` | Today's daily and this week's weekly items; state is the count still open |
| `sensor.<house>_<group>` | Which unit has the group this week (attributes: `unit_id`, `persons`, `chores`) |
| `binary_sensor.<house>_<member>_home_this_week` | Residency this week (attributes: `home_next_week`, `unit`, `groups`, `duties`) |

## Services

- `shared_house.complete_chore` (`chore`, optional `unit`, which takes a unit or member id): ticks today's open item for that chore and credits whoever made the call, worked out from their HA user and person. Good for an NFC tag on the dishwasher.
- `shared_house.swap` (`unit_a`, `unit_b`, which take unit or member ids): swaps two units' groups for the current week.

## Events

`shared_house_chore_completed`, `shared_house_chore_reopened`, `shared_house_chore_overdue`, `shared_house_week_started`. Chore events carry `unit` (`id`, `name`, `members`, and `persons`, the people to notify, which leaves out members with `notify: false`), `chore`, `group`, `summary`, `due` and, when completed, `completed_by`.

```yaml
# Nudge whoever is late
triggers:
  - trigger: event
    event_type: shared_house_chore_overdue
actions:
  - action: notify.notify
    data:
      title: Overdue
      message: "{{ trigger.event.data.summary }}"
```

## Development

```sh
uv venv -p 3.14 && uv pip install pytest-homeassistant-custom-component && pytest
```
