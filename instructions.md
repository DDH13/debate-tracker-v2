# Production access and deployments (for agents)

These notes cover where production runs, how to reach Vercel and Neon, and the traps that
have broken production before. Never paste secret values (DB URLs, passwords, tokens) into
chat, files or commits.

## Workflow: develop locally, deploy only when the user says so

**The user develops locally. Nothing reaches Vercel or Neon until the user explicitly asks
for a deploy** ("deploy", "ship it", "merge and deploy"). Approval covers that one deploy,
not later ones.

- Work, test and verify against the **local** stack only (below). Never point a local
  server, script or test at the Neon database unless the user asks for that specific task.
- **Automatic production deploys are off** (`"git": {"deploymentEnabled": {"main": false}}`
  in both repos' `vercel.json`, since 2026-11-29). Pushing or merging to `main` no longer
  deploys; production changes only through `vercel deploy --prod` (Deploying below). Don't
  run `vercel deploy --prod` / `vercel redeploy` / `vercel promote` without the user's
  go-ahead, and don't push or merge to `main` unless asked either. PRs still get preview
  deployments, which don't touch production.
- Don't change Vercel env vars or project settings, or run SQL in the Neon console,
  without the user's go-ahead either.
- When the user asks to deploy, follow **Deploying** below.

### Local stack

| Piece | Command | URL |
|---|---|---|
| Postgres | local server, database `debate_tracker_v2` (`DATABASE_URL` in this repo's `.env`) | |
| API | `make dev` (gunicorn with reload) in this repo | http://localhost:8000 (`/docs`, `/health`) |
| UI | `npm run dev` in `../debate-tracker-v2-ui` | http://localhost:5173, Vite proxies `/api` to `localhost:8000` |

- `make test` (backend) and `npx tsc -b` + `npx oxlint` (UI) before calling anything done.
- New columns or indexes need an additive `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` /
  `make db-indexes` locally; note them so the same change can be applied to Neon at deploy
  time (see Neon below). There are no migrations.
- For a throwaway environment (e.g. testing sign-in flows), run the API with
  `DATABASE_URL=sqlite:///<scratch>/test.db` and create a test user with a generated
  password in a script; delete it afterwards.

### Deploying (only when asked)

1. Commit on a feature branch, push it, open a PR in each repo that changed.
2. Wait for the PR's `Vercel` check, then `vercel curl /health --deployment <preview-url>`
   on the API preview (a green build doesn't prove the app imports).
3. If the models changed, apply the additive schema changes to Neon first (SQL Editor),
   since `create_all` won't add columns or indexes.
4. Merge (merge commit, matching history). This does **not** deploy.
5. Deploy each changed repo from a clean export of `main` (never from the working copy: it
   has `.env` and other local files; the backend's `.vercelignore` is only a backstop).
   Deploy the API before the UI when both changed:
   ```bash
   export PATH=~/.nvm/versions/node/v22.23.4/bin:$PATH
   R=debate-tracker-v2            # or debate-tracker-v2-ui
   D=<scratchpad>/deploy-$R
   git -C ~/Code/personal/$R fetch -q origin
   git -C ~/Code/personal/$R worktree add --detach $D origin/main
   cd $D && vercel link --yes --project $R --scope ddh13s-projects && rm -f .env.local
   vercel deploy --prod --yes     # builds on Vercel, prints the deployment URL, updates the alias
   cd - && git -C ~/Code/personal/$R worktree remove --force $D
   ```
6. Run **Checking a deploy**. The first request after idle can take ~30 s (function cold
   start plus Neon waking up); retry before calling it broken. To roll back, `vercel ls
   $R --prod` and `vercel promote <previous-deployment-url>` (with the user's go-ahead).
7. Fast-forward local `main`, delete the merged branch, and tell the user what shipped.

## Where things run

| Piece | Where | Identifier |
|---|---|---|
| API (this repo) | Vercel, Python serverless functions | project `debate-tracker-v2`, team `ddh13s-projects`, https://debate-tracker-v2.vercel.app |
| UI (`../debate-tracker-v2-ui`) | Vercel, static Vite build | project `debate-tracker-v2-ui`, https://debate-tracker-v2-ui.vercel.app |
| Database | Neon Postgres (connected through the Vercel integration) | project `orange-wind-72396190` ("debate-tracker-v2-db"), branch `main` (`br-wandering-feather-ao4dj0lm`), database `neondb` |

- **Deploys:** production deploys only via `vercel deploy --prod` (auto deploys from `main`
  are off). Every PR gets a preview deployment, which shows up as the `Vercel` check on the
  PR.
- **Topology:** the UI calls the API through its own `vercel.json` rewrite
  (`/api/:path*` → `https://debate-tracker-v2.vercel.app/api/:path*`). The browser only
  sees the UI's domain, so the session cookie stays first-party (`SameSite=Lax`). See
  `docs/deployment.md` for the alternative split-origin setup.
- **Merging is not a deploy.** See Deploying above.
- **Two board areas in the UI**, sharing one sign-in (`/admin/login`, session cookie):
  - `/admin`, the **DC Console**: schools, finance, squads, trips, people, tasks, tournament
    ops (registrations) and the judge registry.
  - `/data`, **Results**: Tabbycat imports (`/data/imports`), Needs attention (`/data`),
    tournament / round / team / debate editing, the ballot editor (`/data/debates/<id>`),
    debater and judge add / edit / delete / merge / split, and Recompute stats
    (`/data/stats`).

  Both are board-only, and volunteers only get `/admin/my-tasks`. The old console URLs
  (`/admin/imports`, `/admin/stats`, `/admin/participants`, `/admin/debaters/<id>`) redirect
  to `/data`.
- **Needs attention** is read from the stored data, not from an import report. A debate is
  flagged while it has no winner, no panel, no counted ballot, a tied panel, or a prelim ballot
  missing speeches, and it stays flagged until it is fixed. The flags come from
  `GET /admin/results/attention` and `GET /admin/tournaments/{id}/debates`.
- **The winner follows the ballots.** It is the majority of counted ballots. A tie, or
  deleting the last counted ballot, clears it, and the editor asks before doing either.
  A debate can have a winner set by hand only while it has no counted ballot.
- **Tabbycat imports don't work on the Vercel deployment.** The runner is a background
  thread, and Vercel freezes the function once the response is sent, so a batch stays
  "Waiting to check" until the stale sweep fails it. The check also stages responses on
  local disk, which isn't shared between instances. Run imports from a local backend pointed
  at Neon instead: the user puts Neon's **direct** (non-pooled, no `-pooler` in the host)
  connection string in their local `.env` as `DATABASE_URL`, runs `make dev` + the UI's
  `npm run dev`, imports at `http://localhost:5173/data/imports`, then puts the local URL
  back. The direct URL matters: the runner holds a session-level `pg_advisory_lock`, which
  the transaction-mode pooler doesn't support. Never write the Neon URL to a file yourself.
- **Profiles don't update when results are edited.** Rankings, percentiles and field means
  change only after **Recompute stats** (`POST /stats/refresh`). Other pages update
  straight away.

## Vercel CLI

The CLI is installed globally under Node 22. The shell's default Node 16 can't run it, and
`nvm use` hangs in agent shells, so put Node 22 on PATH explicitly:

```bash
export PATH=~/.nvm/versions/node/v22.23.4/bin:$PATH
vercel whoami        # should print ddh13
```

If it says "Logged out", ask the user to run `! PATH=~/.nvm/versions/node/v22.23.4/bin:$PATH vercel login`.
The login is interactive, so the agent can't do it.

Most commands need a linked project. **Link in a throwaway scratch directory, never in the
repo**, and delete the `.env.local` that `vercel link` writes, because it contains pulled
environment variables:

```bash
cd <scratchpad>/vl
vercel link --yes --project debate-tracker-v2 --scope ddh13s-projects
rm -f .env.local
```

Useful commands, all run from the linked directory:

```bash
vercel ls debate-tracker-v2 --prod                        # recent production deployments
vercel logs -e production -n 50 --json                    # runtime logs (last 30 min only)
vercel logs --deployment <deployment-url> -n 30 --json    # one deployment's logs
vercel curl /health --deployment <deployment-url> -- -s -w ' HTTP %{http_code}'
vercel env ls production                                  # names only; values are hidden
printf 'value' | vercel env add NAME production           # add a variable
vercel redeploy <latest-prod-deployment-url> --target production   # apply env changes (go-ahead needed)
```

- **Logs are kept for about 30 minutes** on the Hobby plan, and `--since` beyond that
  errors. To catch a failure, make the failing request first, then read the logs. The
  traceback is in the `data.message` field of the JSON lines; the plain output splits it
  line by line in reverse order.
- **Previews are behind Vercel Authentication**, so plain `curl` gets a 302. Use
  `vercel curl ... --deployment <url>`, which bypasses the protection.
- **`DATABASE_URL` is marked sensitive.** `vercel env pull` writes `[SENSITIVE]` instead of
  the value. Use the Neon console when you need the database.
- **Changing an env var does nothing until a redeploy.** Changing production env vars or
  account settings needs the user's go-ahead.

### Production env vars (as of 2026-11-29)

| Variable | Value / note |
|---|---|
| `ENVIRONMENT` | `production`. Startup refuses SQLite, wildcard CORS and `SEED_ON_STARTUP`, forces a `Secure` cookie, and returns 404 for `/docs` and `/openapi.json`. |
| `CORS_ORIGINS` | `["https://debate-tracker-v2-ui.vercel.app"]`. **A new UI domain (custom domain, renamed project) must be added here**, or every console write gets 403 from the cross-site write guard. |
| `DATABASE_URL` (+ `POSTGRES_*`, `PG*`) | Set by the Neon integration. The app rewrites `postgres://` to psycopg 3 itself. |
| `SESSION_COOKIE_SECURE` | `true` (forced anyway in production). |

## Neon (database)

The user is logged in to the Neon console in Chrome. Use the **SQL Editor** through Claude
in Chrome:

1. Open https://console.neon.tech/app/projects/orange-wind-72396190, then in the sidebar
   go to **Postgres database → SQL Editor**. Building the editor URL by hand gives "Not
   found". Check that the branch is `main` and the database is `neondb`.
2. To replace the query: click in the editor, press `cmd+a`, press `Delete`, type the SQL,
   then click **Run**.
3. Read results with `get_page_text`, or `find` "query result cell text".

Quirks:
- The editor auto-closes quotes and brackets. Typed queries containing `"` can end up with
  stray characters at the end, which makes a trailing extra statement error. Prefer
  queries without double quotes.
- Typing a very long script (several KB) can time out the browser tool, although the text
  usually still lands. Take a screenshot before clicking Run.
- Get a compact overview with one `string_agg(...)` row rather than a wide table, e.g.
  ```sql
  select string_agg(table_name || '.' || column_name || ':' || data_type, ' ' order by table_name, column_name)
  from information_schema.columns where table_schema = 'public'
  ```

**Schema changes:** there are no migrations.
- The app's startup `create_all` adds missing **tables** only, never columns, indexes or
  enum labels.
- When the models change, compare the Neon columns and enums (`pg_enum`) against
  `SQLModel.metadata`.
- Fix drift with additive SQL in the editor: `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`,
  and `CREATE INDEX IF NOT EXISTS` (generate these locally with
  `sqlalchemy.schema.CreateIndex(ix, if_not_exists=True)` compiled for postgres).
- Native enum labels are the member **names** (`SCHOOL`, not `school`).
- The data is experimental (the user said it may be dropped and recreated), but prefer
  in-place fixes: recreating loses the console user accounts, and only the user can recreate
  those (`make user` prompts for a password). Ask before anything destructive.

## Traps that have broken production

1. **Never name a directory under `app/` `public`.** Vercel's Python bundler drops
   `public/` directories from the function, which produces `ModuleNotFoundError` at import
   and a 500 `FUNCTION_INVOCATION_FAILED` on every route. This took production down from the
   public-stats PR until 2026-11-29. The packages are `public_site`, and
   `tests/test_production.py` guards against it coming back.
2. **The Python version is pinned by `.python-version` (3.14).** Without it Vercel used 3.12,
   which evaluates annotations eagerly and broke `date: date | None` in a model with a field
   named `date`. The code relies on 3.14 semantics.
3. **A green Vercel build doesn't mean the app imports.** Import errors only show up at
   request time, so always hit `/health` on the preview.
4. **Serverless limits.** Console Tabbycat imports (background thread + staged files on
   local disk), the in-process caches and the login throttle all assume a long-running
   server. On Vercel, imports are unreliable and cold starts take about 10 s. Moving the API
   to a container host (Render, Fly or Railway, using the `Dockerfile`) is the recommended
   fix. See `docs/deployment.md`.
5. **Schema drift** (see above). For example, a leftover NOT NULL `tournament.format`
   column would have made every tournament import fail.

## Checking a deploy

```bash
A=https://debate-tracker-v2.vercel.app; U=https://debate-tracker-v2-ui.vercel.app
curl -s $A/health                                   # {"status":"ok","database":"ok"}
curl -s -o /dev/null -w '%{http_code}\n' $A/docs    # 404 in production
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Origin: https://evil.example" $A/api/v1/auth/logout   # 403
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Origin: $U" $U/api/v1/auth/logout                     # 204
curl -s "$U/api/v1/public/tournaments?limit=1"      # real data through the UI rewrite
```

Then open the UI in Chrome (for example a `/tournaments/<id>` page) and check that
`read_console_messages` shows no errors. Signed out, `/data` and `/admin` should redirect to
`/admin/login`, and `curl $A/api/v1/admin/results/attention` should return 401. Only the
user can check the signed-in pages, because the agent can't enter their password. The first request after idle can take about 10 s
(function cold start plus Neon waking its compute; up to ~30 s).
