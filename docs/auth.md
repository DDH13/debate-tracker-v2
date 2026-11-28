# Authentication

Reads (`GET`) on the tournament/people/stats endpoints are public. Every write on them
(imports, merges, `/stats/refresh`, CRUD) and everything under `/api/v1/admin` needs a
signed-in **board** user; `volunteer` users can sign in but get `403` there.

```bash
make user EMAIL=chair@example.com NAME="Chair"                  # board user, prompts for password
make user EMAIL=vol@example.com NAME="Volunteer" ROLE=volunteer
```

| Endpoint | Purpose |
|---|---|
| `POST /auth/login` | `{email, password}` → sets an httpOnly session cookie, returns the user. |
| `POST /auth/logout` | Revokes the session and clears the cookie. |
| `GET /auth/me` | The signed-in user, or `401`. |
| `/admin/users` | Board-only user management: list/create, `PATCH` (name, email, role, `is_active`), `POST /admin/users/{id}/password`. The last active board user can't be demoted or deactivated. |

Sessions are server-side rows (`authsession`, only the token's sha256 is stored), so
deactivating a user or resetting their password signs them out immediately.

The cookie defaults assume the UI and API share an origin (the UI's Vite dev proxy, or a
reverse proxy in production). If they're ever split across sites, set
`SESSION_COOKIE_SAMESITE=none` and an explicit `CORS_ORIGINS` list (credentialed CORS
follows from the explicit list). Either way, with an explicit list every `POST` / `PUT` /
`PATCH` / `DELETE` whose `Origin` (or `Referer`) is neither the API's own host, the
forwarding proxy's host (`X-Forwarded-Host`) nor a listed origin gets a 403, so the session
cookie can't be ridden from another site. Requests with neither header (scripts, `curl`)
pass. Failed sign-ins are throttled (`LOGIN_MAX_FAILURES`), and expired session rows are
purged at startup and on every login.

