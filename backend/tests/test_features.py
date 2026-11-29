import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from sqlalchemy import update

from app import mailer, payments
from app.config import settings
from app.database import SessionLocal
from app.models import Registration, utcnow
from conftest import signup
from test_api import make_event, make_org


def register(client, org, ev, tt, qty=1, email="a@example.com", **extra):
    return client.post(f"/api/public/{org['slug']}/events/{ev['id']}/register",
                       json={"ticket_type_id": tt["id"], "attendee_name": "Asha", "attendee_email": email,
                             "quantity": qty, **extra})


def regs(client, h, org, ev):
    return client.get(f"/api/orgs/{org['id']}/events/{ev['id']}/registrations", headers=h).json()


# ------------------------------------------------------------------ promo codes
def test_promo_code_discount_and_usage_limit(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=1000, capacity=10)
    r = client.post(f"/api/orgs/{org['id']}/promo-codes", headers=h,
                    json={"code": "early50", "percent_off": 50, "max_uses": 1})
    assert r.status_code == 201 and r.json()["code"] == "EARLY50"
    reg = register(client, org, ev, tt, qty=2, promo_code="early50").json()
    assert reg["total_cents"] == 1000 and reg["discount_cents"] == 1000
    # used up; seats are not leaked by the failed attempt
    assert register(client, org, ev, tt, promo_code="EARLY50").status_code == 400
    assert register(client, org, ev, tt, promo_code="nope").status_code == 400
    pub = client.get(f"/api/public/{org['slug']}/events").json()
    assert pub["events"][0]["ticket_types"][0]["remaining"] == 8


def test_full_discount_confirms_instantly(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=500)
    client.post(f"/api/orgs/{org['id']}/promo-codes", headers=h, json={"code": "COMP", "percent_off": 100})
    assert register(client, org, ev, tt, promo_code="comp").json()["status"] == "confirmed"


# ------------------------------------------------------------------ waitlist + cancellation + refunds
def test_waitlist_notified_when_seat_released(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], capacity=1)
    assert register(client, org, ev, tt).status_code == 201
    url = f"/api/public/{org['slug']}/events/{ev['id']}/waitlist"
    assert client.post(url, json={"ticket_type_id": tt["id"], "name": "W", "email": "w@example.com"}).json()["result"] == "waitlisted"
    assert client.post(url, json={"ticket_type_id": tt["id"], "name": "W", "email": "w@example.com"}).json()["result"] == "already_waitlisted"
    mailer.outbox.clear()
    reg_id = regs(client, h, org, ev)[0]["id"]
    assert client.post(f"/api/orgs/{org['id']}/registrations/{reg_id}/cancel", headers=h).status_code == 200
    assert any(m["to"] == "w@example.com" and "Seats opened" in m["subject"] for m in mailer.outbox)
    wl = client.get(f"/api/orgs/{org['id']}/events/{ev['id']}/waitlist", headers=h).json()
    assert wl[0]["notified_at"]


def test_waitlist_rejected_when_seats_available(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], capacity=3)
    r = client.post(f"/api/public/{org['slug']}/events/{ev['id']}/waitlist",
                    json={"ticket_type_id": tt["id"], "name": "W", "email": "w@example.com"})
    assert r.status_code == 409


def _pay_demo(client, code):
    ref = client.post(f"/api/public/registrations/{code}/pay").json()["payment_ref"]
    assert client.post(f"/api/public/payments/{ref}/confirm-demo").json()["registration_status"] == "confirmed"


def test_cancel_paid_registration_refunds(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=2000)
    reg = register(client, org, ev, tt).json()
    _pay_demo(client, reg["code"])
    reg_id = regs(client, h, org, ev)[0]["id"]
    client.post(f"/api/orgs/{org['id']}/registrations/{reg_id}/cancel", headers=h)
    row = regs(client, h, org, ev)[0]
    assert row["status"] == "cancelled" and row["payment_status"] == "refunded"
    assert client.get(f"/api/orgs/{org['id']}/stats", headers=h).json()["refunded_cents"] == 2000


