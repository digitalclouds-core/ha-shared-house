from collections import Counter
from datetime import date, timedelta

import pytest

from custom_components.shared_house.roster import House, RosterError, parse_groups, parse_members

from .fixtures import CHANGEOVER as DEFAULT_CHANGEOVER
from .fixtures import GROUPS as DEFAULT_GROUPS

ANCHOR = date(2026, 12, 7)


def house(lucas: bool = False) -> House:
    members = [
        {"name": "Jake"},
        {"name": "Tanya"},
        {"name": "Noah", "residency": "alternate_weeks", "home_from": "2026-12-07"},
    ]
    if lucas:
        members.append({"name": "Lucas"})
    return House(ANCHOR, parse_members(members, DEFAULT_CHANGEOVER), parse_groups(DEFAULT_GROUPS))


def couple() -> House:
    members = [
        {"name": "Jake", "unit": "parents"},
        {"name": "Tanya", "unit": "parents"},
        {"name": "Noah", "residency": "alternate_weeks", "home_from": "2026-12-07"},
    ]
    return House(ANCHOR, parse_members(members, DEFAULT_CHANGEOVER), parse_groups(DEFAULT_GROUPS))


def week(n: int) -> date:
    return ANCHOR + timedelta(weeks=n)


def test_residency_alternates():
    h = house()
    assert [h.present(week(i)) for i in range(3)] == [
        ("jake", "tanya", "noah"),
        ("jake", "tanya"),
        ("jake", "tanya", "noah"),
    ]


def test_week_start_any_day():
    h = house()
    assert h.week_start(date(2026, 12, 13)) == ANCHOR
    assert h.week_start(date(2026, 12, 14)) == week(1)
    assert h.week_start(date(2026, 12, 6)) == week(-1)


def test_three_way_rotation_cycles_kitchen():
    h = house()
    kitchen = [h.assignments(week(i))["kitchen"] for i in (0, 2, 4, 6)]
    assert kitchen == ["jake", "noah", "tanya", "jake"]


def test_everyone_gets_one_group_on_noah_weeks():
    for i in range(0, 12, 2):
        assert sorted(house().assignments(week(i)).values()) == ["jake", "noah", "tanya"]


def test_two_way_week_balances_by_weight():
    h = house()
    for i in (1, 3, 5):
        a = h.assignments(week(i))
        others = {a["bathrooms_bins"], a["floors_linen_pet"]}
        assert len(others) == 1 and a["kitchen"] not in others


def test_kitchen_alternates_on_two_way_weeks():
    h = house()
    assert [h.assignments(week(i))["kitchen"] for i in (1, 3, 5)] == ["jake", "tanya", "jake"]


def test_long_run_is_fair():
    h = house()
    load = Counter()
    weights = {g.id: g.weight for g in h.groups}
    for i in range(0, 24, 2):
        for gid, who in h.assignments(week(i)).items():
            load[who] += weights[gid]
    assert len(set(load.values())) == 1


def test_four_way_with_lucas():
    a = house(lucas=True).assignments(week(0))
    assert set(a.values()) <= {"jake", "tanya", "noah", "lucas"} and len(a) == 3


def test_swap():
    h = house()
    base = h.assignments(week(0))
    swapped = h.assignments(week(0), [("jake", "noah")])
    assert swapped["kitchen"] == base["floors_linen_pet"] and swapped["floors_linen_pet"] == base["kitchen"]


def test_items_daily_today_only_weekly_whole_week():
    h = house()
    a = h.assignments(week(0))
    kitchen = a["kitchen"]
    items = h.items_for(kitchen, date(2026, 12, 9), a)
    daily = [i for i in items if i.chore_id in ("unload", "sink_check")]
    assert {i.due_date for i in daily} == {date(2026, 12, 9)}
    assert all(i.due_date == date(2026, 12, 13) for i in items if i.chore_id == "fridge")
    assert not any(i.chore_id == "run" for i in items)
    assert h.duties_for(kitchen, a) == ["Run the dishwasher when it's full"]


def test_uids_stable_within_day_and_week():
    h = house()
    a = h.assignments(week(0))
    mon = {i.uid for i in h.items_for(a["kitchen"], date(2026, 12, 7), a)}
    tue = {i.uid for i in h.items_for(a["kitchen"], date(2026, 12, 8), a)}
    shared = mon & tue
    assert shared and all(":" in u and u.count(":") == 2 for u in shared)


