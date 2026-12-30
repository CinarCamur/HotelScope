"""Frozen v1.3 expectations, independent of the current ORM and migration guards."""

import hashlib
import json

from tests.migration_safeguards import semantic_catalog


# Compiled from 9a25d76's PostgreSQL metadata. Preserve column order and
# every named definition, including checks that Alembic cannot compare.
DDL = {
    "columns": (19, "c957bad7ed6540a9e64b7c6319087d515768b137ee3baa074bd5222c9e45a4f7"),
    "constraints": (226, "2442a51ba7cd2cc90307df34e2fe8acf8c0ffc34a42551488c358f93f30def3e"),
    "indexes": (23, "09c9115e832e3cc1ed1eccf457aee8115fce91d5ed75647a86c1491f914023ec"),
    "enums": (13, "8cd2e96e2b4124af937eb0a1aa75d4fbbd61a20f505220b5200a538ef266aefb"),
}

# Installed on PostgreSQL 17 at b83c29e41f06 before updating the ORM.
# Includes Alembic, constraint indexes, ownership, column ACLs and enum labels.
CATALOG = {
    "relations": (90, "bc5e0838b4369ba545cfd915c5ec8aa5c4efc3786653f06fa764463db596f87a"),
    "columns": (242, "e6d88fd27094a7e3f5b9c45ff7eba0c5d0886b6c585657503efb5e5250c182d0"),
    "constraints": (227, "d5faa6437e1cbb873438ea8a09886ede2f3ba0f1edbe9b516aaaf99a1c54ed0c"),
    "indexes": (70, "98f2c3ae53ed16927e93695382f8669c8805cdc1a4630a3419cd4ea49fcbb917"),
    "enums": (54, "4dd626484e296ed68de11460fbc72d833f5e1ce91a7259c4d972b6b630d89ccc"),
}


def signature(definitions):
    encoded = json.dumps(definitions, sort_keys=True).encode()
    return len(definitions), hashlib.sha256(encoded).hexdigest()


def check_parent(case, conn):
    catalog = semantic_catalog(conn)
    for group, expected in CATALOG.items():
        case.assertEqual(signature([list(row) for row in catalog[group]]), expected, group)
