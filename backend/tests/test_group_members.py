"""Putting many people in an access group, taking them out, and reading a page of them."""

import pytest
from sqlalchemy import text

from app.services.group_members import add, add_ahead, page_of, remove
from app.services.personal_access import add_grant_entry, remove_grant_entry

LISTS = {
    "NULL": None,
    "EMPTY": [],
    "NONE": ["no-default-models"],
    "ALL": ["all-proxy-models"],
    "OTHER": ["a"],
    "HAS_IT": ["a", "vip"],
    "ONLY_IT": ["vip"],
    "NONE_AND_IT": ["no-default-models", "vip"],
    "ALL_AND_IT": ["vip", "all-proxy-models"],
}


async def people(db, **lists):
    for user_id, models in lists.items():
        await db.execute(
            text('INSERT INTO "LiteLLM_UserTable"(user_id, models) VALUES (:id, :models)'),
            {"id": user_id, "models": models},
        )


async def access(db) -> dict:
    return {row.user_id: row.models for row in await db.execute(text('SELECT * FROM "LiteLLM_UserTable"'))}


@pytest.fixture
def commits(db, monkeypatch):
    """How often something was committed."""
    done, commit = [], db.commit

    async def counted():
        done.append(1)
        await commit()

    monkeypatch.setattr(db, "commit", counted)
    return done


# ─── The same as for one person ───────────────────────────────


async def test_adding_does_what_it_does_for_one_person(db):
    await people(db, **LISTS)
    one_by_one = {user_id: add_grant_entry(models, "vip") for user_id, models in LISTS.items()}
    assert await add(db, "vip", LISTS) == {user_id for user_id, models in one_by_one.items() if models is not None}
    assert await access(db) == {user_id: models or LISTS[user_id] for user_id, models in one_by_one.items()}


@pytest.mark.parametrize("everybody", [False, True])
async def test_removing_does_what_it_does_for_one_person(db, everybody):
    await people(db, **LISTS)
    one_by_one = {user_id: remove_grant_entry(models, "vip") for user_id, models in LISTS.items()}
    assert await remove(db, "vip", None if everybody else list(LISTS)) == 4
    assert await access(db) == {user_id: models or LISTS[user_id] for user_id, models in one_by_one.items()}


async def test_only_the_named_people_change(db):
    await people(db, KIM=["a"], LEE=["a"], PARK=["vip"], CHOI=["vip"])
    assert await add(db, "vip", ["KIM", "KIM", "UNKNOWN"]) == {"KIM"}
    assert await remove(db, "vip", ["PARK", "LEE", "UNKNOWN"]) == 1
    assert await access(db) == {"KIM": ["a", "vip"], "LEE": ["a"], "PARK": ["no-default-models"], "CHOI": ["vip"]}


# ─── Many ─────────────────────────────────────────────────────


async def test_twelve_thousand_people_in_three_steps(db, commits):
    await db.execute(
        text(
            """INSERT INTO "LiteLLM_UserTable"(user_id, models)
               SELECT 'U' || i, '{a}' FROM generate_series(1, 12000) i"""
        )
    )
    ids = [f"U{i}" for i in range(1, 12001)]
    assert len(await add(db, "vip", ids)) == 12_000 and len(commits) == 3
    assert await add(db, "vip", ids) == set()
    commits.clear()
    assert await remove(db, "vip", None) == 12_000 and len(commits) in (3, 4)
    assert {tuple(models) for models in (await access(db)).values()} == {("a",)}


# ─── People LiteLLM does not know yet ─────────────────────────


async def test_people_get_the_group_ahead_of_their_first_login(db):
    await people(db, LEE=["a"])
    assert await add_ahead(db, "vip", {"KIM": "kim@example.com", "PARK": None}) == {"KIM", "PARK"}
    rows = await db.execute(text('SELECT * FROM "LiteLLM_UserTable" WHERE models = \'{vip}\' ORDER BY user_id'))
    assert [(r.user_id, r.user_email, r.spend, r.metadata) for r in rows] == [
        ("KIM", "kim@example.com", 0, {"portal_pregrant": True}),
        ("PARK", None, 0, {"portal_pregrant": True}),
    ]


async def test_who_signed_in_meanwhile_gets_it_too_and_is_not_marked(db):
    await people(db, KIM=None, LEE=["vip"])
    assert await add_ahead(db, "vip", {"KIM": "kim@example.com", "LEE": None}) == {"KIM"}
    row = (await db.execute(text('SELECT * FROM "LiteLLM_UserTable" WHERE user_id = \'KIM\''))).one()
    assert (row.models, row.metadata, row.user_email) == (["vip"], None, None)


# ─── A page ───────────────────────────────────────────────────


@pytest.fixture
async def sixty(db):
    """60 people in the group, some of whom the portal knows."""
    await people(db, **{f"U{i:02}": ["vip"] if i % 2 else ["glm-5", "vip"] for i in range(60)}, OTHER=["a"])
    known = [("U07", "hong@example.com", "홍길동"), ("U08", "100%@example.com", "Kim_Lee"), ("OTHER", "o@x.com", "홍")]
    for user_id, email, name in known:
        await db.execute(
            text("INSERT INTO custom_users(user_id, email, display_name) VALUES (:id, :email, :name)"),
            {"id": user_id, "email": email, "name": name},
        )
    return db


async def test_a_page_and_how_many_there_are(sixty):
    total, first = await page_of(sixty, sixty, ["vip"], "", 1, 50)
    assert total == 60 and [row["user_id"] for row in first] == [f"U{i:02}" for i in range(50)]
    assert first[0] == {"user_id": "U00", "models": ["glm-5", "vip"]}
    total, second = await page_of(sixty, sixty, ["vip"], "", 2, 50)
    assert total == 60 and [row["user_id"] for row in second] == [f"U{i:02}" for i in range(50, 60)]
    assert await page_of(sixty, sixty, ["vip"], "", 3, 50) == (60, [])


async def test_any_of_several_names(sixty):
    total, _ = await page_of(sixty, sixty, ["glm-5", "a"], "", 1, 50)
    assert total == 31


@pytest.mark.parametrize(
    ("search", "found"),
    [
        ("u5", [f"U{i}" for i in range(50, 60)]),
        ("길동", ["U07"]),
        ("HONG@", ["U07"]),
        ("%", ["U08"]),
        ("_", ["U08"]),
        ("nobody", []),
    ],
)
async def test_a_search_looks_at_all_of_them_by_id_name_and_email(sixty, search, found):
    total, rows = await page_of(sixty, sixty, ["vip"], search, 1, 50)
    assert (total, [row["user_id"] for row in rows]) == (len(found), found)