def test_cancelling_event_cascades(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=0, capacity=5)
    register(client, org, ev, tt, email="x@example.com")
    register(client, org, ev, tt, email="y@example.com")
    mailer.outbox.clear()
    assert client.patch(f"/api/orgs/{org['id']}/events/{ev['id']}", headers=h, json={"status": "cancelled"}).status_code == 200
    assert all(r["status"] == "cancelled" for r in regs(client, h, org, ev))
    assert {m["to"] for m in mailer.outbox} >= {"x@example.com", "y@example.com"}
    # can't silently reopen a cancelled event
    assert client.patch(f"/api/orgs/{org['id']}/events/{ev['id']}", headers=h, json={"status": "published"}).status_code == 409


def test_payment_after_hold_expired_retakes_seats(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=1000, capacity=1)
    reg = register(client, org, ev, tt).json()
    ref = client.post(f"/api/public/registrations/{reg['code']}/pay").json()["payment_ref"]
    with SessionLocal() as db:  # age the hold past 15 minutes
        db.execute(update(Registration).values(created_at=utcnow() - timedelta(minutes=30)))
        db.commit()
    regs(client, h, org, ev)  # triggers the reaper
    assert client.get(f"/api/public/registrations/{reg['code']}").json()["status"] == "cancelled"
    # money arrives late: seat is still free, so the booking is revived instead of the money being kept
    assert client.post(f"/api/public/payments/{ref}/confirm-demo").json()["registration_status"] == "confirmed"


def test_late_payment_with_no_seat_is_refunded(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=1000, capacity=1)
    reg = register(client, org, ev, tt).json()
    ref = client.post(f"/api/public/registrations/{reg['code']}/pay").json()["payment_ref"]
    with SessionLocal() as db:
        db.execute(update(Registration).values(created_at=utcnow() - timedelta(minutes=30)))
        db.commit()
    assert register(client, org, ev, tt, email="b@example.com").status_code == 201  # reaper frees, B takes it
    assert client.post(f"/api/public/payments/{ref}/confirm-demo").json()["registration_status"] == "cancelled"
    row = [r for r in regs(client, h, org, ev) if r["code"] == reg["code"]][0]
    assert row["payment_status"] == "refunded"


# ------------------------------------------------------------------ UPI direct
def test_upi_direct_flow(client, alice):
    h = alice[0]
    org = make_org(client, h)
    assert client.patch(f"/api/orgs/{org['id']}", headers=h,
                        json={"upi_vpa": "acme@okaxis", "upi_payee_name": "Acme Events"}).status_code == 200
    ev, tt = make_event(client, h, org["id"], price=49900)
    reg = register(client, org, ev, tt).json()
    assert "upi" in reg["payment_methods"]
    intent = client.post(f"/api/public/registrations/{reg['code']}/pay", json={"method": "upi"}).json()
    assert intent["upi"]["uri"].startswith("upi://pay?pa=acme%40okaxis") and "am=499.00" in intent["upi"]["uri"]
    assert intent["upi"]["qr_svg"].startswith("<svg")
    ref = intent["payment_ref"]
    assert client.post(f"/api/public/payments/{ref}/upi-submit", json={"utr": "bad"}).status_code == 422
    assert client.post(f"/api/public/payments/{ref}/upi-submit", json={"utr": "412345678901"}).status_code == 200
    # waiting for verification: the hold must survive the reaper
    with SessionLocal() as db:
        db.execute(update(Registration).values(created_at=utcnow() - timedelta(minutes=30)))
        db.commit()
    row = regs(client, h, org, ev)[0]
    assert row["status"] == "pending" and row["payment_status"] == "awaiting_verification" and row["upi_utr"] == "412345678901"
    assert client.get(f"/api/orgs/{org['id']}/stats", headers=h).json()["payments_to_verify"] == 1
    r = client.post(f"/api/orgs/{org['id']}/payments/{row['payment_id']}/upi-verify?approve=true", headers=h)
    assert r.json()["result"] == "processed"
    assert client.get(f"/api/public/registrations/{reg['code']}").json()["status"] == "confirmed"
    # cancelling a UPI payment can't refund automatically: it's flagged for the organizer
    client.post(f"/api/orgs/{org['id']}/registrations/{row['id']}/cancel", headers=h)
    row = regs(client, h, org, ev)[0]
    assert row["payment_status"] == "refund_pending"
    assert client.post(f"/api/orgs/{org['id']}/payments/{row['payment_id']}/mark-refunded", headers=h).json()["result"] == "refunded"


