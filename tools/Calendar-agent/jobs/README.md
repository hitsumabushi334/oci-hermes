# Retention job

`retention_runner.py` exposes `run_once(database_path)` for the host scheduler.
Run it periodically (for example hourly or daily) against the Calendar Agent's
SQLite database. The sweep deletes searchable references whose event end plus
two local calendar days has passed, while retaining recurring parents with
future occurrences. It is safe to run repeatedly.
