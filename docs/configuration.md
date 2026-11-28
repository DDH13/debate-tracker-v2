# Configuration

All settings are read from `.env` via `pydantic-settings` (`app/core/config.py`). A
typo'd variable name is silently ignored rather than erroring, so double-check spelling.

| Variable              | Default    | Purpose                                                         |
|------------------------|------------|------------------------------------------------------------------|
| `ENVIRONMENT`          | `development` | `production` refuses SQLite, `CORS_ORIGINS=["*"]` and `SEED_ON_STARTUP`, forces a `Secure` cookie and hides `/docs`. See [deployment](deployment.md). |
| `DATABASE_URL`         | in-memory SQLite | Postgres (or other SQLAlchemy) connection string. Required in production. |
| `SQL_ECHO`             | `false`    | Log every SQL statement SQLAlchemy executes.                     |
| `SEED_ON_STARTUP`      | `false`    | Run the sample-data seed automatically when the app starts.      |
| `LOG_LEVEL`            | `INFO`     | Level for the app's loggers (`DEBUG` logs import detail, incl. names). |
| `DOCS_ENABLED`         | on in development, off in production | Serve `/docs`, `/redoc` and `/openapi.json`. |
| `LOGIN_MAX_FAILURES` / `LOGIN_WINDOW_SECONDS` | `10` / `900` | Failed sign-ins per email or IP before `POST /auth/login` returns 429 (per worker). `0` disables. |
| `TABBYCAT_BASE_URL`    | unset      | Default Tabbycat instance URL, so it doesn't need to be passed per import request. |
| `TABBYCAT_API_KEY`     | unset      | Default Tabbycat API token, paired with `TABBYCAT_BASE_URL`.     |
| `TABBYCAT_CACHE_DIR`   | unset      | Directory for caching Tabbycat API responses. See [caching](tabbycat-import.md#caching-tabbycat-responses) below. |
| `IMPORT_TRACE`         | `false`    | Verbose per-record tracing during a tournament import.            |
| `CORS_ORIGINS`         | `["*"]`    | The UI origin(s), as a JSON list (e.g. `["https://stats.example.org"]`). An explicit list also turns on credentialed CORS and the cross-site write guard. |
| `SESSION_COOKIE_NAME`  | `dt_session` | Name of the admin session cookie.                              |
| `SESSION_TTL_DAYS`     | `14`       | How long an admin sign-in lasts.                                   |
| `SESSION_COOKIE_SECURE` | `false`   | Mark the session cookie `Secure`. Set `true` in production (HTTPS). |
| `SESSION_COOKIE_SAMESITE` | `lax`   | `lax` / `strict` / `none`. See [authentication](auth.md). |
