import csv
import io

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .. import audit, services
from ..cache import cache, public_events_key
from ..database import get_db
from ..deps import OrgContext, org_context, require_role
from ..models import Event, Payment, PromoCode, Registration, Role, TicketType, WaitlistEntry, utcnow
from ..schemas import (CheckInIn, EventIn, EventOut, EventUpdate, PromoIn, PromoOut, PromoToggle,
                       RegistrationOut, TicketTypeIn, TicketTypeOut, WaitlistOut)

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["events"])


def _event(db: Session, org_id: int, event_id: int) -> Event:
    # Tenant scoping: org_id is part of every lookup, so IDs from other tenants simply 404.
    ev = db.scalar(select(Event).options(selectinload(Event.ticket_types))
                   .where(Event.id == event_id, Event.org_id == org_id))
    if not ev:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    return ev


@router.get("/events", response_model=list[EventOut])
def list_events(ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)):
    return db.scalars(select(Event).options(selectinload(Event.ticket_types))
                      .where(Event.org_id == ctx.org.id).order_by(Event.starts_at.desc())).all()


@router.post("/events", response_model=EventOut, status_code=201)
def create_event(body: EventIn, ctx: OrgContext = Depends(require_role(Role.admin)),
                 db: Session = Depends(get_db)):
    if body.ends_at and body.ends_at <= body.starts_at:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "End time must be after start time")
    ev = Event(org_id=ctx.org.id, created_by=ctx.user.id, **body.model_dump())
    db.add(ev)
    db.flush()
    audit.record(db, ctx.org.id, "event.created", "event", ev.id, actor=ctx.user, title=ev.title)
    db.commit()
    db.refresh(ev)
    return ev


@router.get("/events/{event_id}", response_model=EventOut)
def get_event(event_id: int, ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)):
    return _event(db, ctx.org.id, event_id)


@router.patch("/events/{event_id}", response_model=EventOut)
def update_event(event_id: int, body: EventUpdate, bg: BackgroundTasks,
                 ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    ev = _event(db, ctx.org.id, event_id)
    changes = body.model_dump(exclude_unset=True)
    if ev.status == "cancelled" and changes.get("status") not in (None, "cancelled"):
        raise HTTPException(status.HTTP_409_CONFLICT, "A cancelled event can't be reopened. Create a new one.")
    cancelling = changes.get("status") == "cancelled" and ev.status != "cancelled"
    if changes.get("status") == "published" and not ev.ticket_types:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Add at least one ticket type before publishing")
    for k, v in changes.items():
        setattr(ev, k, v)
    if ev.ends_at and ev.ends_at <= ev.starts_at:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "End time must be after start time")
    audit.record(db, ctx.org.id, "event.updated", "event", ev.id, actor=ctx.user, fields=sorted(changes))
    if cancelling:  # cascade: cancel + refund every live booking and tell the attendees
        regs = db.scalars(select(Registration).where(Registration.event_id == ev.id,
                                                     Registration.status != "cancelled")).all()
        for r in regs:
            services.cancel_registration(db, r, ctx.user, bg, reason="the event was cancelled")
    db.commit()
    cache.delete(public_events_key(ctx.org.id))
    return ev


@router.delete("/events/{event_id}", status_code=204)
def delete_event(event_id: int, ctx: OrgContext = Depends(require_role(Role.admin)),
                 db: Session = Depends(get_db)):
    ev = _event(db, ctx.org.id, event_id)
    has_regs = db.scalar(select(func.count()).select_from(Registration)
                         .where(Registration.event_id == ev.id, Registration.status != "cancelled"))
    if has_regs:
        raise HTTPException(status.HTTP_409_CONFLICT, "Event has registrations. Cancel it instead of deleting.")
    audit.record(db, ctx.org.id, "event.deleted", "event", ev.id, actor=ctx.user, title=ev.title)
    db.delete(ev)
    db.commit()
    cache.delete(public_events_key(ctx.org.id))


@router.post("/events/{event_id}/ticket-types", response_model=TicketTypeOut, status_code=201)
def add_ticket_type(event_id: int, body: TicketTypeIn, ctx: OrgContext = Depends(require_role(Role.admin)),
                    db: Session = Depends(get_db)):
    ev = _event(db, ctx.org.id, event_id)
    tt = TicketType(org_id=ctx.org.id, event_id=ev.id, **body.model_dump())
    db.add(tt)
    db.flush()
    audit.record(db, ctx.org.id, "ticket_type.created", "ticket_type", tt.id, actor=ctx.user, name=tt.name)
    db.commit()
    cache.delete(public_events_key(ctx.org.id))
    return tt


