"""Business logic shared by the organizer and public routers."""
from datetime import timedelta

from fastapi import BackgroundTasks, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, mailer, payments
from .cache import cache, public_events_key
from .models import (Event, Organization, Payment, ProcessedWebhook, PromoCode, Registration, TicketType,
                     WaitlistEntry, utcnow)

HOLD_MINUTES = 15  # unpaid reservations release their seats after this long


# ------------------------------------------------------------------ seats
def reserve_seats(db: Session, tt_id: int, qty: int) -> bool:
    """Atomic conditional UPDATE: concurrent buyers can never oversell the last seat."""
    res = db.execute(update(TicketType)
                     .where(TicketType.id == tt_id, TicketType.sold + qty <= TicketType.capacity)
                     .values(sold=TicketType.sold + qty))
    return res.rowcount == 1


def release_seats(db: Session, tt_id: int, qty: int, bg: BackgroundTasks | None = None) -> None:
    db.execute(update(TicketType).where(TicketType.id == tt_id)
               .values(sold=TicketType.sold - qty))
    db.flush()
    notify_waitlist(db, tt_id, bg)


def notify_waitlist(db: Session, tt_id: int, bg: BackgroundTasks | None = None) -> int:
    """When seats come back, email as many waitlisted people as there are free seats (first come first served)."""
    tt = db.get(TicketType, tt_id)
    db.refresh(tt)
    free = tt.capacity - tt.sold
    if free <= 0:
        return 0
    entries = db.scalars(select(WaitlistEntry).where(WaitlistEntry.ticket_type_id == tt_id,
                                                     WaitlistEntry.notified_at.is_(None))
                         .order_by(WaitlistEntry.id).limit(free)).all()
    ev = db.get(Event, tt.event_id)
    org = db.get(Organization, ev.org_id)
    for w in entries:
        w.notified_at = utcnow()
        args = (w.email, f"Seats opened up: {ev.title}",
                f"Hi {w.name},\n\nA {tt.name} ticket for {ev.title} is available again. "
                f"Grab it before someone else does:\n{mailer.settings.public_base_url}/events.html?org={org.slug}&event={ev.id}\n")
        bg.add_task(mailer.send, *args) if bg else mailer.send(*args)
    return len(entries)


def release_expired(db: Session, ticket_type_id: int | None = None) -> int:
    """Lazy reaper: cancel stale unpaid holds and give the seats back. Holds whose UPI payment is
    waiting for organizer verification are kept, because the attendee may already have paid."""
    cutoff = utcnow() - timedelta(minutes=HOLD_MINUTES)
    q = select(Registration).where(Registration.status == "pending", Registration.created_at < cutoff)
    if ticket_type_id:
        q = q.where(Registration.ticket_type_id == ticket_type_id)
    n = 0
    for r in db.scalars(q).all():
        if db.scalar(select(Payment.id).where(Payment.registration_id == r.id,
                                              Payment.status == "awaiting_verification")):
            continue
        r.status = "cancelled"
        release_seats(db, r.ticket_type_id, r.quantity)
        audit.record(db, r.org_id, "registration.expired", "registration", r.id, code=r.code)
        n += 1
    if n:
        db.flush()
    return n


# ------------------------------------------------------------------ promo codes
def apply_promo(db: Session, org_id: int, event_id: int, code: str | None, subtotal: int) -> tuple[PromoCode | None, int]:
    """Returns (promo, discount_cents). Increments usage atomically so max_uses can't be exceeded."""
    if not code:
        return None, 0
    promo = db.scalar(select(PromoCode).where(PromoCode.org_id == org_id, PromoCode.code == code.strip().upper()))
    if (not promo or not promo.active or (promo.event_id and promo.event_id != event_id)
            or (promo.expires_at and promo.expires_at < utcnow())):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That promo code isn't valid for this event")
    cond = [PromoCode.id == promo.id]
    if promo.max_uses is not None:
        cond.append(PromoCode.used < promo.max_uses)
    if db.execute(update(PromoCode).where(*cond).values(used=PromoCode.used + 1)).rowcount != 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That promo code has been fully used")
    discount = subtotal * promo.percent_off // 100 + promo.amount_off_cents
    return promo, min(subtotal, discount)


