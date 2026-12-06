"""Constants for Shared House."""

from typing import Final

DOMAIN: Final = "shared_house"

CONF_WEEK_ANCHOR: Final = "week_anchor"
CONF_MEMBERS: Final = "members"
CONF_GROUPS: Final = "groups"
CONF_CHANGEOVER: Final = "changeover_chores"
CONF_REMINDERS: Final = "reminders"

EVENT_CHORE_COMPLETED: Final = f"{DOMAIN}_chore_completed"
EVENT_CHORE_REOPENED: Final = f"{DOMAIN}_chore_reopened"
EVENT_CHORE_OVERDUE: Final = f"{DOMAIN}_chore_overdue"
EVENT_WEEK_STARTED: Final = f"{DOMAIN}_week_started"
EVENT_WEEK_SUMMARY: Final = f"{DOMAIN}_week_summary"
EVENT_REMINDER: Final = f"{DOMAIN}_reminder"
EVENT_CHORE_REASSIGNED: Final = f"{DOMAIN}_chore_reassigned"

SERVICE_COMPLETE_CHORE: Final = "complete_chore"
SERVICE_SWAP: Final = "swap"
SERVICE_REASSIGN: Final = "reassign_chore"

STORAGE_VERSION: Final = 1
HISTORY_DAYS: Final = 183

DEFAULT_GROUPS: Final = [
    {
        "id": "kitchen",
        "name": "Kitchen",
        "weight": 3,
        "chores": [
            {
                "id": "unload",
                "name": "Unload the dishwasher",
                "frequency": "daily",
                "due": "09:00",
                "done": "Empty and ready for the day",
            },
            {
                "id": "sink_check",
                "name": "Sink check: load what's left, hand-wash the rest",
                "frequency": "daily",
                "due": "17:00",
                "done": "Sink empty before dinner prep",
            },
            {"id": "run", "name": "Run the dishwasher when it's full", "frequency": "as_needed"},
            {
                "id": "wipe_down",
                "name": "Kitchen wipe-down: benches, cooktop, microwave, splashback",
                "done": "No splatter or crumbs",
            },
        ],
    },
    {
        "id": "pet_bathrooms_bins",
        "name": "Pet, Bathrooms & Bins",
        "weight": 3,
        "chores": [
            {"id": "feed_pet", "name": "Feed the pet", "frequency": "daily", "done": "Fed, water topped up"},
            {
                "id": "litter",
                "name": "Litter: empty the waste bin, top up litter",
                "done": "Bin empty, litter topped up",
            },
            {"id": "main_toilet", "name": "Main toilet", "done": "Bowl, seat and floor clean"},
            {
                "id": "second_bathroom",
                "name": "Second bathroom: shower, basin, toilet, mirror, floor",
                "frequency": "fortnightly",
                "done": "Clean and dry",
            },
            {
                "id": "bins",
                "name": "Bins and recycling: empty when full, wheelie bins out on collection night",
                "frequency": "as_needed",
            },
        ],
    },
]

DEFAULT_CHANGEOVER: Final = [
    {"id": "sheets", "name": "Sheets off the bed and into the wash", "done": "Bed stripped"},
    {"id": "dishes", "name": "Dishes out of your room and into the dishwasher", "done": "No dishes left in the room"},
]
