# Zeredia PMS — Backend

Django REST API backend for the Zeredia / Al Hilal property management
frontend. Built so far: **Auth, Properties, Rooms, Tenants/Bookings/
Approvals, Receivables, Expenses, and Dashboard**. Brokers and Reports are
designed for but not yet built — see [Roadmap](#roadmap).

## Stack

| Concern            | Choice                                   |
|---------------------|-------------------------------------------|
| Framework           | Django 5 + Django REST Framework           |
| Auth                | JWT via `djangorestframework-simplejwt`   |
| Database            | PostgreSQL (SQLite fallback for local dev) |
| Config              | `django-environ` — everything env-driven, nothing hardcoded |
| API docs            | `drf-spectacular` (OpenAPI 3 + Swagger UI + Redoc) |
| Filtering           | `django-filter`                            |
| CORS                | `django-cors-headers`                      |
| Static files         | `whitenoise`                               |
| Prod server          | `gunicorn`                                 |

## Why nothing is hardcoded

- Secrets, DB URL, allowed hosts, CORS origins, JWT lifetimes → all read
  from environment variables (`.env` locally, real env vars in prod).
- The first admin account is created by `manage.py bootstrap_superadmin`,
  which reads `BOOTSTRAP_SUPERADMIN_*` from the environment — no seeded
  users/passwords anywhere in the codebase or migrations.
- Property "groups" (e.g. "Al Hilal", "Zeredia") are a real `PropertyGroup`
  model, not a fixed choices list — a super_admin can add a new portfolio
  group at any time via the API/admin with no code change.
- Room assets (e.g. "King Bed", "AC") are rows in a `RoomAsset` table, not
  a hardcoded list — any asset name can be attached to any room.
- Room types, property types, addresses, etc. are free-text fields rather
  than fixed enums, since the frontend treats them the same way.
- Expense categories (e.g. "Electricity", "Common Expense") are rows in an
  `ExpenseCategory` table, same pattern as `PropertyType` — the two with
  special behaviour ("Common Expense" splitting across properties,
  "Advance Return" being subtracted rather than added) are driven by real
  boolean flags on that row, not by matching on the category's name.

## Project layout

```
config/
  settings/base.py      # shared settings, all values from env
  settings/dev.py        # local dev overrides (sqlite fallback, loose CORS)
  settings/prod.py       # hardened production overrides
  urls.py                 # /api/v1/... + /api/docs/ (Swagger) + /api/redoc/
apps/
  common/                 # TimeStampedModel base, shared permissions, error envelope
  accounts/                # custom User model (role + property scoping), JWT login
  properties/              # PropertyGroup, Property
  rooms/                   # Room, RoomAsset, RoomDiscountPeriod
  tenants/                 # Tenant (bookings/approvals), TenantDocument, TenantDiscountPeriod
  receivables/              # Payment, PaymentTransaction, CustomIncome(Category)
  expenses/                 # ExpenseCategory, Expense
  dashboard/               # role-scoped occupancy + financials summary endpoint
```

## Local setup

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env: set DJANGO_SECRET_KEY, BOOTSTRAP_SUPERADMIN_*, etc.
# leave DATABASE_URL blank to use the local SQLite fallback

python manage.py migrate
python manage.py bootstrap_superadmin   # creates the first super_admin
python manage.py runserver
```

API root: `http://localhost:8000/api/v1/`
Swagger UI: `http://localhost:8000/api/docs/`
Redoc: `http://localhost:8000/api/redoc/`
Django admin: `http://localhost:8000/admin/`

### Docker

```bash
cp .env.example .env   # fill in real values
docker compose up --build
```
This runs Postgres + the app, applies migrations, and bootstraps the
super_admin automatically on container start.

## Roles

- **super_admin** — full CRUD on everything, sees every property/room and
  (once built) every financial figure.
- **staff** — tied to exactly one `Property` via `user.property`. Every
  list/detail endpoint automatically scopes to that property; staff get a
  read-only view and a `404` (not `403`) on other properties' objects, so
  the existence of other properties is never leaked. Staff cannot write to
  Properties or Rooms at all (matches the frontend, where only super_admin
  sees the "Edit" button on these screens).

Create staff accounts via `POST /api/v1/auth/users/` (super_admin only) or
the Django admin — pass `role: "staff"` and a `property` ID.

## API reference (v1)

### Auth
| Method | Path | Notes |
|---|---|---|
| POST | `/auth/login/` | `{username, password}` → `{access, refresh, user}` |
| POST | `/auth/refresh/` | `{refresh}` → `{access}` |
| POST | `/auth/logout/` | `{refresh}` → blacklists it |
| GET  | `/auth/me/` | current user profile |
| CRUD | `/auth/users/` | super_admin only — manage staff/admin accounts |

### Properties
| Method | Path | Notes |
|---|---|---|
| CRUD | `/properties/groups/` | portfolio groups (super_admin writes, everyone reads) |
| CRUD | `/properties/` | role-scoped; includes annotated room-count stats |

### Rooms
| Method | Path | Notes |
|---|---|---|
| CRUD | `/rooms/` | role-scoped; nested `assets` (string list) and `discount_periods` |

Example room payload (create/update):
```json
{
  "property": "<property-uuid>",
  "number": "101",
  "floor": 1,
  "room_type": "Studio",
  "rent": "1800.00",
  "rent_term": "monthly",
  "status": "vacant",
  "assets": ["Bed", "Wardrobe", "AC", "Kitchen"],
  "discount_periods": [
    {"from_month": "2026-05", "to_month": "2026-07", "discounted_rent": "1500.00", "note": "Inaugural offer"}
  ]
}
```
`assets` and `discount_periods` are fully replaced on every write, matching
the frontend's editor UX (it always resubmits the whole list/schedule).

### Tenants (also serves Bookings / Approvals / To-Be-Vacated)
| Method | Path | Notes |
|---|---|---|
| CRUD | `/tenants/` | role-scoped; staff get a restricted field set (no ID/advance/agreed-rent/discounts) |
| POST | `/tenants/{id}/approve/` | super_admin only — activates the tenancy, creates the first advance + rent `Payment`s |
| POST | `/tenants/{id}/reject/` | super_admin only — deletes a pending booking |
| POST | `/tenants/{id}/check-out/` | super_admin only — marks an active tenancy checked out |
| GET | `/tenants/to-be-vacated/` | active tenancies checking out within `?within_days=` (default 30) |

### Receivables
| Method | Path | Notes |
|---|---|---|
| CRUD | `/receivables/payments/` | super_admin only; `status` is always computed, never stored |
| POST | `/receivables/payments/{id}/record-payment/` | records one collection (full or partial) |
| POST | `/receivables/payments/record-by-room/` | bulk-records several payments for one room in one call |
| GET | `/receivables/payments/outstanding-by-room/?room=<uuid>` | not-yet-fully-paid receivables for a room |
| CRUD | `/receivables/custom-income/categories/`, `/receivables/custom-income/` | one-off income not tied to a tenancy |
| GET | `/receivables/summary/` | stat-card figures for the Receivables page |

### Expenses
| Method | Path | Notes |
|---|---|---|
| CRUD | `/expenses/categories/` | super_admin only; `splits_across_properties` / `is_advance_return` flags drive behaviour |
| CRUD | `/expenses/` | super_admin only; `property` required unless the category is company-wide |
| GET | `/expenses/summary/?property=<uuid>` | operational total, advance-returns total, outflow, per-category breakdown; company-wide categories are split by the real active-property count when a `property` filter is given |

Example expense payload (create):
```json
{
  "category_id": "<electricity-category-uuid>",
  "property_id": "<property-uuid>",
  "amount": "450.00",
  "method": "bank",
  "description": "DEWA - August",
  "vendor": "DEWA",
  "date": "2026-08-28"
}
```
A "Common Expense" entry (company-wide) omits `property_id` entirely; an
"Advance Return" entry may optionally include `tenant_id` to link the
refund back to the tenancy it belongs to.

### Dashboard
| Method | Path | Notes |
|---|---|---|
| GET | `/dashboard/summary/` | role-scoped occupancy counts, per-property/per-group breakdowns, and (super_admin only) `financials` — `net_revenue` is gross collected minus every expense (operational + advance returns) |

## Roadmap (next modules, same architecture)

- **Brokers** — commission calculation (7.5% / 3.75% based on stay length)
  and broker payment tracking.
- **Reports** — date-ranged income/expense/occupancy reporting, sourcing
  from the modules above.

Each module reuses the same `TimeStampedModel` base, the same
`IsSuperAdminOrReadOnly`/`IsSuperAdmin` permission pattern, and extends
`/dashboard/summary/` with additional (backward-compatible) keys.

## WhatsApp rent reminders (AiSensy)

`apps/notifications` sends each tenant a WhatsApp reminder **5 days before**
an unpaid payment's due date.

- **Command:** `python manage.py send_rent_reminders` (`--dry-run` to preview,
  `--days N` to override, `--scheduled` for the hourly scheduler mode).
- **Who gets it:** ACTIVE tenants with a payment (rent or advance) due in
  exactly `WHATSAPP_REMINDER_DAYS_BEFORE` days that is not fully paid. The
  message carries the *outstanding balance*.
- **No duplicates:** one `WhatsAppReminder` row per (payment, due date). Failed
  sends are retried on later runs (max `WHATSAPP_REMINDER_MAX_ATTEMPTS`).
- **Scheduling:** the `scheduler` service in `docker-compose.yml`, or a cron /
  platform job running `python manage.py send_rent_reminders --scheduled`
  hourly.
- **Config:** the `AISENSY_*` / `WHATSAPP_*` variables in `.env.example`.
  Reminders stay off until `AISENSY_ENABLED=true`.
- **Template:** placeholder order is defined in
  `apps/notifications/services.py::build_template_params`; the request shape
  is in `apps/notifications/aisensy.py::build_payload`.
