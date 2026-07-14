"""Per-user query scoping helpers.

Every data router filters reads and stamps writes with the acting user id.
When uid is None (single-user/dev), scoping is a no-op so existing behaviour and
tests are unchanged.
"""


def owned(stmt, model, uid):
    """Add a WHERE user_id = uid clause unless uid is None."""
    return stmt if uid is None else stmt.where(model.user_id == uid)


def get_owned(db, model, obj_id, uid):
    """Fetch a row by id only if the acting user owns it (or uid is None)."""
    row = db.get(model, obj_id)
    if row is None:
        return None
    if uid is not None and getattr(row, "user_id", None) != uid:
        return None
    return row