@router.patch("/events/{event_id}/ticket-types/{tt_id}", response_model=TicketTypeOut)
def update_ticket_type(event_id: int, tt_id: int, body: TicketTypeIn,
                       ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    tt = db.scalar(select(TicketType).where(TicketType.id == tt_id, TicketType.event_id == event_id,
                                            TicketType.org_id == ctx.org.id))
    if not tt:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket type not found")
    if body.capacity < tt.sold:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Capacity cannot be lower than tickets already sold ({tt.sold})")
    tt.name, tt.price_cents, tt.capacity = body.name, body.price_cents, body.capacity
    audit.record(db, ctx.org.id, "ticket_type.updated", "ticket_type", tt.id, actor=ctx.user)
    db.commit()
    cache.delete(public_events_key(ctx.org.id))
    return tt


def _regs_with_payments(db: Session, org_id: int, event_id: int) -> list[dict]:
    regs = db.scalars(select(Registration).where(Registration.org_id == org_id, Registration.event_id == event_id)
                      .order_by(Registration.id.desc())).all()
    pays = {}
    for p in db.scalars(select(Payment).where(Payment.org_id == org_id,
                                              Payment.registration_id.in_([r.id for r in regs] or [0]))
                        .order_by(Payment.id)).all():
        pays[p.registration_id] = p  # latest wins
    out = []
    for r in regs:
        p = pays.get(r.id)
        d = RegistrationOut.model_validate(r).model_dump()
        if p:
            d.update(payment_status=p.status, payment_provider=p.provider, payment_ref=p.provider_ref,
                     upi_utr=p.upi_utr, payment_id=p.id)
        out.append(d)
    return out


@router.get("/events/{event_id}/registrations")
def list_registrations(event_id: int, ctx: OrgContext = Depends(require_role(Role.staff)),
                       db: Session = Depends(get_db)):
    _event(db, ctx.org.id, event_id)
    services.release_expired(db)
    db.commit()
    return _regs_with_payments(db, ctx.org.id, event_id)


@router.get("/events/{event_id}/registrations.csv")
def export_registrations(event_id: int, ctx: OrgContext = Depends(require_role(Role.staff)),
                         db: Session = Depends(get_db)):
    ev = _event(db, ctx.org.id, event_id)
    names = {t.id: t.name for t in ev.ticket_types}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["code", "attendee_name", "attendee_email", "ticket_type", "quantity", "total", "discount",
                "status", "payment_status", "payment_method", "upi_utr", "checked_in_at", "registered_at"])
    safe = lambda v: ("'" + v) if isinstance(v, str) and v[:1] in "=+-@" else v  # block CSV formula injection
    for r in _regs_with_payments(db, ctx.org.id, event_id):
        w.writerow([safe(x) for x in (r["code"], r["attendee_name"], r["attendee_email"], names.get(r["ticket_type_id"], ""),
                    r["quantity"], r["total_cents"] / 100, r["discount_cents"] / 100, r["status"],
                    r["payment_status"] or "", r["payment_provider"] or "", r["upi_utr"] or "",
                    r["checked_in_at"] or "", r["created_at"])])
    audit.record(db, ctx.org.id, "registrations.exported", "event", ev.id, actor=ctx.user)
    db.commit()
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="registrations-event-{ev.id}.csv"'})


@router.get("/events/{event_id}/waitlist", response_model=list[WaitlistOut])
def list_waitlist(event_id: int, ctx: OrgContext = Depends(require_role(Role.staff)), db: Session = Depends(get_db)):
    _event(db, ctx.org.id, event_id)
    return db.scalars(select(WaitlistEntry).where(WaitlistEntry.org_id == ctx.org.id,
                                                  WaitlistEntry.event_id == event_id).order_by(WaitlistEntry.id)).all()


