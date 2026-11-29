"""Payment providers.

* demo      - simulated provider, no money moves (default).
* razorpay  - Razorpay Standard Checkout. Free account, free test mode, no setup fee/AMC;
              pay-per-successful-transaction in live mode. Called over plain HTTPS (no SDK needed).
* upi       - Direct UPI to the organizer's own UPI ID (VPA) via a upi:// link / QR code.
              No gateway at all, so no gateway fee. The attendee submits the UTR / reference number
              and an org admin or staff member verifies it against their bank app.
"""
import hashlib
import hmac
from urllib.parse import quote, urlencode

import httpx
from fastapi import HTTPException, status

from .config import settings

RAZORPAY_API = "https://api.razorpay.com/v1"


def razorpay_enabled() -> bool:
    return settings.payment_mode == "razorpay" and bool(settings.razorpay_key_id and settings.razorpay_key_secret)


def _rzp(method: str, path: str, json: dict | None = None) -> dict:
    try:
        r = httpx.request(method, RAZORPAY_API + path, json=json, timeout=20,
                          auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    except httpx.HTTPError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Payment provider unreachable: {exc}") from exc
    if r.status_code >= 400:
        desc = r.json().get("error", {}).get("description", r.text) if r.headers.get("content-type", "").startswith("application/json") else r.text
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Payment provider error: {desc}")
    return r.json()


def razorpay_create_order(amount_cents: int, currency: str, receipt: str, notes: dict) -> dict:
    # Razorpay amounts are in the smallest currency unit (paise for INR), same as our *_cents fields.
    return _rzp("POST", "/orders", {"amount": amount_cents, "currency": currency,
                                    "receipt": receipt[:40], "notes": notes})


def razorpay_refund(payment_id: str, amount_cents: int) -> dict:
    return _rzp("POST", f"/payments/{payment_id}/refund", {"amount": amount_cents, "speed": "normal"})


def razorpay_verify_checkout(order_id: str, payment_id: str, signature: str) -> bool:
    """Checkout handler signature = HMAC_SHA256(order_id|payment_id, key_secret)."""
    expected = hmac.new(settings.razorpay_key_secret.encode(), f"{order_id}|{payment_id}".encode(),
                        hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(expected, signature)


def razorpay_verify_webhook(body: bytes, signature: str | None) -> bool:
    if not settings.razorpay_webhook_secret:
        return False
    expected = hmac.new(settings.razorpay_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(expected, signature)


def upi_uri(vpa: str, payee: str, amount_cents: int, ref: str, note: str) -> str:
    """NPCI UPI deep link. Opens GPay/PhonePe/Paytm/BHIM on mobile; encode as QR for desktop."""
    params = {"pa": vpa, "pn": payee, "am": f"{amount_cents / 100:.2f}", "cu": "INR", "tr": ref, "tn": note[:50]}
    return "upi://pay?" + urlencode(params, quote_via=quote)
