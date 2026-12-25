"""Real installs, in real containers, arranged as a ladder of levels.

A package rather than a plain directory, so its modules have names of their own.
Its conftest is `e2e.conftest` beside the root `conftest`, and its ladder script
is `e2e.matrix` beside the `matrix` package. As bare modules on `pythonpath`, each
pair was one name, and mypy refused to check either. The scripts run as
`PYTHONPATH=tests uv run python -m e2e.matrix`, as `mutation`'s do.
"""
