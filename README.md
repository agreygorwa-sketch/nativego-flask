# NativeGo — Web Platform

A tourism marketplace that connects tourists with verified local providers across Kenya. Built with Python Flask and SQLite, for the Software Engineering course (Group B).

## Run it

```bash
pip install -r requirements.txt   # once
python3 app.py                    # → http://localhost:5050
```

The database is created on first start, with demo data. A `secret.key` file is created next to `app.py` — never share or upload it.

## Demo accounts

| Role | Email | Password |
| --- | --- | --- |
| Tourist | tourist@demo.co.ke | demo123 |
| Provider | david@demo.co.ke | demo123 |
| Admin | admin@nativego.co.ke | admin123 |

## Tests

```bash
python -m pytest tests/ -v
```

## Provider verification (email, then document, then admin approval)

New providers must verify their email, then upload a verification document,
before the admin can approve them. Email is sent through SMTP — set these
variables (Vercel → Settings → Environment Variables, or a local `.env`):

- `SMTP_HOST` (e.g. `smtp.resend.com` or `smtp.gmail.com`)
- `SMTP_PORT` (465 for SSL, 587 for TLS)
- `SMTP_USER` and `SMTP_PASS` (for Resend SMTP the user is `resend` and the
  password is the API key; for Gmail the password is an app password)
- `SMTP_FROM` (optional — defaults to SMTP_USER)

If SMTP is not configured, the email step is skipped and only the document
check applies, so signups never get stuck waiting for a mail that cannot go
out. Accounts created before verification existed are treated as verified.

## Payments (M-Pesa via Daraja 3.0)

Tourists pay for an **accepted** booking with M-Pesa. The booking page shows
a "Pay with M-Pesa" box: the tourist types their own M-Pesa number, the app
sends an STK Push (Lipa na M-Pesa Online), and they confirm with their PIN
on their phone. The amount is the booking total (price per day × guests).
Daraja calls back to `/api/payments/stk/callback` with the result, and the
booking page shows Paid (with the M-Pesa receipt number), Pending, or
Failed/Cancelled with a retry. If a payment is still pending after a minute,
the status check reconciles it against Daraja (STK Query). No real money
moves until the customer approves the prompt on their phone.

Set these environment variables (Vercel → Settings → Environment Variables,
or a local `.env`):

- `DARAJA_CONSUMER_KEY` and `DARAJA_CONSUMER_SECRET` — from your Daraja app
- `DARAJA_ENV` — `sandbox` (default) or `production`
- `DARAJA_SHORTCODE` — sandbox default `174379`; production is your own
  Paybill/Till shortcode
- `DARAJA_PASSKEY` — sandbox default is the public test passkey; production
  MUST set its own passkey
- `DARAJA_CALLBACK_URL` — default
  `https://nativego-flask.vercel.app/api/payments/stk/callback`

To get sandbox keys: create an account at
[developer.safaricom.co.ke](https://developer.safaricom.co.ke), create an app,
enable the M-Pesa Express (STK Push) product, and copy its consumer key and
secret. Sandbox test phone: `254708374149`. Going live needs Safaricom's
go-live approval plus a real shortcode and passkey — until then the app stays
on the sandbox.

Without `DARAJA_CONSUMER_KEY`/`DARAJA_CONSUMER_SECRET` set, the pay button
tells the tourist "M-Pesa is not set up yet" instead of crashing.

## Notes

- Passwords are hashed, every form carries a CSRF token, and logins are rate-limited. All admin actions are written to an audit log (`/admin/activity`).
