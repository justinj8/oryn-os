"""The query tool says which tables there are, and that list is what the database really lets it read."""

import re

from sqlalchemy import text

from oryn.core.db import owner_session
from oryn.models import Base
from oryn.tools.catalog import WAREHOUSE
from oryn.tools.registry import default_registry


async def test_the_description_names_exactly_the_tables_it_can_read() -> None:
    async with owner_session() as s:
        rows = await s.execute(
            text(
                "select table_name from information_schema.role_table_grants "
                "where grantee = 'oryn_warehouse' and privilege_type = 'SELECT'"
            )
        )
        readable = set(rows.scalars())
    assert set(WAREHOUSE) == readable
    said = default_registry().get("db.query").spec.description
    for table, columns in WAREHOUSE.items():
        assert table in said
        names = re.findall(r"[a-z_]+", re.sub(r"\(.*?\)", "", columns))
        assert names and set(names) <= set(Base.metadata.tables[table].columns.keys()), table
