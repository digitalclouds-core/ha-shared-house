# Dashboards

Copies of the two dashboards used with Shared House, kept here so they're versioned. Home Assistant stores the live ones itself; edits made in the UI need copying back here.

- `house-chores.json`: Chores (per-person lists, standing duties, the week's "Got it" button), Roster calendar, Admin, and a subview per unit for a shared tablet.
- `house-jobs.json`: Job board, each unit's jobs, sign-off and credit.

To use one: Settings → Dashboards → Add dashboard → New dashboard from scratch, open it, ⋮ → Edit dashboard → ⋮ → Raw configuration editor, paste the file, then replace `<JAKE_USER_ID>` / `<NOAH_USER_ID>` with the user ids from Settings → People → Users, and the entity ids with your own members, units and groups.