def test_changeover_only_last_day_of_home_week():
    h = house()
    a = h.assignments(week(0))
    last = h.items_for("noah", date(2026, 12, 13), a)
    assert [i.chore_id for i in last if i.group_id == "changeover"] == ["room", "fridge", "dishwasher"]
    assert not any(i.group_id == "changeover" for i in h.items_for("noah", date(2026, 12, 12), a))
    assert not any(i.group_id == "changeover" for i in h.items_for("jake", date(2026, 12, 13), a))


def test_weekday_due():
    groups = parse_groups([{"name": "Bins", "chores": [{"name": "Bins out", "weekday": "tue"}]}])
    h = House(ANCHOR, parse_members([{"name": "Jake"}]), groups)
    (item,) = h.items_for("jake", ANCHOR, h.assignments(ANCHOR))
    assert item.due_date == date(2026, 12, 8)


@pytest.mark.parametrize(
    ("members", "message"),
    [
        ([{"name": "A", "residency": "alternate_weeks"}], "home_from"),
        ([{"name": "A"}, {"name": "a"}], "duplicate"),
        ([{"name": "A", "person": "sensor.x"}], "person"),
        ([{"name": "A", "residency": "sometimes"}], "residency"),
        ([{"name": "A", "notify": "no"}], "true or false"),
    ],
)
def test_member_validation(members, message):
    with pytest.raises(RosterError, match=message):
        parse_members(members)


def test_group_validation():
    with pytest.raises(RosterError, match="frequency"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "frequency": "hourly"}]}])
    with pytest.raises(RosterError, match="HH:MM"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "due": "9am"}]}])


def test_unit_shares_one_turn():
    h = couple()
    assert [u.id for u in h.units] == ["parents", "noah"] and h.units[0].name == "Jake & Tanya"
    on = h.assignments(week(0))
    assert on["kitchen"] == "parents" and on["bathrooms_bins"] == on["floors_linen_pet"] == "noah"
    assert set(h.assignments(week(1)).values()) == {"parents"}
    assert h.assignments(week(2))["kitchen"] == "noah"


def test_unit_of_resolves_members():
    h = couple()
    assert h.unit_of("tanya").id == "parents" and h.unit_of("parents").id == "parents" and h.unit_of("x") is None


def test_changeover_prefixed_in_shared_unit():
    members = [
        {"name": "Lucas", "unit": "lucas"},
        {"name": "Mia", "unit": "lucas", "residency": "alternate_weeks", "home_from": "2026-12-07"},
    ]
    h = House(ANCHOR, parse_members(members, DEFAULT_CHANGEOVER), parse_groups(DEFAULT_GROUPS))
    items = h.items_for("lucas", date(2026, 12, 13), h.assignments(week(0)))
    assert any(i.summary.startswith("Mia: ") for i in items if i.group_id == "changeover")


def test_unit_cannot_hijack_member_id():
    with pytest.raises(RosterError, match="another member"):
        parse_members([{"name": "A", "unit": "b"}, {"name": "B", "unit": "c"}])


def test_unit_name():
    members = [{"name": "A", "unit": "kids", "unit_name": "The Big Kids"}, {"name": "B", "unit": "kids"}]
    assert House(ANCHOR, parse_members(members), ()).units[0].name == "The Big Kids"


def test_fortnightly_on_alternate_weeks():
    groups = parse_groups(
        [
            {
                "name": "G",
                "chores": [
                    {"name": "A", "frequency": "fortnightly"},
                    {"name": "B", "frequency": "fortnightly", "week": 2},
                ],
            }
        ]
    )
    h = House(ANCHOR, parse_members([{"name": "Jake"}]), groups)
    names = [[i.chore_id for i in h.items_for("jake", week(n), h.assignments(week(n)))] for n in range(4)]
    assert names == [["a"], ["b"], ["a"], ["b"]]


def test_week_validation():
    with pytest.raises(RosterError, match="week must be 1 or 2"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "frequency": "fortnightly", "week": 3}]}])
    with pytest.raises(RosterError, match="only applies"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "week": 2}]}])


def test_shipped_defaults_parse():
    from custom_components.shared_house.const import DEFAULT_CHANGEOVER as SHIPPED_CO
    from custom_components.shared_house.const import DEFAULT_GROUPS as SHIPPED
    from custom_components.shared_house.roster import parse_chores

    assert [g.id for g in parse_groups(SHIPPED)] == ["kitchen", "pet_bathrooms_bins"]
    assert len(parse_chores(SHIPPED_CO, "changeover")) == 2


