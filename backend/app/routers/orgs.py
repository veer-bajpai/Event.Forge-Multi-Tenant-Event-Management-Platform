import hashlib
import re
import secrets
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, mailer
from ..cache import cache, public_events_key
from ..config import settings
from ..database import get_db
from ..deps import OrgContext, get_current_user, org_context, require_role
from ..models import (ROLE_RANK, AuditLog, Event, Invitation, Membership, Organization,
                      Payment, Registration, Role, User, utcnow)
from ..schemas import (AcceptInviteIn, AuditOut, InviteIn, InviteOut, MemberAdd, MemberOut,
                       MemberUpdate, OrgCreate, OrgOut, OrgSettings, OrgWithRole)

INVITE_DAYS = 7

router = APIRouter(prefix="/api/orgs", tags=["organizations"])


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50] or "org"


@router.post("", response_model=OrgOut, status_code=201)
def create_org(body: OrgCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    slug = body.slug or _slugify(body.name)
    base, n = slug, 1
    while db.scalar(select(Organization).where(Organization.slug == slug)):
        if body.slug:
            raise HTTPException(status.HTTP_409_CONFLICT, "That slug is already taken")
        n += 1
        slug = f"{base}-{n}"
    org = Organization(name=body.name.strip(), slug=slug)
    db.add(org)
    db.flush()
    db.add(Membership(user_id=user.id, org_id=org.id, role=Role.owner))
    audit.record(db, org.id, "org.created", "organization", org.id, actor=user)
    db.commit()
    return org


@router.get("", response_model=list[OrgWithRole])
def my_orgs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(Organization, Membership.role)
                      .join(Membership, Membership.org_id == Organization.id)
                      .where(Membership.user_id == user.id).order_by(Organization.name)).all()
    return [OrgWithRole.model_validate({**OrgOut.model_validate(o).model_dump(), "role": r}) for o, r in rows]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/invitations/accept", response_model=OrgWithRole)
