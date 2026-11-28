# Registration import

Schools register each year through the DC's Google Form. Export the responses tab as CSV
(File → Download → CSV) and import it — a **dry run by default**:

```bash
make import-registrations CSV=reg-2025.csv YEAR=2025
```

Each row resolves to an institution by exact name key (`St. Joseph's` = `St Josephs`). Rows
with only *similar* matches are listed as AMBIGUOUS with suggestions and block the import —
fuzzy matches are never applied automatically. Decide them in a JSON mapping file
(`<institution id>` to link, `"new"` to create) and apply:

```json
{"WESLEY COLLEGE COLOMBO": 108, "Gateway College, Kandy": "new"}
```

```bash
make import-registrations CSV=reg-2025.csv YEAR=2025 MAP=map-2025.json ARGS="--paid-on-submission --apply"
```

Per school this creates the year's membership (registration date, payment proof and request
letter links; several submissions for one school collapse into one membership), adds each
representative as a contact (WhatsApp numbers normalized to `+94…`, a teacher in charge
preferred as primary), and closes the school's open outreach leads. `--fee 5000` records a
fee; `--paid-on-submission` marks memberships paid on the submission date when a payment
proof is attached. Re-running the same sheet changes nothing, and existing values are only
ever filled in, never overwritten.

Keep the CSV and mapping file out of the repo — they hold students' contact details, and the
mapping's ids are specific to one database.