def test_upi_requires_inr(client, alice):
    h = alice[0]
    org = make_org(client, h)
    r = client.patch(f"/api/orgs/{org['id']}", headers=h, json={"upi_vpa": "acme@okaxis", "currency": "USD"})
    assert r.status_code == 400


# ------------------------------------------------------------------ Razorpay (API mocked)
@pytest.fixture()
def razorpay(monkeypatch):
    monkeypatch.setattr(settings, "payment_mode", "razorpay")
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_abc")
    monkeypatch.setattr(settings, "razorpay_key_secret", "secret123")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "whsec")
    calls = []

    def fake(method, path, json=None):
        calls.append((method, path, json))
        if path == "/orders":
            return {"id": f"order_{len(calls)}", "amount": json["amount"]}
        return {"id": "rfnd_1"}
    monkeypatch.setattr(payments, "_rzp", fake)
    return calls


def test_razorpay_checkout_verify_webhook_and_refund(client, alice, razorpay):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=2500)
    reg = register(client, org, ev, tt, qty=2).json()
    intent = client.post(f"/api/public/registrations/{reg['code']}/pay", json={"method": "razorpay"}).json()
    assert intent["razorpay"]["key_id"] == "rzp_test_abc" and razorpay[0][2]["amount"] == 5000
    order_id = intent["payment_ref"]
    # a forged signature is rejected
    bad = {"razorpay_order_id": order_id, "razorpay_payment_id": "pay_1", "razorpay_signature": "x"}
    assert client.post("/api/public/payments/razorpay/verify", json=bad).status_code == 400
    sig = hmac.new(b"secret123", f"{order_id}|pay_1".encode(), hashlib.sha256).hexdigest()
    ok = client.post("/api/public/payments/razorpay/verify", json={**bad, "razorpay_signature": sig}).json()
    assert ok["registration_status"] == "confirmed"
    # the server-to-server webhook for the same payment is a harmless duplicate
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_1", "order_id": order_id}}}}).encode()
    wsig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
    assert client.post("/api/webhooks/razorpay", content=body, headers={"X-Razorpay-Signature": "nope"}).status_code == 401
    assert client.post("/api/webhooks/razorpay", content=body, headers={"X-Razorpay-Signature": wsig}).json()["result"] == "duplicate"
    # cancelling refunds through the Razorpay API
    reg_id = regs(client, h, org, ev)[0]["id"]
    client.post(f"/api/orgs/{org['id']}/registrations/{reg_id}/cancel", headers=h)
    assert ("POST", "/payments/pay_1/refund", {"amount": 5000, "speed": "normal"}) in razorpay
    assert regs(client, h, org, ev)[0]["payment_status"] == "refunded"


def test_razorpay_webhook_alone_confirms(client, alice, razorpay):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"], price=900)
    reg = register(client, org, ev, tt).json()
    order_id = client.post(f"/api/public/registrations/{reg['code']}/pay").json()["payment_ref"]
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_9", "order_id": order_id}}}}).encode()
    sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
    assert client.post("/api/webhooks/razorpay", content=body, headers={"X-Razorpay-Signature": sig}).json()["result"] == "processed"
    assert client.get(f"/api/public/registrations/{reg['code']}").json()["status"] == "confirmed"


def test_demo_endpoint_disabled_outside_demo(client, alice, razorpay):
    assert client.post("/api/public/payments/anything/confirm-demo").status_code == 404


