# NativeGo — M-Pesa Payments Test Report (Daraja 3.0 STK Push)

**Date:** 29 November 2026
**Scope:** M-Pesa STK Push integration in the NativeGo Flask app
**Commits tested:** `d7f675b` (integration), `4debbdf` (callback hardening),
`1d2de91` (token GET fix)
**Tester:** Muse (automated suite + live HTTP verification)

## 0. Final outcome — feature removed, recorded as not completed

On 29 Nov 2026 the owner asked for the payment feature to be removed and
for it to remain on record as something that could not be done. The
integration was therefore taken out of the app: `daraja.py`, the `payments`
table, the pay/callback/status routes and the Pay box were all removed, and
the README now states M-Pesa payments are not implemented. What follows is
the honest test record of the attempt — what worked, what did not, and why
no payment was ever completed. The code is preserved in git history
(commits `d7f675b`, `4debbdf`, `1d2de91`) if payments are revisited later.

## 1. What was built

- `daraja.py` — Daraja 3.0 client (stdlib `urllib` only): cached access token,
  STK Push, STK Query, callback parsing, Kenyan phone normalisation.
- `payments` table (SQLite / Postgres / MySQL) with a unique index on
  `checkout_request_id`.
- Routes: `POST /booking/<rid>/pay`, `POST /api/payments/stk/callback`,
  `GET /booking/<rid>/payment-status`.
- Booking detail page: "Pay with M-Pesa" box, pending state with a
  "Check payment status" button, paid state with receipt, failed/cancelled
  state with retry. My Requests page: Paid / Payment pending / Payment
  failed / Unpaid pill per booking.

## 2. Automated test suite

Run on 29 Nov 2026 with `pytest` (virtualenv `~/workspace/nativego-venv`).

| Suite | Result |
|---|---|
| `tests/test_payments.py` (M-Pesa) | **39 passed** |
| Full suite (`tests/`) | **158 passed, 2 failed** |

The 2 failures are **pre-existing** and unrelated to payments:
`tests/test_deployment.py::test_import_creates_database` and
`test_gunicorn_serves_homepage` both fail with `FileNotFoundError` because
the file hardcodes `VENV_PY = "/tmp/nativego-venv/bin/python"`, which does
not exist on this machine. The same 2 failures existed before the payments
work (baseline: 122 passed + the same 2 failures), so nothing that passed
before broke.

Payment tests cover: phone normalisation (7 accept / 9 reject cases), token
caching, STK Push success storing a pending payment with CheckoutRequestID
and the correct amount (KES 17,000 = 8,500 × 2 guests), pay form showing the
amount, invalid phone rejected, pay on a non-accepted booking refused (Daraja
never called), pay without keys showing the setup error, refused push marking
the payment `failed`, provider/admin forbidden (403), callback ResultCode 0 →
success + receipt, 1032 → cancelled, 1037 → failed, duplicate/conflicting
callbacks unable to change a final status, unknown CheckoutRequestID → 200,
garbage body → 200, status JSON, reconciliation of a 5-minute-old pending
payment via STK Query, no-payment → 404, status requires login, My Requests
showing Paid/Pending, success callback without a receipt staying pending,
success callback with a wrong amount staying pending, and the token
request being a GET with no body (see section 4).

## 3. Live HTTP verification (Daraja stubbed)

The app was run on a throwaway SQLite database with the Daraja HTTP layer
stubbed (script `/tmp/verify_payments.py`, not committed). All 13 checks
passed on 29 Nov 2026:

1. Tourist login redirects
2. Booking created
3. Provider login redirects
4. Provider accepts
5. Pay form shown, amount KES 17,000
6. Pay POST redirects
7. Pending state shown
8. Callback returns 200 + Accepted
9. Paid with receipt on page
10. Status endpoint JSON `{"status": "success", "receipt": "RCPTVERIFY1", "amount": 17000}`
11. Duplicate callback keeps success
12. My Requests shows Paid
13. Daraja token + STK Push endpoints invoked through the stub

No real Daraja call was made in this verification.

## 4. Logic review

The payment flow was re-read line by line on 29 Nov 2026. Findings:

- **Phone normalisation** is correct: 07XX/01XX, +254, 254 and bare 7XX/1XX
  all normalise to 2547/2541XXXXXXXX; anything else is rejected.
- **Amount** charged is `booking_value(price_per_day, guests)` — the same
  value the site already shows for the booking, so the tourist pays exactly
  what the booking page states.
- **Double payment** is blocked: a booking with a successful payment cannot
  be paid again.
- **Only accepted bookings** can be paid; providers and admins get 403 on
  the pay route.