def accept_invite(body: AcceptInviteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Invite links are single-use and bound to the invited email address."""
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == _hash(body.token)))
    if not inv or inv.accepted_at or inv.expires_at < utcnow():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This invitation is invalid or has expired")
    if inv.email != user.email:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"This invitation was sent to {inv.email}. Log in with that account.")
    m = db.scalar(select(Membership).where(Membership.user_id == user.id, Membership.org_id == inv.org_id))
    if not m:
        m = Membership(user_id=user.id, org_id=inv.org_id, role=inv.role)
        db.add(m)
    inv.accepted_at = utcnow()
    audit.record(db, inv.org_id, "member.joined", "user", user.id, actor=user, role=inv.role.value)
    db.commit()
    org = db.get(Organization, inv.org_id)
    return OrgWithRole.model_validate({**OrgOut.model_validate(org).model_dump(), "role": m.role})


@router.get("/{org_id}", response_model=OrgWithRole)
def get_org(ctx: OrgContext = Depends(org_context)):
    return OrgWithRole.model_validate({**OrgOut.model_validate(ctx.org).model_dump(), "role": ctx.role})


@router.patch("/{org_id}", response_model=OrgWithRole)
def update_org(body: OrgSettings, ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    """Branding (theme, color, logo) and payment settings (currency, UPI ID)."""
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        setattr(ctx.org, k, v or None if k not in ("name", "theme", "currency") else v)
    if ctx.org.currency != "INR" and ctx.org.upi_vpa:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "UPI payments require INR as the currency")
    audit.record(db, ctx.org.id, "org.updated", "organization", ctx.org.id, actor=ctx.user, fields=sorted(changes))
    db.commit()
    cache.delete(public_events_key(ctx.org.id))
    return OrgWithRole.model_validate({**OrgOut.model_validate(ctx.org).model_dump(), "role": ctx.role})


@router.get("/{org_id}/stats")
def stats(ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)):
    oid = ctx.org.id
    events = db.scalar(select(func.count()).select_from(Event).where(Event.org_id == oid)) or 0
    published = db.scalar(select(func.count()).select_from(Event)
                          .where(Event.org_id == oid, Event.status == "published")) or 0
    conf = (Registration.org_id == oid, Registration.status == "confirmed")
    tickets = db.scalar(select(func.coalesce(func.sum(Registration.quantity), 0)).where(*conf)) or 0
    revenue = db.scalar(select(func.coalesce(func.sum(Registration.total_cents), 0)).where(*conf)) or 0
    checked = db.scalar(select(func.coalesce(func.sum(Registration.quantity), 0))
                        .where(*conf, Registration.checked_in_at.is_not(None))) or 0
    pending = db.scalar(select(func.count()).select_from(Registration)
                        .where(Registration.org_id == oid, Registration.status == "pending")) or 0
    since = utcnow() - timedelta(days=13)
    by_day = dict(db.execute(select(func.date(Registration.created_at), func.coalesce(func.sum(Registration.quantity), 0))
                             .where(*conf, Registration.created_at >= since.replace(hour=0, minute=0, second=0, microsecond=0))
                             .group_by(func.date(Registration.created_at))).all())
    days = [(since + timedelta(days=i)).date() for i in range(14)]
    daily = [{"date": d.isoformat(), "tickets": int(by_day.get(d.isoformat(), by_day.get(d, 0)) or 0)} for d in days]
    refunded = db.scalar(select(func.coalesce(func.sum(Payment.refunded_cents), 0)).where(Payment.org_id == oid)) or 0
    to_verify = db.scalar(select(func.count()).select_from(Payment)
                          .where(Payment.org_id == oid, Payment.status == "awaiting_verification")) or 0
    return {"events": events, "published_events": published, "tickets_sold": int(tickets),
            "revenue_cents": int(revenue), "checked_in": int(checked), "pending_registrations": pending,
            "refunded_cents": int(refunded), "payments_to_verify": to_verify, "daily": daily,
            "currency": ctx.org.currency}


@router.get("/{org_id}/members", response_model=list[MemberOut])
def members(ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)):
    rows = db.execute(select(Membership, User).join(User, User.id == Membership.user_id)
                      .where(Membership.org_id == ctx.org.id).order_by(User.full_name)).all()
    return [MemberOut(user_id=u.id, email=u.email, full_name=u.full_name, role=m.role) for m, u in rows]


@router.post("/{org_id}/members", response_model=MemberOut, status_code=201)
def add_member(body: MemberAdd, ctx: OrgContext = Depends(require_role(Role.admin)),
               db: Session = Depends(get_db)):
    if body.role == Role.owner and ctx.role != Role.owner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can add owners")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No account with that email. Ask them to sign up first.")
    if db.scalar(select(Membership).where(Membership.user_id == user.id, Membership.org_id == ctx.org.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Already a member")
    db.add(Membership(user_id=user.id, org_id=ctx.org.id, role=body.role))
    audit.record(db, ctx.org.id, "member.added", "user", user.id, actor=ctx.user, role=body.role.value)
    db.commit()
    return MemberOut(user_id=user.id, email=user.email, full_name=user.full_name, role=body.role)


@router.get("/{org_id}/invitations", response_model=list[InviteOut])
def list_invites(ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    return db.scalars(select(Invitation).where(Invitation.org_id == ctx.org.id, Invitation.accepted_at.is_(None),
                                               Invitation.expires_at > utcnow()).order_by(Invitation.id.desc())).all()


@router.post("/{org_id}/invitations", status_code=201)
def invite(body: InviteIn, bg: BackgroundTasks, ctx: OrgContext = Depends(require_role(Role.admin)),
           db: Session = Depends(get_db)):
    """Invite anyone by email, with or without an account. The link works once, for that email, for 7 days."""
    if body.role == Role.owner and ctx.role != Role.owner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can invite owners")
    email = body.email.lower()
    existing = db.scalar(select(User).where(User.email == email))
    if existing and db.scalar(select(Membership).where(Membership.user_id == existing.id, Membership.org_id == ctx.org.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Already a member")
    token = secrets.token_urlsafe(24)
    inv = Invitation(org_id=ctx.org.id, email=email, role=body.role, token_hash=_hash(token),
                     invited_by=ctx.user.id, expires_at=utcnow() + timedelta(days=INVITE_DAYS))
    db.add(inv)
    db.flush()
    audit.record(db, ctx.org.id, "member.invited", "invitation", inv.id, actor=ctx.user, email=email, role=body.role.value)
    db.commit()
    link = f"{settings.public_base_url}/#/invite/{token}"
    bg.add_task(mailer.send, email, f"{ctx.user.full_name} invited you to {ctx.org.name} on EventForge",
                f"You've been invited to join {ctx.org.name} as {body.role.value}.\n\nAccept: {link}\n"
                f"This link expires in {INVITE_DAYS} days.\n")
    return {"id": inv.id, "email": email, "role": body.role, "invite_link": link}


@router.delete("/{org_id}/invitations/{inv_id}", status_code=204)
def revoke_invite(inv_id: int, ctx: OrgContext = Depends(require_role(Role.admin)), db: Session = Depends(get_db)):
    inv = db.scalar(select(Invitation).where(Invitation.id == inv_id, Invitation.org_id == ctx.org.id))
    if not inv:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found")
    db.delete(inv)
    audit.record(db, ctx.org.id, "member.invite_revoked", "invitation", inv_id, actor=ctx.user)
    db.commit()


def _get_membership(db, org_id, user_id) -> Membership:
    m = db.scalar(select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id))
    if not m:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found")
    return m


def _owner_count(db, org_id) -> int:
    return db.scalar(select(func.count()).select_from(Membership)
                     .where(Membership.org_id == org_id, Membership.role == Role.owner)) or 0


@router.patch("/{org_id}/members/{user_id}", response_model=MemberOut)
def update_member(user_id: int, body: MemberUpdate, ctx: OrgContext = Depends(require_role(Role.admin)),
                  db: Session = Depends(get_db)):
    m = _get_membership(db, ctx.org.id, user_id)
    # admins may not touch owners or grant owner
    if ctx.role != Role.owner and (m.role == Role.owner or body.role == Role.owner):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can change owner roles")
    if m.role == Role.owner and body.role != Role.owner and _owner_count(db, ctx.org.id) <= 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "An organization needs at least one owner")
    old = m.role
    m.role = body.role
    audit.record(db, ctx.org.id, "member.role_changed", "user", user_id, actor=ctx.user,
                 old=old.value, new=body.role.value)
    db.commit()
    return MemberOut(user_id=m.user.id, email=m.user.email, full_name=m.user.full_name, role=m.role)


@router.delete("/{org_id}/members/{user_id}", status_code=204)
def remove_member(user_id: int, ctx: OrgContext = Depends(require_role(Role.admin)),
                  db: Session = Depends(get_db)):
    m = _get_membership(db, ctx.org.id, user_id)
    if m.role == Role.owner:
        if ctx.role != Role.owner:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can remove owners")
        if _owner_count(db, ctx.org.id) <= 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "An organization needs at least one owner")
    db.delete(m)
    audit.record(db, ctx.org.id, "member.removed", "user", user_id, actor=ctx.user)
    db.commit()


@router.get("/{org_id}/audit", response_model=list[AuditOut])
def audit_log(limit: int = Query(50, le=200), ctx: OrgContext = Depends(require_role(Role.admin)),
              db: Session = Depends(get_db)):
    return db.scalars(select(AuditLog).where(AuditLog.org_id == ctx.org.id)
                      .order_by(AuditLog.id.desc()).limit(limit)).all()
