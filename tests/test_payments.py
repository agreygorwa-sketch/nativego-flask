"""M-Pesa payments via Safaricom Daraja 3.0 (STK Push).

The Daraja HTTP layer is mocked at daraja._post_json — no test ever hits
the real sandbox. The app's own DB is the fresh throwaway SQLite DB from
conftest (db_path fixture).
"""
import sqlite3
from datetime import date, timedelta

import pytest

import daraja
from app import app as app_module  # noqa: F401  (import registers routes)
import app as app_mod

from conftest import (db_all, db_count, db_one, get_csrf,
                      login, login_as_provider, login_as_tourist, post)

FUTURE_DATE = (date.today() + timedelta(days=30)).isoformat()

STK_OK = {
    "ResponseCode": "0",
    "ResponseDescription": "Success. Request accepted for processing",
    "MerchantRequestID": "test-merchant-1",
    "CheckoutRequestID": "ws_CO_test123",
}
TOKEN_OK = {"access_token": "tok-test", "expires_in": "3599"}
QUERY_OK = {
    "ResponseCode": "0",
    "ResponseDescription": "The service request has been accepted successfully",
    "MerchantRequestID": "test-merchant-1",
    "CheckoutRequestID": "ws_CO_test123",
    "ResultCode": "0",
    "ResultDesc": "The service request is processed successfully.",
    "CallbackMetadata": {"Item": [
        {"Name": "Amount", "Value": 17000},
        {"Name": "MpesaReceiptNumber", "Value": "RCPT123ABC"},
        {"Name": "TransactionDate", "Value": 20261129120000},
        {"Name": "PhoneNumber", "Value": 254722000101},
    ]},
}


def _callback_body(code, receipt="RCPT123ABC"):
    items = [{"Name": "Amount", "Value": 17000},
             {"Name": "PhoneNumber", "Value": 254722000101}]
    if receipt:
        items.append({"Name": "MpesaReceiptNumber", "Value": receipt})
    return {"Body": {"stkCallback": {
        "MerchantRequestID": "test-merchant-1",
        "CheckoutRequestID": "ws_CO_test123",
        "ResultCode": code,
        "ResultDesc": "The service request is processed successfully."
                      if code == 0 else "The service request was cancelled.",
        "CallbackMetadata": {"Item": items},
    }}}


@pytest.fixture(autouse=True)
def _reset_daraja(monkeypatch):
    """Fresh token cache + sandbox keys set, unless a test removes them."""
    daraja._token_cache.update(token=None, expires_at=0)
    monkeypatch.setenv("DARAJA_CONSUMER_KEY", "test-key")
    monkeypatch.setenv("DARAJA_CONSUMER_SECRET", "test-secret")
    monkeypatch.setenv("DARAJA_ENV", "sandbox")
    yield
    daraja._token_cache.update(token=None, expires_at=0)


@pytest.fixture()
def mock_daraja(monkeypatch):
    """Stub the single HTTP seam; records every call for assertions."""
    calls = []

    def fake_post(url, payload, headers=None):
        calls.append((url, payload))
        if "oauth" in url:
            return dict(TOKEN_OK)
        if "stkpushquery" in url:
            return dict(QUERY_OK)
        if "stkpush" in url:
            return dict(STK_OK)
        raise AssertionError(f"unexpected Daraja URL: {url}")

    def fake_get(url, headers=None):
        calls.append((url, None))
        if "oauth" in url:
            return dict(TOKEN_OK)
        raise AssertionError(f"unexpected Daraja URL: {url}")

    monkeypatch.setattr(daraja, "_post_json", fake_post)
    monkeypatch.setattr(daraja, "_get_json", fake_get)
    return calls