# ------------------------------------------------------------------ invitations
def test_invitation_flow(client, alice):
    h = alice[0]
    org = make_org(client, h)
    r = client.post(f"/api/orgs/{org['id']}/invitations", headers=h, json={"email": "new@example.com", "role": "staff"})
    assert r.status_code == 201
    token = r.json()["invite_link"].rsplit("/", 1)[1]
    # someone else can't use it
    other, _ = signup(client, "other@example.com")
    assert client.post("/api/orgs/invitations/accept", headers=other, json={"token": token}).status_code == 403
    newbie, _ = signup(client, "new@example.com")
    assert client.post("/api/orgs/invitations/accept", headers=newbie, json={"token": token}).json()["role"] == "staff"
    assert client.post("/api/orgs/invitations/accept", headers=newbie, json={"token": token}).status_code == 404  # single use
    assert client.get(f"/api/orgs/{org['id']}/events", headers=newbie).status_code == 200


def test_admin_cannot_invite_owner(client, alice, bob):
    ha, hb = alice[0], bob[0]
    org = make_org(client, ha)
    client.post(f"/api/orgs/{org['id']}/members", headers=ha, json={"email": "bob@globex-events.com", "role": "admin"})
    r = client.post(f"/api/orgs/{org['id']}/invitations", headers=hb, json={"email": "x@example.com", "role": "owner"})
    assert r.status_code == 403


# ------------------------------------------------------------------ branding, export, QR, calendar, privacy
def test_org_theme_settings_and_public_branding(client, alice, bob):
    h = alice[0]
    org = make_org(client, h)
    assert client.patch(f"/api/orgs/{org['id']}", headers=h, json={"theme": "neon", "brand_color": "#ff0080"}).status_code == 200
    assert client.patch(f"/api/orgs/{org['id']}", headers=h, json={"theme": "not-a-theme"}).status_code == 422
    assert client.get(f"/api/public/{org['slug']}/events").json()["organization"]["theme"] == "neon"
    client.post(f"/api/orgs/{org['id']}/members", headers=h, json={"email": "bob@globex-events.com", "role": "staff"})
    assert client.patch(f"/api/orgs/{org['id']}", headers=bob[0], json={"theme": "mono"}).status_code == 403


def test_csv_export_qr_ics_and_masked_lookup(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"])
    reg = client.post(f"/api/public/{org['slug']}/events/{ev['id']}/register",
                      json={"ticket_type_id": tt["id"], "attendee_name": "=HYPERLINK(evil)", "attendee_email": "zed@example.com"}).json()
    csv = client.get(f"/api/orgs/{org['id']}/events/{ev['id']}/registrations.csv", headers=h)
    assert csv.status_code == 200 and reg["code"] in csv.text and "'=HYPERLINK" in csv.text
    qr = client.get(f"/api/public/registrations/{reg['code']}/qr.svg")
    assert qr.headers["content-type"].startswith("image/svg") and b"<svg" in qr.content
    ics = client.get(f"/api/public/{org['slug']}/events/{ev['id']}/calendar.ics")
    assert "BEGIN:VEVENT" in ics.text and "SUMMARY:Launch Party" in ics.text
    assert client.get(f"/api/public/registrations/{reg['code']}").json()["attendee_email"] == "ze•@example.com"


def test_lookup_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "lookup_rate_limit", 3)
    codes = [client.get("/api/public/registrations/EF-NOPE").status_code for _ in range(5)]
    assert codes[:3] == [404] * 3 and codes[-1] == 429


def test_sales_window_closes(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"])
    past = (utcnow() - timedelta(hours=1)).isoformat()
    client.patch(f"/api/orgs/{org['id']}/events/{ev['id']}", headers=h, json={"sales_end_at": past})
    assert register(client, org, ev, tt).status_code == 409


def test_stats_daily_series(client, alice):
    h = alice[0]
    org = make_org(client, h)
    ev, tt = make_event(client, h, org["id"])
    register(client, org, ev, tt, qty=3)
    s = client.get(f"/api/orgs/{org['id']}/stats", headers=h).json()
    assert len(s["daily"]) == 14 and s["daily"][-1]["tickets"] == 3
