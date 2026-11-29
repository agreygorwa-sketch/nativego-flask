"""Safaricom Daraja 3.0 — M-Pesa payments for NativeGo (STK Push).

Sandbox-first: with no credentials set the client reports itself as
unconfigured and the pay route tells the tourist so instead of crashing.
Production needs go-live approval from Safaricom plus a real shortcode
and passkey (see README.md, "Payments (M-Pesa via Daraja 3.0)").

Config comes from environment variables only — never hardcode secrets:
  DARAJA_CONSUMER_KEY / DARAJA_CONSUMER_SECRET — from your Daraja app
      (developer.safaricom.co.ke → My Apps)
  DARAJA_SHORTCODE — sandbox default 174379; production is your own
      Paybill/Till shortcode
  DARAJA_PASSKEY — sandbox default is the public test passkey published in
      Safaricom's sandbox docs; in production this MUST come from env
  DARAJA_ENV — "sandbox" (default) or "production"
  DARAJA_CALLBACK_URL — default https://nativego-flask.vercel.app/api/payments/stk/callback

Only the standard library is used (urllib), so no new dependency.

Daraja non-negotiables (from the integration guide):
  * phone as 254XXXXXXXXX (no +, no leading 0)
  * amount is whole KES, 1–250,000
  * access token lasts 3599s — cache one, refresh on expiry
  * callback URL must be public HTTPS
  * Daraja does NOT retry a missed callback — store CheckoutRequestID the
    moment STK Push returns and reconcile via STK Query
"""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

# The public test passkey from Safaricom's sandbox documentation. It only
# works against the sandbox (shortcode 174379); production must supply its
# own passkey through DARAJA_PASSKEY.
SANDBOX_PASSKEY = ("bfb279f9aa9bdbcf158e97dd71a467cd2e0c893059b10f78e6b72ada1ed2c919")
SANDBOX_SHORTCODE = "174379"
SANDBOX_PHONE = "254708374149"  # Safaricom's sandbox test number

HOSTS = {
    "sandbox": "https://sandbox.safaricom.co.ke",
    "production": "https://api.safaricom.co.ke",
}
DEFAULT_CALLBACK_URL = "https://nativego-flask.vercel.app/api/payments/stk/callback"


class DarajaError(Exception):
    """Anything that goes wrong talking to Daraja (auth, network, API error)."""


def env():
    """'sandbox' or 'production' (default sandbox)."""
    return "production" if os.environ.get("DARAJA_ENV", "sandbox").lower() == "production" else "sandbox"


def base_url():
    return HOSTS[env()]


def configured():
    """True when a consumer key and secret are set (the minimum needed to
    talk to Daraja)."""
    return bool(os.environ.get("DARAJA_CONSUMER_KEY")
                and os.environ.get("DARAJA_CONSUMER_SECRET"))


def shortcode():
    return os.environ.get("DARAJA_SHORTCODE", SANDBOX_SHORTCODE)


def passkey():
    """Sandbox uses the public test passkey; production MUST set its own."""
    if env() == "production":
        return os.environ.get("DARAJA_PASSKEY", "")
    return os.environ.get("DARAJA_PASSKEY", SANDBOX_PASSKEY)


def callback_url():
    return os.environ.get("DARAJA_CALLBACK_URL", DEFAULT_CALLBACK_URL)


# ------------------------------------------------------------------- phones ---
_PHONE_RE = re.compile(r"^254[17]\d{8}$")


def normalise_phone(raw):
    """Normalise a Kenyan mobile number to 2547XXXXXXXX / 2541XXXXXXXX.
    Accepts 07XX/01XX, +254..., 254... and bare 7XX/1XX. Returns None when
    the number is not a valid Kenyan mobile."""
    if not raw:
        return None
    p = re.sub(r"[\s\-()]", "", str(raw).strip())
    if p.startswith("+254"):
        p = p[1:]
    elif p.startswith("0") and len(p) == 10 and p[1] in "17":
        p = "254" + p[1:]
    elif len(p) == 9 and p[0] in "17":
        p = "254" + p
    return p if _PHONE_RE.match(p) else None


# --------------------------------------------------------------------- http ---
def _request_json(method, url, payload=None, headers=None):
    """One HTTP call returning the parsed JSON response. Raises DarajaError
    on network failure, non-2xx status, or a body that is not JSON. This is
    the single HTTP seam — tests patch this, never the real network."""
    data = None
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise DarajaError(f"Daraja HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # noqa: BLE001 - network errors become DarajaError
        raise DarajaError(f"Daraja request failed: {exc}") from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise DarajaError(f"Daraja returned non-JSON: {body[:200]}") from exc


def _post_json(url, payload, headers=None):
    """POST a JSON body, return the parsed JSON response."""
    return _request_json("POST", url, payload, headers)


def _get_json(url, headers=None):
    """GET with no body, return the parsed JSON response. The OAuth token
    endpoint is a GET — POSTing to it makes the gateway answer an empty
    object instead of a token."""
    return _request_json("GET", url, None, headers)


# ------------------------------------------------------- access token (cached) ---
_token_cache = {"token": None, "expires_at": 0.0}


def get_access_token():
    """OAuth token, cached until shortly before its 3599s expiry. A fresh
    token request invalidates the previous one, so we only ever hold one."""
    now = time.time()
    if _token_cache["token"] and now < _token_cache["expires_at"] - 60:
        return _token_cache["token"]
    key = os.environ.get("DARAJA_CONSUMER_KEY", "")
    secret = os.environ.get("DARAJA_CONSUMER_SECRET", "")
    if not key or not secret:
        raise DarajaError("Daraja consumer key/secret are not configured")
    creds = base64.b64encode(f"{key}:{secret}".encode()).decode()
    resp = _get_json(
        f"{base_url()}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": f"Basic {creds}"})
    token = resp.get("access_token")
    if not token:
        raise DarajaError(f"Daraja token request failed: {resp}")
    try:
        ttl = int(resp.get("expires_in", 3599))
    except (TypeError, ValueError):
        ttl = 3599
    _token_cache["token"] = token
    _token_cache["expires_at"] = now + ttl
    return token