def test_override_needs_most_of_the_week():
    from custom_components.shared_house.roster import Override

    o = Override("x", "noah", False, date(2026, 12, 11), date(2026, 12, 14))
    assert not o.covers(week(0))
    assert Override("x", "noah", False, date(2026, 12, 10), date(2026, 12, 14)).covers(week(0))


def test_triggered_chore_parsing():
    from custom_components.shared_house.roster import Trigger

    (g,) = parse_groups(
        [
            {
                "name": "Pet",
                "chores": [
                    {"name": "Empty bin", "when": "binary_sensor.bin", "window": 6},
                    {"name": "Water", "when": [{"entity": "sensor.tank", "not": ["installed"], "label": "Main"}]},
                    {"name": "Litter", "when": {"entity": "sensor.level", "below": 30}, "for": 0},
                    {"name": "Bins", "frequency": "as_needed"},
                ],
            }
        ]
    )
    bin_, water, litter, _ = g.chores
    assert bin_.triggered and bin_.frequency == "as_needed" and bin_.window.total_seconds() == 6 * 3600
    assert bin_.when == (Trigger("binary_sensor.bin"),)
    assert water.when[0].label == "Main" and litter.hold.total_seconds() == 0
    h = House(ANCHOR, parse_members([{"name": "Jake"}]), (g,))
    assert h.duties_for("jake", h.assignments(ANCHOR)) == ["Bins"]


def test_trigger_active():
    from custom_components.shared_house.roster import Trigger

    assert Trigger("x").active("on") is True and Trigger("x").active("off") is False
    assert Trigger("x").active("unavailable") is None
    t = Trigger("x", not_states=("installed",))
    assert t.active("installed") is False and t.active("full") is True
    level = Trigger("x", below=30)
    assert level.active("29") is True and level.active("31") is False and level.active("n/a") is None


def test_trigger_validation():
    with pytest.raises(RosterError, match="entity id"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "when": [{"state": "on"}]}]}])
    with pytest.raises(RosterError, match="window"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "when": "a.b", "window": 0}]}])


def test_owned_group_stays_put_and_is_left_out_of_rotation():
    groups = parse_groups([*DEFAULT_GROUPS, {"name": "Own", "owner": "jake", "chores": [{"name": "Ensuite"}]}])
    members = parse_members(
        [
            {"name": "Jake", "unit": "parents"},
            {"name": "Tanya", "unit": "parents"},
            {"name": "Noah", "residency": "alternate_weeks", "home_from": "2026-12-07"},
        ]
    )
    h = House(ANCHOR, members, groups)
    plain = House(ANCHOR, members, parse_groups(DEFAULT_GROUPS))
    for n in range(6):
        a = h.assignments(week(n), [("parents", "noah")])
        assert a["own"] == "parents"
        assert {k: v for k, v in a.items() if k != "own"} == plain.assignments(week(n), [("parents", "noah")])


def test_owned_group_needs_owner_home():
    groups = parse_groups([{"id": "noahs", "name": "Noah's", "owner": "noah", "chores": [{"name": "Desk"}]}])
    members = parse_members(
        [{"name": "Jake"}, {"name": "Noah", "residency": "alternate_weeks", "home_from": "2026-12-07"}]
    )
    h = House(ANCHOR, members, groups)
    assert h.assignments(week(0))["noahs"] == "noah" and "noahs" not in h.assignments(week(1))
    with pytest.raises(RosterError, match="owner"):
        House(ANCHOR, members, parse_groups([{"name": "X", "owner": "ghost"}]))


def test_monthly_lands_in_the_week_holding_its_day():
    groups = parse_groups([{"name": "G", "chores": [{"name": "Windows", "frequency": "monthly", "day": 15}]}])
    h = House(ANCHOR, parse_members([{"name": "Jake"}]), groups)
    weeks = [n for n in range(-1, 9) if h.items_for("jake", week(n), h.assignments(week(n)))]
    assert [week(n) for n in weeks] == [date(2026, 12, 14), date(2027, 1, 11)]
    with pytest.raises(RosterError, match="day must be"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "frequency": "monthly", "day": 31}]}])
    with pytest.raises(RosterError, match="only applies to monthly"):
        parse_groups([{"name": "G", "chores": [{"name": "x", "day": 3}]}])