# ------------------------------------------------------------------ promo codes
@router.get("/promo-codes", response_model=list[PromoOut])
def list_promos(ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    return db.scalars(select(PromoCode).where(PromoCode.org_id == ctx.org.id).order_by(PromoCode.id.desc())).all()


@router.post("/promo-codes", response_model=PromoOut, status_code=201)
def create_promo(body: PromoIn, ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    if not body.percent_off and not body.amount_off_cents:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Set a percent or an amount off")
    if body.event_id:
        _event(db, ctx.org.id, body.event_id)
    if db.scalar(select(PromoCode).where(PromoCode.org_id == ctx.org.id, PromoCode.code == body.code)):
        raise HTTPException(status.HTTP_409_CONFLICT, "That code already exists")
    promo = PromoCode(org_id=ctx.org.id, **body.model_dump())
    db.add(promo)
    db.flush()
    audit.record(db, ctx.org.id, "promo.created", "promo_code", promo.id, actor=ctx.user, code=promo.code)
    db.commit()
    return promo


@router.patch("/promo-codes/{promo_id}", response_model=PromoOut)
def toggle_promo(promo_id: int, body: PromoToggle, ctx: OrgContext = Depends(require_role(Role.admin)),
                 db: Session = Depends(get_db)):
    promo = db.scalar(select(PromoCode).where(PromoCode.id == promo_id, PromoCode.org_id == ctx.org.id))
    if not promo:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Promo code not found")
    promo.active = body.active
    audit.record(db, ctx.org.id, "promo.updated", "promo_code", promo.id, actor=ctx.user, active=body.active)
    db.commit()
    return promo


# ------------------------------------------------------------------ payments (organizer side)
def _payment(db: Session, org_id: int, pay_id: int) -> Payment:
    pay = db.scalar(select(Payment).where(Payment.id == pay_id, Payment.org_id == org_id))
    if not pay:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment not found")
    return pay


@router.post("/payments/{pay_id}/upi-verify")
def upi_verify(pay_id: int, approve: bool, bg: BackgroundTasks, ctx: OrgContext = Depends(require_role(Role.admin)),
               db: Session = Depends(get_db)):
    """Admin checked their bank/UPI app: approve confirms the ticket, reject sends the attendee back to pay."""
    pay = _payment(db, ctx.org.id, pay_id)
    if pay.provider != "upi" or pay.status != "awaiting_verification":
        raise HTTPException(status.HTTP_409_CONFLICT, "This payment is not waiting for UPI verification")
    audit.record(db, ctx.org.id, "payment.upi_" + ("approved" if approve else "rejected"), "payment", pay.id,
                 actor=ctx.user, utr=pay.upi_utr)
    if not approve:
        pay.status, pay.upi_utr = "requires_payment", None
        db.commit()
        return {"result": "rejected"}
    db.flush()
    result = services.process_payment_event(db, {"id": f"upi_{pay.id}_{pay.upi_utr}", "type": "payment.succeeded",
                                                 "data": {"payment_ref": pay.provider_ref}}, bg)
    return {"result": result}


@router.post("/payments/{pay_id}/mark-refunded")
def mark_refunded(pay_id: int, ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    """For UPI-direct (or failed API) refunds the organizer sends the money back manually, then records it here."""
    pay = _payment(db, ctx.org.id, pay_id)
    if pay.status != "refund_pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "No refund pending for this payment")
    pay.status, pay.refunded_cents = "refunded", pay.amount_cents
    audit.record(db, ctx.org.id, "payment.refund_marked", "payment", pay.id, actor=ctx.user)
    db.commit()
    return {"result": "refunded"}


def _do_check_in(db: Session, ctx: OrgContext, reg: Registration) -> Registration:
    if reg.status != "confirmed":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Registration is {reg.status}, not confirmed")
    if reg.checked_in_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "Already checked in")
    reg.checked_in_at = utcnow()
    audit.record(db, ctx.org.id, "registration.checked_in", "registration", reg.id, actor=ctx.user, code=reg.code)
    db.commit()
    return reg


@router.post("/check-in", response_model=RegistrationOut)
def check_in_by_code(body: CheckInIn, ctx: OrgContext = Depends(require_role(Role.staff)),
                     db: Session = Depends(get_db)):
    reg = db.scalar(select(Registration).where(Registration.org_id == ctx.org.id,
                                               Registration.code == body.code.strip().upper()))
    if not reg:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No registration with that code in this organization")
    return _do_check_in(db, ctx, reg)


@router.post("/registrations/{reg_id}/check-in", response_model=RegistrationOut)
def check_in(reg_id: int, ctx: OrgContext = Depends(require_role(Role.staff)), db: Session = Depends(get_db)):
    reg = db.scalar(select(Registration).where(Registration.id == reg_id, Registration.org_id == ctx.org.id))
    if not reg:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Registration not found")
    return _do_check_in(db, ctx, reg)


@router.post("/registrations/{reg_id}/cancel", response_model=RegistrationOut)
def cancel_registration(reg_id: int, bg: BackgroundTasks, ctx: OrgContext = Depends(require_role(Role.admin)),
                        db: Session = Depends(get_db)):
    reg = db.scalar(select(Registration).where(Registration.id == reg_id, Registration.org_id == ctx.org.id))
    if not reg:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Registration not found")
    if reg.status == "cancelled":
        raise HTTPException(status.HTTP_409_CONFLICT, "Already cancelled")
    if reg.checked_in_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "Cannot cancel after check-in")
    services.cancel_registration(db, reg, ctx.user, bg)  # releases seats, refunds, emails, notifies waitlist
    db.commit()
    cache.delete(public_events_key(ctx.org.id))
    return reg
