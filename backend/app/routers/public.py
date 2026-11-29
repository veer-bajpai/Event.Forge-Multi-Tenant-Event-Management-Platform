"""Attendee-facing endpoints (no login) + payment webhooks."""
import io
import json
import logging
import secrets
import uuid
from datetime import timedelta

import segno
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .. import audit, mailer, payments
from ..cache import cache, public_events_key
from ..config import settings
from ..database import get_db
from ..models import Event, Organization, Payment, Registration, TicketType, WaitlistEntry, utcnow
from ..schemas import (RazorpayVerifyIn, RegisterAttendeeIn, StartPaymentIn, UpiSubmitIn,
                       WaitlistIn)
from ..security import sign_webhook, verify_webhook
from ..services import (process_payment_event, release_expired, reserve_seats, apply_promo,
                        HOLD_MINUTES)

log = logging.getLogger("eventforge")
router = APIRouter(tags=["public"])

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def _org(db: Session, slug: str) -> Organization:
    org = db.scalar(select(Organization).where(Organization.slug == slug))
    if not org:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    return org


def _org_public(org: Organization) -> dict:
    return {"name": org.name, "slug": org.slug, "theme": org.theme, "brand_color": org.brand_color,
            "logo_url": org.logo_url, "currency": org.currency, "support_email": org.support_email,
            "payment_methods": _methods(org)}


def _methods(org: Organization) -> list[str]:
    m = []
    if payments.razorpay_enabled():
        m.append("razorpay")
    if org.upi_vpa and org.currency == "INR":
        m.append("upi")
    if settings.payment_mode == "demo":
        m.append("demo")
    return m


def _public_event(ev: Event) -> dict:
    now = utcnow()
    return {
        "id": ev.id, "title": ev.title, "description": ev.description, "venue": ev.venue,
        "cover_url": ev.cover_url,
        "starts_at": ev.starts_at.isoformat(), "ends_at": ev.ends_at.isoformat() if ev.ends_at else None,
        "sales_open": not (ev.sales_end_at and ev.sales_end_at < now) and ev.starts_at > now,
        "ticket_types": [{"id": t.id, "name": t.name, "price_cents": t.price_cents,
                          "remaining": max(0, t.capacity - t.sold)} for t in ev.ticket_types],
    }


def _rate_limit(request: Request, bucket: str, limit: int) -> None:
    ip = request.client.host if request.client else "x"
    if cache.incr(f"rl:{bucket}:{ip}", 60) > limit:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Try again in a minute.")


@router.get("/api/public/{slug}/events")
def public_events(slug: str, db: Session = Depends(get_db)):
    org = _org(db, slug)
    key = public_events_key(org.id)
    cached = cache.get(key)
    if cached is None:
        evs = db.scalars(select(Event).options(selectinload(Event.ticket_types))
                         .where(Event.org_id == org.id, Event.status == "published", Event.starts_at > utcnow())
                         .order_by(Event.starts_at)).all()
        cached = [_public_event(e) for e in evs]
        cache.set(key, cached, settings.public_cache_ttl)
    return {"organization": _org_public(org), "events": cached}


def _published(db: Session, org: Organization, event_id: int) -> Event:
    ev = db.scalar(select(Event).options(selectinload(Event.ticket_types))
                   .where(Event.id == event_id, Event.org_id == org.id, Event.status == "published"))
    if not ev:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    return ev


@router.get("/api/public/{slug}/events/{event_id}")
def public_event(slug: str, event_id: int, db: Session = Depends(get_db)):
    org = _org(db, slug)
    return {**_public_event(_published(db, org, event_id)), "organization": _org_public(org)}


