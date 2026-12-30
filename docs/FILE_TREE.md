# Repository plan

The paths below are the target layout, not a claim that later phases exist.
Phase 0 contained the brief and four blueprint files. The initial migration now owns the DDL.

```text
exp-platform-core/
├── AGENTS.md
├── docs/
│   ├── FILE_TREE.md
│   ├── API.md
│   ├── ARCHITECTURE.md
│   └── PHASE2.md
├── .gitignore
├── pyproject.toml
├── uv.lock
├── .github/workflows/ci.yml
├── src/exp_platform/
│   ├── __init__.py
│   ├── domain/
│   │   ├── __init__.py
│   │   ├── assignment.py
│   │   ├── lifecycle.py
│   │   └── statistics.py
│   ├── db/
│   │   ├── __init__.py
│   │   ├── keys.py
│   │   ├── tables.py
│   │   ├── repositories.py
│   │   └── sql/
│   │       ├── population.sql
│   │       └── metric_totals.sql
│   ├── api/
│   │   ├── __init__.py
│   │   ├── routes/
│   │   │   ├── __init__.py
│   │   │   ├── experiments.py
│   │   │   ├── assignments.py
│   │   │   ├── ingestion.py
│   │   │   └── results.py
│   │   ├── schemas.py
│   │   ├── dependencies.py
│   │   └── errors.py
│   ├── observability/
│   │   ├── logging.py
│   │   ├── metrics.py
│   │   └── health.py
│   ├── config.py
│   └── main.py
├── alembic.ini
├── migrations/
│   ├── env.py
│   └── versions/
│       └── 0001_initial.py
├── tests/
│   ├── unit/
│   │   ├── test_assignment.py
│   │   ├── test_assignment_distribution.py
│   │   ├── test_assignment_properties.py
│   │   └── test_lifecycle.py
│   ├── integration/
│   │   ├── conftest.py
│   │   ├── test_concurrency.py
│   │   ├── test_migrations.py
│   │   ├── test_http.py
│   │   ├── test_experiments.py
│   │   ├── test_ingestion.py
│   │   ├── test_metric_sql.py
│   │   └── test_operations.py
│   └── statistical/
│       ├── test_inference.py
│       └── test_simulations.py
├── dashboard/app.py
├── scripts/
│   ├── bootstrap_admin.py
│   ├── seed_demo.py
│   └── load_test.py
├── Dockerfile
├── compose.yaml
└── README.md
```

Phase 1 introduces assignment, unit tests, tooling and CI. Phase 2 adds the
database, migration, lifecycle, assignment API and first-admin bootstrap. Phases 3–5 add ingestion,
reporting and operations in that order. Phase 3 includes the opposite-order retry race. Phase 4 validates
the inference gates with coverage simulations. Phase 6 introduces the dashboard,
local stack and seeded demo. Phase 7 adds load evidence and the README.
The optional Spark job is not part of this repository.