# ------------------------------------------------------------------ payments
def process_payment_event(db: Session, event: dict, bg: BackgroundTasks | None = None) -> str:
    """Idempotent handler shared by every provider. event = {id, type, data: {payment_ref, provider_payment_id?}}"""
    try:
        db.add(ProcessedWebhook(event_id=str(event["id"])))
        db.flush()
    except IntegrityError:
        db.rollback()
        return "duplicate"
    pay = db.scalar(select(Payment).where(Payment.provider_ref == event["data"]["payment_ref"]))
    if not pay:
        db.commit()
        return "ignored"
    reg = db.get(Registration, pay.registration_id)
    if event["type"] == "payment.succeeded" and pay.status in ("requires_payment", "awaiting_verification", "failed"):
        pay.status = "succeeded"
        pay.provider_payment_id = event["data"].get("provider_payment_id") or pay.provider_payment_id
        if reg.status == "cancelled":
            # The hold expired while the attendee was paying. Re-take the seats if they're still free,
            # otherwise flag the payment for refund instead of silently keeping the money.
            if reserve_seats(db, reg.ticket_type_id, reg.quantity):
                reg.status = "pending"
            else:
                audit.record(db, pay.org_id, "payment.orphaned", "payment", pay.id, code=reg.code)
                db.commit()
                refund_payment(db, pay, reason="seats no longer available")
                db.commit()
                return "processed"
        if reg.status == "pending":
            reg.status = "confirmed"
            ev = db.get(Event, reg.event_id)
            if bg:
                bg.add_task(mailer.ticket_email, reg.attendee_email, reg.code, ev.title)
        audit.record(db, pay.org_id, "payment.succeeded", "payment", pay.id, amount=pay.amount_cents,
                     provider=pay.provider)
    elif event["type"] == "payment.failed" and pay.status in ("requires_payment", "awaiting_verification"):
        pay.status = "failed"
        audit.record(db, pay.org_id, "payment.failed", "payment", pay.id, provider=pay.provider)
    db.commit()
    cache.delete(public_events_key(pay.org_id))
    return "processed"


def refund_payment(db: Session, pay: Payment, reason: str = "") -> str:
    """Refund a succeeded payment in full. Razorpay refunds through the API; UPI-direct refunds are
    flagged refund_pending because the organizer has to send the money back from their own UPI app."""
    if pay.status != "succeeded":
        return pay.status
    if pay.provider == "razorpay" and pay.provider_payment_id:
        try:
            payments.razorpay_refund(pay.provider_payment_id, pay.amount_cents)
            pay.status = "refunded"
        except HTTPException:
            pay.status = "refund_pending"  # retry from the Razorpay dashboard; never block the cancel
    elif pay.provider == "upi":
        pay.status = "refund_pending"
    else:
        pay.status = "refunded"
    pay.refunded_cents = pay.amount_cents if pay.status == "refunded" else 0
    audit.record(db, pay.org_id, "payment.refund", "payment", pay.id, status=pay.status, reason=reason)
    return pay.status


def cancel_registration(db: Session, reg: Registration, actor=None, bg: BackgroundTasks | None = None,
                        reason: str = "cancelled by organizer") -> list[str]:
    """Cancel, release seats, refund any successful payment, and tell the attendee."""
    refunds = []
    for pay in db.scalars(select(Payment).where(Payment.registration_id == reg.id)).all():
        if pay.status == "succeeded":
            refunds.append(refund_payment(db, pay, reason))
        elif pay.status in ("requires_payment", "awaiting_verification"):
            pay.status = "failed"
    reg.status = "cancelled"
    release_seats(db, reg.ticket_type_id, reg.quantity, bg)
    audit.record(db, reg.org_id, "registration.cancelled", "registration", reg.id, actor=actor,
                 code=reg.code, refunds=refunds)
    ev = db.get(Event, reg.event_id)
    note = " A refund has been issued." if "refunded" in refunds else (
        " The organizer will refund your UPI payment." if "refund_pending" in refunds else "")
    args = (reg.attendee_email, f"Your registration for {ev.title} was cancelled",
            f"Hi {reg.attendee_name},\n\nYour booking {reg.code} for {ev.title} was cancelled ({reason}).{note}\n")
    bg.add_task(mailer.send, *args) if bg else mailer.send(*args)
    return refunds
