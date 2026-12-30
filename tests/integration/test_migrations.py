from conftest import migrate
from sqlalchemy import Engine, inspect


def test_migration_round_trip(clean_db: Engine) -> None:
    migrate(clean_db, "base")
    expected = {
        "layers",
        "experiments",
        "variants",
        "experiment_metrics",
        "exposures",
        "conversions",
        "experiment_audit",
        "api_keys",
        "alembic_version",
    }
    for _ in range(2):
        migrate(clean_db, "head")
        assert set(inspect(clean_db).get_table_names()) == expected
        with clean_db.connect() as conn:
            assert (
                conn.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                == "0001_initial"
            )
        migrate(clean_db, "base")
        assert set(inspect(clean_db).get_table_names()) == {"alembic_version"}
        with clean_db.connect() as conn:
            assert (
                conn.exec_driver_sql(
                    "SELECT extname FROM pg_extension WHERE extname = 'btree_gist'"
                ).scalar_one()
                == "btree_gist"
            )
    migrate(clean_db, "head")
