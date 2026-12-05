# Shared House

A Home Assistant integration that runs a household chore roster, including part-time residents (for example, week on/week off).

Chore groups rotate weekly between the members at home that week. Groups have a weight, so when there are fewer people than groups, the load is balanced. Each member gets a to-do list showing today's daily chores and this week's weekly ones. Ticking an item records who did it, and events let your automations do the reminding.

## Install

Marketplace → ⋮ → Custom repositories → add this repository (category Integration) → install → restart.
Then Settings → Devices & services → Add integration → **Shared House**.

## Configure

The setup asks for a name and the date the first roster week starts. Weeks begin on that weekday, so use a part-time resident's changeover day.

**Configure → Members** (YAML):

```yaml
- name: Alex
  person: person.alex
- name: Sam
  person: person.sam
- name: Riley
  person: person.riley
  residency: alternate_weeks
  home_from: 2026-12-07   # any week start when he's home
```

`id` defaults to the slugified name. `changeover_chores` overrides the default departure chores, which appear on the last day of an `alternate_weeks` member's home week.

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
```

## Entities

| Entity | What |
| --- | --- |
| `todo.<house>_<member>_chores` | Today's daily and this week's weekly items; state is the count still open |
| `sensor.<house>_<group>` | Who has the group this week (attributes: `member_id`, `person`, `chores`) |
| `binary_sensor.<house>_<member>_home_this_week` | Residency this week (attributes: `home_next_week`, `groups`, `duties`) |

## Services

- `shared_house.complete_chore` (`chore`, optional `member`): ticks today's open item for that chore and credits whoever made the call, worked out from their HA user and person. Good for an NFC tag on the dishwasher.
- `shared_house.swap` (`member_a`, `member_b`): swaps two members' groups for the current week.

## Events

`shared_house_chore_completed`, `shared_house_chore_reopened`, `shared_house_chore_overdue`, `shared_house_week_started`. Chore events carry `member` (`id`, `name`, `person`), `chore`, `group`, `summary`, `due` and, when completed, `completed_by`.

```yaml
# Nudge whoever is late, on their phone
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
