# Experiment desk

From the repository root run `docker compose up --build` and open
[the dashboard](http://127.0.0.1:8050) after the two totals print.
Plain `docker compose up` builds a missing image on a clean checkout.
Use `docker compose down` to discard the sandbox. A new demo needs a
fresh database because the first administrator can only be created once.
Do not restart just the desk container. Data is temporary.

The dashboard has no login. Use an isolated local Docker host. Only
127.0.0.1:8050 is published. The API runs inside the app container on its
own loopback interface. PostgreSQL trusts the private Compose network.
No database port is published. Do not attach other services to that network.
Use only synthetic data. The scripts never print the generated API keys.

If Docker is unavailable, use a fresh disposable PostgreSQL 16 database,
set EXP_DATABASE_URL to its postgresql+psycopg URL and run
`uv sync --locked --extra demo` followed by `uv run python -m dashboard.demo`.
The launcher migrates and issues keys. The dashboard and seed use HTTP
for every experiment operation. Seeding performs 1,926 assignment requests
and can take a minute. The example uses the Dash development server.

## A two-minute walkthrough

1. Open search-ranking. Synthetic conversion probabilities are 30% and
   36%. The true relative lift is 20%, and the demo collects exactly the 1,926
   users its own planner asks for. About one random seed in five would miss the
   lift at that size. This fixed seed finds it. Sampling means the displayed
   estimate will differ. Compare its interval with that target.
2. Switch to missing-exposures. It is the same change with the same true lift,
   but the new page sends 60% of its buyers to checkout before their exposure
   event is delivered. The report shows a large, highly significant loss. Only
   the sample ratio check reveals that the data is wrong, and the line below it names
   the cause: 201 buyers were never recorded as seeing the page. In 300 simulated runs
   of this scenario, the false loss appeared every time and the check caught 289 of
   them, or 96% (`tests/statistical/test_tracking_bug.py`). A lucky split hid the rest.
3. Enter today's conversion and the smallest lift worth finding, and read how
   many users that needs. Create a draft with a new lowercase slug. Start at 10% traffic,
   ramp to 50%, pause, start again and stop. Refresh after a conflict.
   A draft uses its own layer. A name collision can leave an unused layer.
4. Completion requires stop, planned sample and closed windows. Quality
   and maturity are independent. Refresh to update the 30-second windows.
   Sparse revenue remains a warning even when quality checks pass.

[Healthy example](healthy.png) · [Broken example](broken.png)

CI repeats this walkthrough in Chrome on every push. With the demo running, do the
same yourself with `mkdir -p shots` and
`uv run --with playwright==1.56.0 python tests/browser/walkthrough.py shots`.