@router.get("/api/public/{slug}/events/{event_id}/calendar.ics")
def event_ics(slug: str, event_id: int, db: Session = Depends(get_db)):
    """Add-to-calendar file (Google Calendar, Apple, Outlook all import .ics)."""
    org = _org(db, slug)
    ev = _published(db, org, event_id)
    fmt = lambda d: d.strftime("%Y%m%dT%H%M%SZ")
    end = ev.ends_at or ev.starts_at + timedelta(hours=2)
    esc = lambda s: (s or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")
    body = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//EventForge//EN", "BEGIN:VEVENT",
                        f"UID:event-{ev.id}@eventforge", f"DTSTAMP:{fmt(utcnow())}", f"DTSTART:{fmt(ev.starts_at)}",
                        f"DTEND:{fmt(end)}", f"SUMMARY:{esc(ev.title)}", f"LOCATION:{esc(ev.venue)}",
                        f"DESCRIPTION:{esc(ev.description)}", "END:VEVENT", "END:VCALENDAR", ""])
    return Response(body, media_type="text/calendar",
                    headers={"Content-Disposition": f'attachment; filename="event-{ev.id}.ics"'})


@router.post("/api/public/{slug}/events/{event_id}/register", status_code=201)
def register_attendee(slug: str, event_id: int, body: RegisterAttendeeIn, bg: BackgroundTasks,
                      request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "register", 30)
    org = _org(db, slug)
    ev = db.scalar(select(Event).where(Event.id == event_id, Event.org_id == org.id,
                                       Event.status == "published"))
    if not ev:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    if ev.starts_at < utcnow():
        raise HTTPException(status.HTTP_409_CONFLICT, "This event has already started")
    if ev.sales_end_at and ev.sales_end_at < utcnow():
        raise HTTPException(status.HTTP_409_CONFLICT, "Ticket sales for this event have closed")
    tt = db.scalar(select(TicketType).where(TicketType.id == body.ticket_type_id,
                                            TicketType.event_id == ev.id, TicketType.org_id == org.id))
    if not tt:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket type not found")

    release_expired(db, tt.id)
    if not reserve_seats(db, tt.id, body.quantity):
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Not enough tickets left for that ticket type")

    subtotal = tt.price_cents * body.quantity
    try:
        promo, discount = apply_promo(db, org.id, ev.id, body.promo_code, subtotal)
    except HTTPException:
        db.rollback()
        raise
    total = subtotal - discount
    reg = Registration(org_id=org.id, event_id=ev.id, ticket_type_id=tt.id,
                       code="EF-" + "".join(secrets.choice(_ALPHABET) for _ in range(8)),
                       attendee_name=body.attendee_name.strip(), attendee_email=body.attendee_email.lower(),
                       quantity=body.quantity, total_cents=total, discount_cents=discount,
                       promo_code_id=promo.id if promo else None,
                       status="confirmed" if total == 0 else "pending")
    db.add(reg)
    db.flush()
    audit.record(db, org.id, "registration.created", "registration", reg.id, code=reg.code, qty=reg.quantity,
                 promo=promo.code if promo else None)
    db.commit()
    cache.delete(public_events_key(org.id))
    if reg.status == "confirmed":
        bg.add_task(mailer.ticket_email, reg.attendee_email, reg.code, ev.title)
    return _reg_view(db, reg, ev, tt)


@router.post("/api/public/{slug}/events/{event_id}/waitlist", status_code=201)
def join_waitlist(slug: str, event_id: int, body: WaitlistIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "waitlist", 20)
    org = _org(db, slug)
    ev = _published(db, org, event_id)
    tt = next((t for t in ev.ticket_types if t.id == body.ticket_type_id), None)
    if not tt:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket type not found")
    if tt.capacity - tt.sold > 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Tickets are still available. Book one now!")
    try:
        db.add(WaitlistEntry(org_id=org.id, event_id=ev.id, ticket_type_id=tt.id,
                             name=body.name.strip(), email=body.email.lower()))
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"result": "already_waitlisted"}
    return {"result": "waitlisted"}


def _mask(email: str) -> str:
    name, _, domain = email.partition("@")
    return (name[:2] + "•" * max(1, len(name) - 2)) + "@" + domain


