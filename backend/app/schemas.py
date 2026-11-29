import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .models import Role


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---- auth ----
class RegisterIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserOut(ORM):
    id: int
    email: str
    full_name: str


# ---- orgs ----
class OrgCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str | None = Field(default=None, max_length=60)

    @field_validator("slug")
    @classmethod
    def _slug(cls, v):
        if v is None:
            return v
        v = v.lower().strip()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", v):
            raise ValueError("Slug may contain lowercase letters, numbers and single hyphens")
        return v


class OrgOut(ORM):
    id: int
    name: str
    slug: str
    theme: str = "brutal-aurora"
    brand_color: str | None = None
    logo_url: str | None = None
    currency: str = "INR"
    upi_vpa: str | None = None
    upi_payee_name: str | None = None
    support_email: str | None = None


THEMES = ("brutal-aurora", "aurora", "midnight", "sunrise", "brutalist", "editorial", "neon", "forest", "mono", "candy", "royal")


class OrgSettings(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    theme: str | None = Field(default=None, pattern="^(" + "|".join(THEMES) + ")$")
    brand_color: str | None = Field(default=None, pattern=r"^(#[0-9a-fA-F]{6})?$")
    logo_url: str | None = Field(default=None, max_length=500, pattern=r"^(https://\S+)?$")
    currency: str | None = Field(default=None, pattern="^(INR|USD|EUR|GBP|AED|SGD)$")
    upi_vpa: str | None = Field(default=None, max_length=100, pattern=r"^([\w.\-]{2,64}@[a-zA-Z][a-zA-Z0-9]{1,32})?$")
    upi_payee_name: str | None = Field(default=None, max_length=100)
    support_email: EmailStr | None = None


class InviteIn(BaseModel):
    email: EmailStr
    role: Role = Role.staff


class InviteOut(ORM):
    id: int
    email: str
    role: Role
    expires_at: datetime
    accepted_at: datetime | None


class AcceptInviteIn(BaseModel):
    token: str = Field(min_length=10, max_length=100)


class PromoIn(BaseModel):
    code: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    event_id: int | None = None
    percent_off: int = Field(default=0, ge=0, le=100)
    amount_off_cents: int = Field(default=0, ge=0, le=10_000_000)
    max_uses: int | None = Field(default=None, ge=1)
    expires_at: datetime | None = None

    @field_validator("code")
    @classmethod
    def _upper(cls, v):
        return v.upper()


class PromoOut(ORM):
    id: int
    code: str
    event_id: int | None
    percent_off: int
    amount_off_cents: int
    max_uses: int | None
    used: int
    expires_at: datetime | None
    active: bool


class PromoToggle(BaseModel):
    active: bool


class OrgWithRole(OrgOut):
    role: Role


class MemberOut(BaseModel):
    user_id: int
    email: str
    full_name: str
    role: Role


class MemberAdd(BaseModel):
    email: EmailStr
    role: Role = Role.staff


class MemberUpdate(BaseModel):
    role: Role


# ---- events ----
class TicketTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    price_cents: int = Field(ge=0, le=10_000_000)
    capacity: int = Field(ge=1, le=1_000_000)


class TicketTypeOut(ORM):
    id: int
    name: str
    price_cents: int
    capacity: int
    sold: int


class EventIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    venue: str = ""
    starts_at: datetime
    ends_at: datetime | None = None
    cover_url: str | None = Field(default=None, max_length=500, pattern=r"^(https://\S+)?$")
    sales_end_at: datetime | None = None


class EventUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    venue: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    status: str | None = Field(default=None, pattern="^(draft|published|cancelled)$")
    cover_url: str | None = Field(default=None, max_length=500, pattern=r"^(https://\S+)?$")
    sales_end_at: datetime | None = None


class EventOut(ORM):
    id: int
    title: str
    description: str
    venue: str
    starts_at: datetime
    ends_at: datetime | None
    status: str
    cover_url: str | None = None
    sales_end_at: datetime | None = None
    ticket_types: list[TicketTypeOut] = []


# ---- registrations ----
class RegisterAttendeeIn(BaseModel):
    ticket_type_id: int
    attendee_name: str = Field(min_length=1, max_length=120)
    attendee_email: EmailStr
    quantity: int = Field(default=1, ge=1, le=10)
    promo_code: str | None = Field(default=None, max_length=40)


class WaitlistIn(BaseModel):
    ticket_type_id: int
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr


class StartPaymentIn(BaseModel):
    method: str | None = Field(default=None, pattern="^(demo|razorpay|upi)$")


class RazorpayVerifyIn(BaseModel):
    razorpay_order_id: str = Field(max_length=64)
    razorpay_payment_id: str = Field(max_length=64)
    razorpay_signature: str = Field(max_length=128)


class UpiSubmitIn(BaseModel):
    utr: str = Field(pattern=r"^[0-9A-Za-z]{10,22}$", description="UPI transaction reference / UTR from the payer's app")


class RegistrationOut(ORM):
    id: int
    code: str
    event_id: int
    ticket_type_id: int
    attendee_name: str
    attendee_email: str
    quantity: int
    total_cents: int
    discount_cents: int = 0
    status: str
    checked_in_at: datetime | None
    created_at: datetime
    payment_status: str | None = None
    payment_provider: str | None = None
    payment_ref: str | None = None
    upi_utr: str | None = None


class WaitlistOut(ORM):
    id: int
    ticket_type_id: int
    name: str
    email: str
    notified_at: datetime | None
    created_at: datetime


class CheckInIn(BaseModel):
    code: str


class AuditOut(ORM):
    id: int
    actor_label: str
    action: str
    entity: str
    entity_id: int | None
    meta: dict
    created_at: datetime
