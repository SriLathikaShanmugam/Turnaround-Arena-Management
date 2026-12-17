# Turnaround: arena event scheduler
Books arena spaces and resources without clashes, counting setup and teardown.

Approved events get a downloadable invitation card with a confirmation number.

## Run (Python 3.9+, nothing to install)
    python backend/app.py        # http://localhost:8000
    python -m unittest discover tests

Demo logins (password `demo1234`): admin@demo.com, ops@demo.com, organiser@demo.com

## Structure and stack
    Browser (frontend/index.html) -> JSON API (backend/app.py) -> rules.py -> SQLite (db.py)
Standard library only, so it runs on a clean machine.

    users 1-n events n-1 layouts n-1 spaces
    users 1-n sessions; events 1-n needs n-1 resources

The schema script and seed data are in db.py. Settings are in .env.example (set them as shell variables).

## API (token in the Authorization header)
- POST /api/signup, /api/login: email, password
- GET /api/public, /api/meta, /api/events, /api/schedule
- POST /api/events or /api/events/{id}: title, layout_id, attendance, start, end, setup, teardown, weeks, needs
- POST /api/events/{id}/{check|submit|approve|reject|changes|cancel}
- GET /api/dashboard (ops, admin); POST /api/events/{id}/announce
- POST /api/estimate: attendance
Errors are {"error": "..."} with 400, 401, 403, 404, 409 or 413.

## Assumptions and limitations
- Venue time is UTC+4; weekly events are approved or cancelled as a whole.
- Estimates and announcement text are rule-based templates; set GROQ_API_KEY (free tier) for AI announcements and form filling (not tested with a live key).
- The resource calendar has week and day detail, no month view.
- Sessions do not expire; no HTTPS or login rate limit.

## Architecture
```mermaid
flowchart LR
  Browser --> app.py --> rules.py --> SQLite
  app.py --> SQLite
  rules.py -. optional .-> Groq
```

## Database
```mermaid
erDiagram
  users ||--o{ events : requests
  users ||--o{ sessions : has
  spaces ||--o{ layouts : offers
  layouts ||--o{ events : hosts
  events ||--o{ needs : requires
  resources ||--o{ needs : supplies
```

## Maintenance, notifications and audit (backend/features.py)
- GET/POST /api/maintenance, POST /api/maintenance/{id} (ops, admin)
- GET /api/notifications, POST /api/notifications/read (own only)
- GET /api/audit (admin)

```mermaid
erDiagram
  users ||--o{ notifications : receives
  users ||--o{ audit : performs
  users ||--o{ maintenance : schedules
  spaces |o--o{ maintenance : has
  resources |o--o{ maintenance : has
```

## Reports and formulas
- POST /api/analytics, /api/report (ops, admin); POST /api/ics (approved events)
- Venue use % = booked hours incl. setup and teardown / (daily open hours x days)
- Resource use % = mean over active resources of (allocated units x hours / stock x 24 x days)
- Approval rate % = approved / (approved + rejected)
