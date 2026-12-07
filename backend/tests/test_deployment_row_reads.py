"""A deployment row stays readable after its changes are flushed.

The portal's sessions are async and cannot lazy-load: reading a column that a flush expired raises
MissingGreenlet. ``updated_at`` is set by the database on every UPDATE, so an endpoint that changed
the row, flushed and then serialized it answered 500 after doing its work.
"""

from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from app.db.models.custom_model_deployment import CustomModelDeployment
from tests.test_deployment_reapply import _row


@compiles(JSONB, "sqlite")
def _jsonb_on_sqlite(element, compiler, **kw):
    return "JSON"


def test_a_flushed_change_leaves_no_column_to_reload():
    engine = create_engine("sqlite://")
    CustomModelDeployment.__table__.create(engine)
    with Session(engine) as db:
        dep = _row(recipe_id=None, live_changes={"basis": "applied", "pools": {}})
        db.add(dep)
        db.flush()
        db.refresh(dep)

        dep.live_changes = None  # what a discard or an import does after the cluster call
        db.flush()

        assert inspect(dep).unloaded == set()
        assert dep.updated_at is not None
