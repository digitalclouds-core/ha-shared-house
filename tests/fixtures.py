"""Stable roster fixtures, independent of the shipped defaults."""

GROUPS = [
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
                "name": "Sink check: load what's left, hand-wash the rest, wipe the bench",
                "frequency": "daily",
                "due": "17:00",
                "done": "Sink empty before dinner prep",
            },
            {"id": "run", "name": "Run the dishwasher when it's full", "frequency": "as_needed"},
            {"id": "fridge", "name": "Clear old leftovers, wipe fridge shelves", "done": "Nothing past its date"},
            {"id": "surfaces", "name": "Wipe microwave, cooktop and splashback", "done": "No splatter or crumbs"},
            {"id": "filter", "name": "Clean the sink and dishwasher filter", "done": "Filter clear, sink clean"},
        ],
    },
    {
        "id": "bathrooms_bins",
        "name": "Bathrooms & Bins",
        "weight": 2,
        "chores": [
            {"id": "bathroom", "name": "Main bathroom: shower, basin, mirror, floor", "done": "Clean and dry"},
            {"id": "toilet", "name": "Main toilet", "done": "Bowl, seat and floor clean"},
            {
                "id": "restock",
                "name": "Restock loo paper and soap; add low items to the shopping list",
                "done": "Nobody runs out",
            },
            {
                "id": "wheelie_bins",
                "name": "Wheelie bins out on collection night, back in next day",
                "done": "Bins collected and returned",
            },
            {"id": "kitchen_bin", "name": "Kitchen bin and recycling: empty when full", "frequency": "as_needed"},
        ],
    },
    {
        "id": "floors_linen_pet",
        "name": "Floors, Linen & Pet",
        "weight": 2,
        "chores": [
            {"id": "vacuum", "name": "Vacuum kitchen, living and halls", "done": "No crumbs or pet hair"},
            {"id": "mop", "name": "Mop kitchen and living", "done": "No sticky spots"},
            {"id": "towels", "name": "Wash tea towels, hand towels and bath mats", "done": "Fresh ones out"},
            {
                "id": "pet",
                "name": "Pet: food and water topped up",
                "frequency": "daily",
                "done": "Bowls full and clean",
            },
            {"id": "outdoor", "name": "Sweep deck and patio, tidy outdoor table", "done": "Clear and swept"},
        ],
    },
]

CHANGEOVER = [
    {"id": "room", "name": "Room tidy, bed stripped, linen in the wash", "done": "Room ready to leave"},
    {"id": "fridge", "name": "Own food cleared from the fridge", "done": "Nothing left to go off"},
    {"id": "dishwasher", "name": "Dishwasher left empty or running", "done": "Nothing dirty left behind"},
]