def _reg_view(db: Session, reg: Registration, ev: Event, tt: TicketType, mask=False) -> dict:
    pay = db.scalar(select(Payment).where(Payment.registration_id == reg.id).order_by(Payment.id.desc()))
    org = db.get(Organization, reg.org_id)
    return {"code": reg.code, "status": reg.status, "attendee_name": reg.attendee_name,
            "attendee_email": _mask(reg.attendee_email) if mask else reg.attendee_email,
            "quantity": reg.quantity, "total_cents": reg.total_cents, "discount_cents": reg.discount_cents,
            "currency": org.currency, "org_slug": org.slug, "org_name": org.name, "theme": org.theme,
            "event_id": ev.id, "event_title": ev.title, "event_starts_at": ev.starts_at.isoformat(), "venue": ev.venue,
            "ticket_name": tt.name, "checked_in": reg.checked_in_at is not None,
            "payment_status": pay.status if pay else None,
            "payment_methods": _methods(org) if reg.status == "pending" else [],
            "hold_expires_at": (reg.created_at + timedelta(minutes=HOLD_MINUTES)).isoformat()
            if reg.status == "pending" else None}


def _by_code(db: Session, code: str) -> Registration:
    reg = db.scalar(select(Registration).where(Registration.code == code.strip().upper()))
    if not reg:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No registration with that code")
    return reg


@router.get("/api/public/registrations/{code}")
def lookup(code: str, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "lookup", settings.lookup_rate_limit)  # codes are bearer secrets: slow down guessing
    reg = _by_code(db, code)
    return _reg_view(db, reg, db.get(Event, reg.event_id), db.get(TicketType, reg.ticket_type_id), mask=True)


@router.get("/api/public/registrations/{code}/qr.svg")
def ticket_qr(code: str, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "lookup", settings.lookup_rate_limit)
    reg = _by_code(db, code)
    buf = io.BytesIO()
    segno.make(reg.code, error="m").save(buf, kind="svg", scale=8, border=2, dark="#111", xmldecl=False)
    svg = buf.getvalue()
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "private, max-age=3600"})


# ------------------------------------------------------------------ payments
def _pending(db: Session, code: str) -> Registration:
    reg = _by_code(db, code)
    if reg.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Registration is {reg.status}; nothing to pay")
    return reg


def _open_payment(db: Session, reg: Registration, provider: str) -> Payment | None:
    return db.scalar(select(Payment).where(Payment.registration_id == reg.id, Payment.provider == provider,
                                           Payment.status == "requires_payment"))


@router.post("/api/public/registrations/{code}/pay")
def create_payment_intent(code: str, body: StartPaymentIn | None = None, db: Session = Depends(get_db)):
    """Starts a payment with the chosen method and returns what the browser needs to finish it."""
    reg = _pending(db, code)
    org = db.get(Organization, reg.org_id)
    allowed = _methods(org)
    method = (body.method if body and body.method else None) or (allowed[0] if allowed else None)
    if method not in allowed:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Payment method not available. Options: {allowed}")
    pay = _open_payment(db, reg, method)
    if not pay:
        if method == "razorpay":
            order = payments.razorpay_create_order(reg.total_cents, org.currency, reg.code,
                                                   {"registration": reg.code, "org": org.slug})
            ref = order["id"]
        else:
            ref = ("upi_" if method == "upi" else "pi_") + uuid.uuid4().hex[:20]
        pay = Payment(org_id=reg.org_id, registration_id=reg.id, provider=method, provider_ref=ref,
                      amount_cents=reg.total_cents)
        db.add(pay)
        db.commit()
    out = {"method": method, "payment_ref": pay.provider_ref, "amount_cents": pay.amount_cents,
           "currency": org.currency, "demo_mode": method == "demo"}
    if method == "razorpay":
        out["razorpay"] = {"key_id": settings.razorpay_key_id, "order_id": pay.provider_ref, "name": org.name,
                           "prefill": {"name": reg.attendee_name, "email": reg.attendee_email}}
    if method == "upi":
        uri = payments.upi_uri(org.upi_vpa, org.upi_payee_name or org.name, pay.amount_cents,
                               pay.provider_ref, f"{reg.code} {org.name}")
        out["upi"] = {"uri": uri, "vpa": org.upi_vpa, "payee": org.upi_payee_name or org.name,
                      "qr_svg": segno.make(uri, error="m").svg_inline(scale=5, border=2)}
    return out


