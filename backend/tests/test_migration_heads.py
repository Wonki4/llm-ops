"""The migrations end in one head.

The backend starts with ``alembic upgrade head`` (scripts/entrypoint.sh), which fails when two
migrations were added on the same parent, as when two branches that each add one are merged.
"""

from pathlib import Path

from alembic.script import ScriptDirectory

MIGRATIONS = Path(__file__).parents[1] / "migrations"


def test_migrations_end_in_one_head():
    heads = ScriptDirectory(str(MIGRATIONS)).get_heads()
    assert len(heads) == 1, (
        f"'alembic upgrade head' fails with several heads: {sorted(heads)}. "
        "Point down_revision of the migration that is not merged yet at the other head, "
        "or add a migration whose down_revision lists them all."
    )