def _book_and_accept(client, db_path, pid=1, guests=2):
    """Tourist books provider 1; provider accepts. Returns the request id."""
    login_as_tourist(client)
    resp = post(client, f"/request/{pid}",
                {"date": FUTURE_DATE, "guests": str(guests), "notes": ""},
                csrf_path="/provider/1")
    assert resp.status_code == 302
    rid = db_one(db_path,
                 "SELECT id FROM requests WHERE provider_id=? "
                 "AND status='pending' ORDER BY id DESC LIMIT 1",
                 (pid,))["id"]
    c2 = client.application.test_client()
    login_as_provider(c2)
    assert post(c2, f"/request/{rid}/accept", {},
                csrf_path="/dashboard").status_code == 302
    assert db_one(db_path, "SELECT status FROM requests WHERE id=?",
                  (rid,))[0] == "accepted"
    return rid


def _pay(client, rid, phone="0722000101"):
    return post(client, f"/booking/{rid}/pay", {"phone": phone},
                csrf_path=f"/booking/{rid}")


def _set_payment_old(db_path, minutes=5):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE payments SET created_at = "
            "strftime('%Y-%m-%d %H:%M', 'now', ?)",
            (f"-{minutes} minutes",))
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------ phone numbers ---
@pytest.mark.parametrize("raw,expected", [
    ("0722000101", "254722000101"),
    ("0722 000 101", "254722000101"),
    ("+254722000101", "254722000101"),
    ("254722000101", "254722000101"),
    ("722000101", "254722000101"),
    ("0112345678", "254112345678"),
    ("+254112345678", "254112345678"),
])
def test_normalise_phone_accepts_kenyan_formats(raw, expected):
    assert daraja.normalise_phone(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "072200010", "07220001011", "0201234567", "25472200010",
    "254822000101", "071234567a", "12345", "+447911123456",
])
def test_normalise_phone_rejects_bad_numbers(raw):
    assert daraja.normalise_phone(raw) is None


# ------------------------------------------------------------- token caching ---
def test_access_token_cached_between_calls(mock_daraja):
    t1 = daraja.get_access_token()
    t2 = daraja.get_access_token()
    assert t1 == t2 == "tok-test"
    oauth_calls = [u for u, _ in mock_daraja if "oauth" in u]
    assert len(oauth_calls) == 1


def test_token_request_is_a_get_with_no_body(monkeypatch):
    # The Daraja OAuth endpoint is a GET — POSTing to it makes the gateway
    # answer an empty object instead of a token (seen live 29 Nov 2026:
    # "Daraja token request failed: {}").
    seen = {}

    def fake_request(method, url, payload=None, headers=None):
        seen["method"] = method
        seen["payload"] = payload
        return dict(TOKEN_OK)

    monkeypatch.setattr(daraja, "_request_json", fake_request)
    assert daraja.get_access_token() == "tok-test"
    assert seen["method"] == "GET"
    assert seen["payload"] is None


