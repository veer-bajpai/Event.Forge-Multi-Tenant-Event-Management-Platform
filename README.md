# EventForge

A multi-tenant event hosting platform. Organizations create events, sell tickets, take payments, and check guests in at the door. Each organization's data is isolated from every other's, and access inside an organization is controlled by roles.

- **Organizer console** (`/`): events, ticket types, registrations, door check-in, team roles, audit log
- **Public attendee page** (`/events.html?org=<slug>`): browse published events, reserve tickets, pay, look up a ticket by code
- **REST API** (`/docs` for the interactive OpenAPI UI)

![stack](https://img.shields.io/badge/FastAPI-SQLAlchemy_2-5b3ff2) ![tests](https://img.shields.io/badge/tests-35_passing-0f9d6b) ![license](https://img.shields.io/badge/license-MIT-blue)

## What it demonstrates

| Concern | How it's handled |
|---|---|
| **Multi-tenancy** | Shared schema. Every tenant-owned row carries `org_id`. All `/api/orgs/{org_id}/…` routes go through one `org_context` dependency that checks membership, then every query is filtered by that `org_id`. Non-members get `404` (not `403`), so org existence doesn't leak. |
| **RBAC** | Four roles (`viewer < staff < admin < owner`) enforced by a `require_role()` dependency factory. Admins can't mint or remove owners; the last owner can't be demoted. |
| **Auth** | Short-lived JWT access tokens plus **rotating refresh tokens**. Re-presenting an already-rotated refresh token revokes the whole token family (theft detection). PBKDF2-SHA256 password hashing. Login rate limiting. |
| **No overselling** | Seats are reserved with a single conditional `UPDATE … WHERE sold + qty <= capacity`, so concurrent buyers can't take the last ticket. Unpaid holds expire after 15 minutes and release their seats. |
| **Payments** | Provider-style flow: create intent, then a **HMAC-signed webhook** confirms it. Events are recorded in an idempotency ledger, so replayed webhooks are harmless. A demo mode simulates the provider (see below). |
| **Caching** | Public event listings are cached (Redis, or in-process fallback) and invalidated on every write that changes what attendees see. |
| **Audit trail** | Sensitive actions (event changes, role changes, check-ins, payments) are written to a per-org audit log visible to admins. |

## What's new in v2

- **11 design themes** (Brutal Aurora as the default, plus Aurora, Midnight, Sunrise, Brutalist, Editorial, Neon, Forest, Mono, Candy, Royal), picked per organization under **Branding & payments**. Each theme applies to the console and the public page, with an optional brand color and logo.
- **Payments:** Razorpay Checkout (cards, UPI, netbanking, wallets) with signature verification plus a webhook, and **direct UPI** to the organizer's own UPI ID (QR or deep link, attendee submits the UTR, admin approves). Demo mode is still the default.
- **Refunds:** cancelling a paid booking refunds it automatically through Razorpay. UPI refunds are flagged "refund due" for the organizer to send manually and then mark as done.
- **Event cancellation cascade:** cancelling an event cancels every booking, refunds paid ones, and emails each attendee.
- **Promo codes:** percent or fixed amount off, optional per-event scope, usage limit and expiry. Usage counts are atomic.
- **Waitlist:** sold-out tickets get a "join waitlist" button. When seats free up, the next people on the list are emailed automatically.
- **QR tickets:** every confirmed ticket has a QR code (`/ticket.html?code=…`, linked from the confirmation email). The check-in page scans with the phone camera.
- **Team invitations by email:** single-use links that expire after 7 days and only work for the invited address. Works for people with no account yet.
- **CSV export** of registrations (protected against formula injection), **add-to-calendar (.ics)**, **sales close date**, **event cover images**, and a **14-day sales chart**.
- **Fixes:** a payment that arrives after its seat hold expired now gets the seats back, or is refunded if they're gone, instead of keeping the money without issuing a ticket. Holds awaiting UPI verification don't expire. Public ticket lookup is rate-limited and masks the email. Security headers are added, and the app refuses to start with real payments on the default secret key.

### Setting up payments

| Method | Cost | Setup |
|---|---|---|
| Demo | free, no money moves | default (`PAYMENT_MODE=demo`) |
| **Razorpay** | free signup and test mode, no setup fee or AMC; live mode charges a fee per successful payment | Create keys in the Razorpay dashboard (start with `rzp_test_…`), then set `PAYMENT_MODE=razorpay`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`. Add a webhook to `https://YOUR_DOMAIN/api/webhooks/razorpay` for `payment.captured` and `payment.failed`, and set `RAZORPAY_WEBHOOK_SECRET`. |
| **Direct UPI** | no gateway, so no gateway fee | In the console, open **Branding & payments**, enter your UPI ID and set the currency to INR. Approve each payment once you see the credit in your bank app. |

> Upgrading an existing SQLite database: v2 adds tables and columns, so delete `eventforge.db` and re-run the seed (or add Alembic migrations).

## Architecture

```mermaid
flowchart LR
  A[Attendee browser<br/>events.html] -->|register / pay| API
  O[Organizer browser<br/>index.html] -->|JWT| API
  P[Payment provider] -->|signed webhook| API
  subgraph API[FastAPI app]
    D[org_context + require_role] --> R[routers]
    R --> S[(SQLAlchemy)]
    R --> C[cache]
  end
  S --> PG[(PostgreSQL / SQLite)]
  C --> RD[(Redis / memory)]
```

```
backend/app/
  main.py        app factory, static frontend mount
  config.py      env-driven settings
  models.py      User, Organization, Membership, Event, TicketType, Registration, Payment, AuditLog, …
  deps.py        get_current_user, org_context (tenant gate), require_role (RBAC)
  security.py    password hashing, JWT, webhook signing
  cache.py       Redis-or-memory cache
  routers/       auth, orgs, events, public (attendee + webhooks)
backend/tests/   35 API tests (tenancy, RBAC, refresh rotation, oversell, webhooks, …)
frontend/        index.html + app.js (console), events.html + public.js (attendees), styles.css, api.js
```

## Quick start

### Option A: Docker (PostgreSQL + Redis)

```bash
cp .env.example .env          # then set SECRET_KEY and WEBHOOK_SECRET
docker compose up --build
```

Open <http://localhost:8000>. API docs are at <http://localhost:8000/docs>.

### Option B: local Python (SQLite, no other services)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m scripts.seed                                  # optional demo data
uvicorn app.main:app --reload
```

Open <http://localhost:8000>. With seed data, log in as `demo@example.com` / `demo12345`; the public page is at `/events.html?org=northside`.

## Open in VS Code

```bash
unzip eventforge.zip && code eventforge
```

1. Accept the recommended extensions (Python, Docker) when prompted.
2. Create the environment: in the terminal run `cd backend && python -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt` (Windows: `.venv\Scripts\activate`).
3. Press `Ctrl/Cmd+Shift+P`, choose **Python: Select Interpreter**, and pick the `backend/.venv` one.
4. Open **Run and Debug** (`Ctrl/Cmd+Shift+D`) and start **EventForge API (debug, auto-reload)**, then visit <http://localhost:8000>. Breakpoints in `backend/app/**` work.
5. Run **Seed demo data** from the same dropdown for a ready-made account, or open the **Testing** panel to run the 35 tests.

### Run the tests

```bash
cd backend && python -m pytest -q
```

## Using it

1. **Sign up**, then create an organization (you become its owner).
2. **Events → New event**, add one or more ticket types (price `0` makes a free ticket), then **Publish**.
3. Share the public link from **Overview**. Attendees register with no account; free tickets confirm instantly, paid tickets hold seats for 15 minutes.
4. At the door, open **Check-in** and type or scan the `EF-XXXXXXXX` code. Double scans and unpaid tickets are rejected.
5. **Team** lets admins add existing users by email and assign roles.

### Role permissions

| Action | viewer | staff | admin | owner |
|---|:-:|:-:|:-:|:-:|
| View events, stats, team | ✓ | ✓ | ✓ | ✓ |
| View registrations, check guests in | | ✓ | ✓ | ✓ |
| Create/edit/publish events, ticket types, cancel registrations | | | ✓ | ✓ |
| Manage members (not owners), view audit log | | | ✓ | ✓ |
| Grant/remove owner role | | | | ✓ |

## API overview

| Method & path | Auth | Purpose |
|---|---|---|
| `POST /api/auth/register` · `login` · `refresh` · `logout` | – | Session management |
| `GET /api/auth/me` | user | Current user |
| `POST/GET /api/orgs` | user | Create / list my organizations |
| `GET /api/orgs/{id}/stats` | member | Dashboard figures |
| `GET/POST/PATCH/DELETE /api/orgs/{id}/events…` | member / admin | Events and ticket types |
| `GET /api/orgs/{id}/events/{eid}/registrations` | staff | Attendee list |
| `POST /api/orgs/{id}/check-in` | staff | Check in by code |
| `GET/POST/PATCH/DELETE /api/orgs/{id}/members…` | member / admin | Team management |
| `GET /api/orgs/{id}/audit` | admin | Audit log |
| `GET /api/public/{slug}/events` | – | Cached public listing |
| `POST /api/public/{slug}/events/{eid}/register` | – | Reserve tickets |
| `POST /api/public/registrations/{code}/pay` | – | Create payment intent |
| `POST /api/webhooks/payments` | HMAC | Provider webhook (`X-Signature` = HMAC-SHA256 of body) |

## Payments: demo mode vs. a real provider

With `PAYMENT_MODE=demo` (the default), the public page's **Pay** button calls `/api/public/payments/{ref}/confirm-demo`, which builds a payment event and runs it through the same idempotent handler the real webhook uses. **No money moves.**

To go live, set `PAYMENT_MODE=live` (which disables the demo endpoint), create the intent with your provider's SDK inside `create_payment_intent`, and point the provider's webhook at `/api/webhooks/payments`. If the provider uses a different signature scheme (Stripe's, for instance), adapt `verify_webhook` in `security.py` accordingly.

## Honest limitations

This is a strong foundation, not a finished product. Before real use:

- **Tenant isolation is enforced in application code.** For defense in depth on PostgreSQL, add row-level security policies keyed on `org_id`.
- **Schema is created with `create_all`.** Adopt Alembic migrations for production.
- **Confirmation emails are logged, not sent.** `_send_confirmation` in `routers/public.py` is the hook for SES/SendGrid.
- **Background work uses FastAPI `BackgroundTasks`**, which is in-process. Move to a queue (Celery/RQ/Arq) for retries and durability. (The sibling project *Conduit* shows a database-backed worker.)
- **Direct UPI is verified by a person.** There is no bank API: an admin matches the UTR against their bank app. Use Razorpay if you need automatic confirmation.
- **Camera scanning uses the browser's BarcodeDetector** (Chrome/Edge/Android). On other browsers, type the code instead.
- **Access tokens live in `localStorage`** for simplicity. Prefer httpOnly cookies plus CSRF protection for a hardened deployment.
- Tests run on SQLite. The Docker setup targets PostgreSQL 16 and Redis 7 but wasn't exercised in the environment this was built in, so treat the first `docker compose up` as a smoke test.

## Roadmap ideas

Alembic migrations, PostgreSQL RLS, partial refunds, seat maps, recurring events, WhatsApp ticket delivery, Stripe/PayPal adapters for non-INR markets, multi-language public pages.

## License

MIT. See [LICENSE](LICENSE).