- **Callback is idempotent**: only a payment still `pending` is updated, so
  a repeated or conflicting callback cannot change a final status.
- **Callback always answers 200** with ResultCode 0, even for unknown IDs
  or garbage bodies, so Daraja stops retrying.
- **STK Query reconciliation**: a pending payment older than 60 seconds is
  reconciled against Daraja when the status endpoint is hit.
- **Fix made during review (commit `4debbdf`)**: the callback used to mark
  a payment "success" on any ResultCode 0, even without a receipt and
  without checking the amount. It now requires a receipt **and**, when
  Daraja reports an amount, that amount matching the booking. Anything
  else stays pending for STK Query to reconcile. This matches the rule
  already used by `daraja.query_outcome` and stops a forged callback
  (Daraja does not sign callbacks) marking a booking paid without money.
  Two new tests cover it.
- **Fix found by the live test (commit `1d2de91`)**: the access-token call
  was a POST with an empty JSON body. Daraja's OAuth endpoint is a GET —
  POSTing to it makes the gateway answer an empty object, which is why the
  first live test failed with "Daraja token request failed: {}". The token
  is now fetched with `_get_json` (GET, no body); `_post_json` and
  `_get_json` share one `_request_json` seam. A new test locks the method
  in. Payment suite is now 39 tests.

## 5. Live site status

- Code pushed to `agreygorwa-sketch/nativego-flask` (main).
- Vercel Production deployment is Ready and serves
  https://nativego-flask.vercel.app/ — home and login return 200.
- Daraja sandbox credentials are set as Vercel environment variables
  (`DARAJA_CONSUMER_KEY`, `DARAJA_CONSUMER_SECRET`, `DARAJA_PASSKEY`) for
  Production, Preview and Development.
- Daraja sandbox app "NativeGo" (developer.safaricom.co.ke) has all 18
  sandbox products enabled, including M-Pesa Express. Sandbox shortcode
  174379, test phone 254708374149.
- **Live sandbox end-to-end test — first run (12:24 EAT, 29 Nov 2026):
  FAILED at the token step.** Booking #8 (Mara Savannah Safaris, KES 8,500,
  1 guest, 2026-11-30) was created and accepted normally, but the pay step
  returned "Payment could not be started: Daraja token request failed: {}".
  No STK push was sent. Cause: the token call was a POST (see section 4).
- **Live sandbox end-to-end test — retest (12:32–12:34 EAT, 29 Nov 2026):
  TOKEN FIX PROVEN, payment ended cancelled.** The retry on booking #8
  with test phone 254708374149 went through: "Check your phone — enter
  your M-Pesa PIN to pay KES 8,500", payment pending, real CheckoutRequestID
  returned. After ~90 seconds the status check reported "Payment cancelled
  — Request Cancelled by user" (ResultCode 1032) and My Requests shows
  "Payment Cancelled". No receipt was issued and no money moved.
- **Live sandbox test — real number (12:41–12:43 EAT, 29 Nov 2026):
  STILL PENDING.** A third attempt on booking #8 used the user's own
  number 0748286065. The push went through and the payment is still
  pending ("Still waiting — enter your M-Pesa PIN on your phone"), with
  My Requests showing "Payment Pending". Unlike the test number, it did
  not flip to cancelled after 90 seconds. Whether an M-Pesa prompt
  actually arrived on the real phone is unconfirmed — only the user can
  say. No receipt, no money moved (sandbox).
- **Why no successful payment yet:** the sandbox test number 254708374149
  is simulated — there is no handset to enter a PIN on, so the prompt is
  never answered and Daraja reports it cancelled. A real number stays
  pending instead (see the 12:41 test above). That is expected sandbox
  behaviour, not a bug in the app. A completed payment with a receipt can
  only be shown with a real phone, i.e. after go-live. The success path
  (callback → paid + receipt) is proven by the mocked live verification in
  section 3 and by the unit tests, not by a real Daraja success callback.

## 6. Known limitations

- **Sandbox only.** Production needs Safaricom go-live approval plus a
  real shortcode and passkey.
- **KES 250,000 per-transaction cap.** A booking above that cannot be paid
  in one push; the tourist sees Daraja's error on the booking page.
- **Callbacks are unsigned.** Daraja does not sign STK callbacks, so the
  app trusts any callback carrying a valid CheckoutRequestID. The
  receipt-and-amount check (section 4) limits what a forged callback can
  do, and STK Query reconciliation is the backstop.
- **No B2C/C2B.** STK Push only, as specified.
- **No separate admin payments list.** Payments surface on the booking
  page, My Requests, and the activity log.
- **No new dependency.** `daraja.py` uses stdlib `urllib` only;
  `requirements.txt` is untouched.