@router.post("/api/public/payments/razorpay/verify")
def razorpay_verify(body: RazorpayVerifyIn, bg: BackgroundTasks, db: Session = Depends(get_db)):
    """Browser-side confirmation from Razorpay Checkout's handler. Signature proves it came from Razorpay."""
    if not payments.razorpay_verify_checkout(body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment signature mismatch")
    result = process_payment_event(db, {"id": f"rzp_checkout_{body.razorpay_payment_id}", "type": "payment.succeeded",
                                        "data": {"payment_ref": body.razorpay_order_id,
                                                 "provider_payment_id": body.razorpay_payment_id}}, bg)
    pay = db.scalar(select(Payment).where(Payment.provider_ref == body.razorpay_order_id))
    if not pay:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown order")
    reg = db.get(Registration, pay.registration_id)
    return {"result": result, "registration_status": reg.status, "code": reg.code}


@router.post("/api/webhooks/razorpay")
async def razorpay_webhook(request: Request, bg: BackgroundTasks, db: Session = Depends(get_db),
                           x_razorpay_signature: str | None = Header(default=None),
                           x_razorpay_event_id: str | None = Header(default=None)):
    """Server-to-server confirmation (works even if the attendee closes the tab).
    Dashboard → Webhooks → URL /api/webhooks/razorpay, events payment.captured + payment.failed."""
    body = await request.body()
    if not payments.razorpay_verify_webhook(body, x_razorpay_signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")
    try:
        evt = json.loads(body)
        p = evt["payload"]["payment"]["entity"]
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed event")
    kind = {"payment.captured": "payment.succeeded", "order.paid": "payment.succeeded",
            "payment.failed": "payment.failed"}.get(evt.get("event"))
    if not kind or not p.get("order_id"):
        return {"result": "ignored"}
    # Checkout handler and webhook may both arrive; key both on the payment id so the 2nd is a duplicate.
    event_id = f"rzp_checkout_{p['id']}" if kind == "payment.succeeded" else (x_razorpay_event_id or f"rzp_{p['id']}_f")
    return {"result": process_payment_event(db, {"id": event_id, "type": kind,
                                                 "data": {"payment_ref": p["order_id"], "provider_payment_id": p["id"]}}, bg)}


@router.post("/api/public/payments/{ref}/upi-submit")
def upi_submit(ref: str, body: UpiSubmitIn, db: Session = Depends(get_db)):
    """Attendee reports their UPI transaction reference (UTR). An organizer then verifies it."""
    pay = db.scalar(select(Payment).where(Payment.provider_ref == ref, Payment.provider == "upi"))
    if not pay:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown payment")
    if pay.status not in ("requires_payment", "failed"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Payment is {pay.status}")
    if db.scalar(select(Payment.id).where(Payment.upi_utr == body.utr, Payment.id != pay.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "That UTR has already been used for another booking")
    pay.upi_utr, pay.status = body.utr, "awaiting_verification"
    audit.record(db, pay.org_id, "payment.upi_submitted", "payment", pay.id, utr=body.utr)
    db.commit()
    return {"result": "awaiting_verification"}


@router.post("/api/webhooks/payments")
async def payment_webhook(request: Request, bg: BackgroundTasks, db: Session = Depends(get_db),
                          x_signature: str | None = Header(default=None)):
    """Generic HMAC-signed webhook (used by demo mode / custom providers)."""
    body = await request.body()
    if not verify_webhook(body, x_signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")
    try:
        event = json.loads(body)
        event["id"], event["type"], event["data"]["payment_ref"]
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed event")
    return {"result": process_payment_event(db, event, bg)}


@router.post("/api/public/payments/{ref}/confirm-demo")
def confirm_demo(ref: str, bg: BackgroundTasks, db: Session = Depends(get_db)):
    """Demo-only stand-in for the payment provider, fed through the same idempotent code path."""
    if settings.payment_mode != "demo":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    pay = db.scalar(select(Payment).where(Payment.provider_ref == ref, Payment.provider == "demo"))
    if not pay:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown payment")
    event = {"id": "evt_" + uuid.uuid4().hex[:16], "type": "payment.succeeded", "data": {"payment_ref": ref}}
    assert verify_webhook(json.dumps(event).encode(), sign_webhook(json.dumps(event).encode()))
    result = process_payment_event(db, event, bg)
    reg = db.get(Registration, pay.registration_id)
    return {"result": result, "registration_status": reg.status}