# -------------------------------------------------------------- pay happy path ---
def test_pay_accepted_booking_stores_pending_payment(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    resp = _pay(client, rid, "0722000101")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/booking/{rid}")
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row is not None
    assert row["status"] == "pending"
    assert row["checkout_request_id"] == "ws_CO_test123"
    assert row["merchant_request_id"] == "test-merchant-1"
    assert row["phone"] == "254722000101"
    assert row["amount"] == 8500 * 2  # price_per_day x guests
    assert row["tourist_id"] == 1
    # The pay page now shows the pending state, not the pay form.
    page = client.get(f"/booking/{rid}").get_data(as_text=True)
    assert "Payment pending" in page
    assert "Pay KES 17,000 with M-Pesa" not in page


def test_pay_page_shows_amount_and_form(client, db_path):
    rid = _book_and_accept(client, db_path)
    page = client.get(f"/booking/{rid}").get_data(as_text=True)
    assert "Payment (M-Pesa)" in page
    assert "Pay KES 17,000 with M-Pesa" in page
    assert 'name="phone"' in page
    assert "17,000" in page  # KES 8,500 x 2 guests


def test_pay_invalid_phone_rejected(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    resp = _pay(client, rid, "12345")
    assert resp.status_code == 302
    assert db_count(db_path, "SELECT COUNT(*) FROM payments") == 0
    assert "valid M-Pesa number" in client.get(f"/booking/{rid}").get_data(as_text=True)


def test_pay_non_accepted_booking_refused(client, db_path, mock_daraja):
    # Booking is still pending — the provider has not accepted it.
    login_as_tourist(client)
    resp = post(client, "/request/1",
                {"date": FUTURE_DATE, "guests": "2", "notes": ""},
                csrf_path="/provider/1")
    assert resp.status_code == 302
    rid = db_one(db_path,
                 "SELECT id FROM requests ORDER BY id DESC LIMIT 1")["id"]
    resp = _pay(client, rid, "0722000101")
    assert resp.status_code == 302
    assert db_count(db_path, "SELECT COUNT(*) FROM payments") == 0
    assert "only pay for a booking the provider has accepted" in \
        client.get(f"/booking/{rid}").get_data(as_text=True)
    assert not [u for u, _ in mock_daraja if "stkpush" in u]


def test_pay_without_daraja_keys_shows_setup_error(client, db_path, monkeypatch):
    monkeypatch.delenv("DARAJA_CONSUMER_KEY")
    monkeypatch.delenv("DARAJA_CONSUMER_SECRET")
    rid = _book_and_accept(client, db_path)
    resp = _pay(client, rid, "0722000101")
    assert resp.status_code == 302
    assert db_count(db_path, "SELECT COUNT(*) FROM payments") == 0
    assert "M-Pesa is not set up yet" in \
        client.get(f"/booking/{rid}").get_data(as_text=True)


def test_pay_refused_by_daraja_marks_payment_failed(client, db_path, monkeypatch):
    def failing_post(url, payload, headers=None):
        if "oauth" in url:
            return dict(TOKEN_OK)
        return {"ResponseCode": "1",
                "ResponseDescription": "The balance is insufficient."}
    monkeypatch.setattr(daraja, "_post_json", failing_post)
    monkeypatch.setattr(daraja, "_get_json",
                        lambda url, headers=None: dict(TOKEN_OK))
    rid = _book_and_accept(client, db_path)
    resp = _pay(client, rid, "0722000101")
    assert resp.status_code == 302
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row is not None
    assert row["status"] == "failed"
    assert "insufficient" in (row["result_desc"] or "").lower()
    page = client.get(f"/booking/{rid}").get_data(as_text=True)
    assert "Payment failed" in page


def test_pay_requires_tourist_role(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    c2 = client.application.test_client()
    login_as_provider(c2)
    resp = post(c2, f"/booking/{rid}/pay", {"phone": "0722000101"},
                csrf_path="/dashboard")
    assert resp.status_code == 403
    assert db_count(db_path, "SELECT COUNT(*) FROM payments") == 0


def test_pay_admin_is_forbidden(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    # An admin is not the tourist who owns the booking.
    c2 = client.application.test_client()
    login(c2, "admin@nativego.co.ke", "admin123")  # admin is not the owner
    resp = post(c2, f"/booking/{rid}/pay", {"phone": "0722000101"},
                csrf_path="/login")
    assert resp.status_code == 403  # role_required("tourist") blocks admins
    assert db_count(db_path, "SELECT COUNT(*) FROM payments") == 0


# ------------------------------------------------------------------- callback ---
def _post_callback(client, body):
    return client.post("/api/payments/stk/callback", json=body)


def test_callback_success_marks_paid_with_receipt(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    resp = _post_callback(client, _callback_body(0))
    assert resp.status_code == 200
    assert resp.get_json() == {"ResultCode": 0, "ResultDesc": "Accepted"}
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "success"
    assert row["mpesa_receipt_number"] == "RCPT123ABC"
    assert row["result_code"] == 0
    page = client.get(f"/booking/{rid}").get_data(as_text=True)
    assert "Paid" in page and "RCPT123ABC" in page


def test_callback_success_without_receipt_stays_pending(client, db_path,
                                                        mock_daraja):
    # ResultCode 0 with no receipt is not a success — Daraja has not
    # finished, so the payment stays pending for STK Query to reconcile.
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    resp = _post_callback(client, _callback_body(0, receipt=""))
    assert resp.status_code == 200
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "pending"
    assert row["mpesa_receipt_number"] == ""


def test_callback_success_with_wrong_amount_stays_pending(client, db_path,
                                                          mock_daraja):
    # A success callback whose amount does not match the booking is not
    # trusted — it stays pending for STK Query to reconcile.
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    body = _callback_body(0)
    for item in body["Body"]["stkCallback"]["CallbackMetadata"]["Item"]:
        if item["Name"] == "Amount":
            item["Value"] = 1
    resp = _post_callback(client, body)
    assert resp.status_code == 200
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "pending"


def test_callback_cancelled_marks_cancelled(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    resp = _post_callback(client, _callback_body(1032, receipt=""))
    assert resp.status_code == 200
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "cancelled"
    assert row["result_code"] == 1032
    page = client.get(f"/booking/{rid}").get_data(as_text=True)
    assert "Payment cancelled" in page


def test_callback_other_code_marks_failed(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    resp = _post_callback(client, _callback_body(1037, receipt=""))
    assert resp.status_code == 200
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "failed"
    assert row["result_code"] == 1037


def test_duplicate_callback_does_not_change_final_status(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    assert _post_callback(client, _callback_body(0)).status_code == 200
    # A second, identical callback must not touch the final status.
    assert _post_callback(client, _callback_body(0)).status_code == 200
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "success"
    assert row["mpesa_receipt_number"] == "RCPT123ABC"
    # And a conflicting late callback (cancel) must not overwrite success.
    assert _post_callback(client, _callback_body(1032, receipt="")).status_code == 200
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "success"


def test_callback_unknown_checkout_request_id_returns_200(client, db_path):
    body = _callback_body(0)
    body["Body"]["stkCallback"]["CheckoutRequestID"] = "ws_CO_unknown"
    resp = _post_callback(client, body)
    assert resp.status_code == 200
    assert resp.get_json() == {"ResultCode": 0, "ResultDesc": "Accepted"}
    assert db_count(db_path, "SELECT COUNT(*) FROM payments") == 0


def test_callback_garbage_body_returns_200(client, db_path):
    resp = client.post("/api/payments/stk/callback", json={"hello": "world"})
    assert resp.status_code == 200
    assert resp.get_json() == {"ResultCode": 0, "ResultDesc": "Accepted"}
    resp = client.post("/api/payments/stk/callback", data="not json",
                       content_type="application/json")
    assert resp.status_code == 200


# -------------------------------------------------------------- status endpoint ---
def test_payment_status_json(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    resp = client.get(f"/booking/{rid}/payment-status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "pending"
    assert data["amount"] == 17000
    assert data["receipt"] == ""


def test_payment_status_reconciles_old_pending_via_query(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    _set_payment_old(db_path, minutes=5)
    resp = client.get(f"/booking/{rid}/payment-status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "success"
    assert data["receipt"] == "RCPT123ABC"
    assert [u for u, _ in mock_daraja if "stkpushquery" in u]
    row = db_one(db_path, "SELECT * FROM payments WHERE request_id=?", (rid,))
    assert row["status"] == "success"


def test_payment_status_no_payment_is_404(client, db_path):
    rid = _book_and_accept(client, db_path)
    resp = client.get(f"/booking/{rid}/payment-status")
    assert resp.status_code == 404


def test_payment_status_requires_login(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    c2 = client.application.test_client()  # never logged in
    resp = c2.get(f"/booking/{rid}/payment-status")
    assert resp.status_code == 302  # redirected to login


# ------------------------------------------------------------- my-requests line ---
def test_my_requests_shows_payment_status(client, db_path, mock_daraja):
    rid = _book_and_accept(client, db_path)
    _pay(client, rid)
    page = client.get("/my-requests").get_data(as_text=True)
    assert "Payment pending" in page
    _post_callback(client, _callback_body(0))
    page = client.get("/my-requests").get_data(as_text=True)
    assert "Paid" in page