def _stk_password(timestamp):
    """base64(shortcode + passkey + timestamp), timestamp YYYYMMDDHHMMSS."""
    raw = f"{shortcode()}{passkey()}{timestamp}".encode()
    return base64.b64encode(raw).decode()


# ------------------------------------------------------------------ STK Push ---
def stk_push(phone, amount, account_ref, callback=None):
    """Send an M-Pesa STK Push (Lipa na M-Pesa Online) to `phone` for
    `amount` whole KES. Returns a dict with checkout_request_id,
    merchant_request_id, response_code and response_description.
    Raises DarajaError when Daraja refuses or the call fails."""
    phone = normalise_phone(phone)
    if not phone:
        raise DarajaError("Invalid M-Pesa phone number")
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise DarajaError("Amount must be a whole number of shillings")
    if not 1 <= amount <= 250000:
        raise DarajaError("Amount must be between KES 1 and KES 250,000")
    if env() == "production" and not passkey():
        raise DarajaError("DARAJA_PASSKEY is required in production")
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    payload = {
        "BusinessShortCode": shortcode(),
        "Password": _stk_password(ts),
        "Timestamp": ts,
        "TransactionType": "CustomerPayBillOnline",
        "Amount": amount,
        "PartyA": phone,
        "PartyB": shortcode(),
        "PhoneNumber": phone,
        "CallBackURL": callback or callback_url(),
        "AccountReference": (account_ref or "NativeGo")[:12],
        "TransactionDesc": "NativeGo booking payment",
    }
    resp = _post_json(
        f"{base_url()}/mpesa/stkpush/v1/processrequest", payload,
        headers={"Authorization": f"Bearer {get_access_token()}"})
    code = str(resp.get("ResponseCode", ""))
    if code != "0":
        raise DarajaError(
            f"STK Push refused ({code}): "
            f"{resp.get('ResponseDescription', resp.get('errorMessage', ''))}")
    checkout = resp.get("CheckoutRequestID", "")
    merchant = resp.get("MerchantRequestID", "")
    if not checkout:
        raise DarajaError(f"STK Push gave no CheckoutRequestID: {resp}")
    return {
        "checkout_request_id": checkout,
        "merchant_request_id": merchant,
        "response_code": code,
        "response_description": resp.get("ResponseDescription", ""),
    }


def stk_query(checkout_request_id):
    """Ask Daraja for the current state of an STK Push. Returns the raw
    response dict (ResultCode, ResultDesc, CallbackMetadata when paid)."""
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    payload = {
        "BusinessShortCode": shortcode(),
        "Password": _stk_password(ts),
        "Timestamp": ts,
        "CheckoutRequestID": checkout_request_id,
    }
    return _post_json(
        f"{base_url()}/mpesa/stkpushquery/v1/query", payload,
        headers={"Authorization": f"Bearer {get_access_token()}"})


# ------------------------------------------------------------------ callback ---
def parse_callback(body):
    """Normalise a Daraja STK callback body into a flat dict, or None when
    the body is not an STK callback at all. Handles both the parsed JSON
    dict and a raw JSON string."""
    if isinstance(body, (str, bytes)):
        try:
            body = json.loads(body)
        except ValueError:
            return None
    if not isinstance(body, dict):
        return None
    cb = (body.get("Body") or {}).get("stkCallback")
    if not isinstance(cb, dict):
        return None
    try:
        result_code = int(cb.get("ResultCode", -1))
    except (TypeError, ValueError):
        result_code = -1
    out = {
        "merchant_request_id": cb.get("MerchantRequestID", ""),
        "checkout_request_id": cb.get("CheckoutRequestID", ""),
        "result_code": result_code,
        "result_desc": cb.get("ResultDesc", ""),
        "amount": None,
        "receipt": "",
        "phone": "",
        "transaction_date": "",
    }
    meta = (cb.get("CallbackMetadata") or {}).get("Item") or []
    for item in meta:
        if not isinstance(item, dict):
            continue
        name, value = item.get("Name"), item.get("Value")
        if name == "Amount":
            out["amount"] = value
        elif name == "MpesaReceiptNumber":
            out["receipt"] = str(value or "")
        elif name == "PhoneNumber":
            out["phone"] = str(value or "")
        elif name == "TransactionDate":
            out["transaction_date"] = str(value or "")
    return out


def query_outcome(query_resp):
    """Turn an STK Query response into (status, receipt, result_desc).
    Only a ResultCode 0 WITH a receipt is a success — a 0 without one means
    Daraja has not finished with the payment yet, so the caller leaves it
    pending. 1032 is the customer cancelling on their phone."""
    if not isinstance(query_resp, dict):
        return None, "", ""
    try:
        code = int(query_resp.get("ResultCode", -1))
    except (TypeError, ValueError):
        return None, "", ""
    desc = str(query_resp.get("ResultDesc", ""))
    receipt, amount = "", None
    meta = (query_resp.get("CallbackMetadata") or {}).get("Item") or []
    for item in meta:
        if isinstance(item, dict) and item.get("Name") == "MpesaReceiptNumber":
            receipt = str(item.get("Value") or "")
    if code == 0 and receipt:
        return "success", receipt, desc
    if code == 0:
        return None, "", desc  # still in flight — stay pending
    if code == 1032:
        return "cancelled", "", desc
    return "failed", "", desc
