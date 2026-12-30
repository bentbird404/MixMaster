"""Email via SMTP, configured in the server's .env.

SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, SMTP_FROM (an address, or
"Name <address>"; with iCloud it can be any address on your custom domain),
SMTP_SECURITY (starttls | ssl | none), MIXMASTER_ADMIN_EMAIL (who gets admin
notices), MIXMASTER_PUBLIC_URL (base for links in emails, e.g. https://mixes.example.com).
Mail is sent on a background thread; failures are logged, never raised.
"""
import logging, os, smtplib, ssl, threading
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

LOG = logging.getLogger("mixmaster")
HOST = os.environ.get("SMTP_HOST", "").strip()
PORT = int(os.environ.get("SMTP_PORT", "0") or 0)
USER = os.environ.get("SMTP_USER", "")
PASSWORD = os.environ.get("SMTP_PASSWORD", "")
FROM = os.environ.get("SMTP_FROM", "").strip() or USER
SECURITY = os.environ.get("SMTP_SECURITY", "starttls").lower()
ADMIN_EMAIL = os.environ.get("MIXMASTER_ADMIN_EMAIL", "").strip()
PUBLIC_URL = os.environ.get("MIXMASTER_PUBLIC_URL", "").rstrip("/")
SENT = []        # last few messages (tests and the Users page "last email" note)


def configured():
    return bool(HOST and FROM)


def link(path, fallback_base=""):
    return (PUBLIC_URL or fallback_base.rstrip("/")) + path


def _send(to, subject, body, reply_to=""):
    msg = EmailMessage()
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["From"], msg["To"], msg["Subject"] = FROM, to, subject
    msg["Date"], msg["Message-ID"] = formatdate(localtime=True), make_msgid(domain=parseaddr(FROM)[1].split("@")[-1] or None)
    msg.set_content(body)
    port = PORT or (465 if SECURITY == "ssl" else 587 if SECURITY == "starttls" else 25)
    ctx = ssl.create_default_context()
    if SECURITY == "ssl":
        s = smtplib.SMTP_SSL(HOST, port, timeout=30, context=ctx)
    else:
        s = smtplib.SMTP(HOST, port, timeout=30)
        if SECURITY == "starttls":
            s.starttls(context=ctx)
    with s:
        if USER:
            s.login(USER, PASSWORD)
        s.send_message(msg)


def send(to, subject, body):
    """Queue an email. Returns False if email isn't set up (the message is only logged)."""
    if not to:
        return False
    SENT.append(dict(to=to, subject=subject, body=body))
    del SENT[:-20]
    if not configured():
        LOG.info("email not configured; would send to %s: %s", to, subject)
        return False

    def run():
        try:
            _send(to, subject, body)
            LOG.info("email sent to %s: %s", to, subject)
        except Exception as e:
            LOG.warning("email to %s failed: %s", to, e)
    threading.Thread(target=run, daemon=True).start()
    return True


def send_now(to, subject, body, reply_to=""):
    """Send while the caller waits. Raises if email isn't set up or the message didn't go."""
    if not to or not configured():
        raise RuntimeError("email isn't set up (SMTP_HOST, SMTP_FROM and MIXMASTER_ADMIN_EMAIL)")
    _send(to, subject, body, reply_to)
    LOG.info("email sent to %s: %s", to, subject)


def to_admin(subject, body):
    if not ADMIN_EMAIL:
        LOG.warning("MIXMASTER_ADMIN_EMAIL isn't set; admin email not sent: %s", subject)
        return False
    return send(ADMIN_EMAIL, subject, body)
