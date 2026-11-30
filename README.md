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

## Payments (M-Pesa) — not implemented

M-Pesa payments are **not part of this system**. An STK Push integration
(Safaricom Daraja 3.0) was built and tested in the sandbox on 29 Nov 2026 —
token, push, pending state and status reconciliation all worked against the
live sandbox — but no payment was ever completed: the sandbox test number
has no handset to enter a PIN on, and a real number only stays pending.
The feature was removed at the owner's request and is recorded here as
not completed. Tourists and providers settle payment outside NativeGo.
Re-adding payments is future work: it needs the Daraja integration
(`daraja.py`, the `payments` table, the pay/callback/status routes) plus
Safaricom go-live approval and a real shortcode/passkey. See
`docs/PAYMENTS-TEST-REPORT.md` for the full test record of the attempt.

## Notes

- Passwords are hashed, every form carries a CSRF token, and logins are rate-limited. All admin actions are written to an audit log (`/admin/activity`).
