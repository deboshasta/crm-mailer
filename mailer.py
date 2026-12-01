# -*- coding: utf-8 -*-
"""Provider-agnostic mailer for the CRM sequencer.
Reads From / Reply-To / safe-mode from settings, and transport (SMTP host/user/pass)
from private.config. Safe-mode routes every send to settings.safe_mode_recipient (you),
so NO client is ever emailed until mail_safe_mode is turned off.
"""
import ssl, smtplib, os, re
from email.message import EmailMessage
from db import connect

# Every CRM email that lands in Simon's own inbox starts with "smCRM " so one inbox rule catches
# all of them. Applied centrally here rather than at each call site: there are a dozen owner
# notifications across seven scripts, and any new one would otherwise have to remember the prefix.
# Keyed on the INTENDED recipient, so a client email that safe-mode reroutes to Simon is not
# tagged as a CRM notification (it keeps its "[SAFE -> client]" marker instead).
OWNER_ADDR = "simon@thesimonshow.com"
_SMCRM_TAG = re.compile(r"^\s*(?:\U0001F4BB️?\s*)?\[?\s*smCRM\s*\]?\s*[-:]?\s*", re.I)

def is_owner_addr(to_email, cfg=None):
    a = str(to_email or "").strip().lower()
    return a == OWNER_ADDR or (bool(cfg) and a == str(cfg.get("from_email") or "").strip().lower())

# /!\/!\ TWO SUBJECT SHAPES ARE EXEMPT, AND BOTH ARE HIS OWN WORDING.
#     "<laptop>New lead:" (2026-11-30) and "<laptop> !! GCal!" (2026-12-01, "so i get emails that
#     have the new prefix [laptop] !! GCal! anywhere the prefix used to be [laptop] smCRM
#     !!(calendar) GCal!").
#     /!\ THE COST, WHICH IS HIS DECISION: neither carries "smCRM", so an inbox rule keyed on that
#        word catches neither a new lead nor a GCal! reminder.
#     /!\ WITHOUT THE EXEMPTION THE LAPTOP APPEARS TWICE. _SMCRM_TAG requires "smCRM", so a
#        leading laptop with no smCRM after it is not stripped and the subject becomes
#        "<laptop> smCRM <laptop> !! GCal!".
#     /!\ KEEP THIS NARROW. It names the two shapes and nothing else - "anything starting with the
#        laptop" would exempt everything, because that is what the tag itself starts with.
_SELF_TAGGED = re.compile(r"^\s*\U0001F4BB\uFE0F?(?:New lead\b|\s*\u203C\uFE0F?\s*GCal!)")

def smcrm_subject(subject):
    """Idempotent: normalises any existing (computer-emoji) smCRM / [smCRM] tag instead of doubling it."""
    t = str(subject or "")
    if _SELF_TAGGED.match(t):
        return t.lstrip()
    return "\U0001F4BB smCRM " + _SMCRM_TAG.sub("", t).lstrip()

# Signature card image: embedded INLINE (Content-ID) so email clients render it without the
# recipient clicking "display images" (which they must do for remote-URL images).
# /!\ SERVED FROM THE NEW SITE, NOT THE WORDPRESS MEDIA LIBRARY (moved 2026-11-01). This URL
#     is on EVERY email, and the WordPress install it used to live in may be deleted - 81
#     already-sent emails still point at the old one, which is why that copy is left in place
#     for as long as WordPress exists rather than being removed.
# /!\ THERE ARE FIVE LIVE COPIES OF THIS URL: here, approve-email.js, run-due.js, send-now.js
#     and public.submit_booking. Change one and the same email looks different depending on
#     which sender happened to send it.
_CARD_URL = "https://ideas.thesimonshow.com/assets/business-card.jpg"
_CARD_LOCAL = os.path.join(os.path.dirname(__file__), "assets", "signature-card.jpg")

def load_config():
    c = connect(); cur = c.cursor()
    cur.execute("select mail_safe_mode, safe_mode_recipient, send_from_email, send_from_name from settings where id=1")
    s = cur.fetchone()
    cur.execute("select key, value from private.config where key like 'smtp\\_%'")
    sm = {k: v for k, v in cur.fetchall()}
    c.close()
    return {
        "safe_mode": bool(s[0]), "safe_recipient": str(s[1]),
        "from_email": str(s[2]), "from_name": s[3],
        "host": sm.get("smtp_host", "smtp.zoho.com"),
        "port": int(sm.get("smtp_port", "465")),
        "user": sm.get("smtp_user"), "password": sm.get("smtp_password"),
    }

def send_email(to_email, subject, html_body, reply_to=None, attachments=None, owner=False, cc=None,
               headers=None):
    """attachments: optional list of (filename, data_bytes, mime_type),
    e.g. ("Deposit-Receipt.pdf", b"...", "application/pdf").
    owner=True marks an owner notification already addressed to Simon (approval emails, self check-ins,
    alerts): no safe-mode reroute and no [SAFE ->] subject tag - it is never a client email.
    cc: optional extra recipient(s) (str or list) copied on the send; dropped when safe-mode reroutes.
    headers: optional {"Message-ID"|"In-Reply-To"|"References": value} for RFC 5322 threading.
             Returns the Message-ID actually set, so the caller can store a thread anchor."""
    cfg = load_config()
    if not cfg["user"] or not cfg["password"]:
        raise RuntimeError("SMTP not configured yet (private.config smtp_user / smtp_password).")
    # SAFE MODE: redirect the real send to you, tag the intended recipient in the subject
    reroute = cfg["safe_mode"] and not owner
    real_to = cfg["safe_recipient"] if reroute else to_email
    subj = f"[SAFE -> {to_email}] {subject}" if reroute else subject
    if is_owner_addr(to_email, cfg):        # anything addressed to Simon gets the smCRM prefix
        subj = smcrm_subject(subj)

    msg = EmailMessage()
    msg["From"] = f"{cfg['from_name']} <{cfg['from_email']}>"
    msg["To"] = real_to
    if cc and not reroute:                       # send_message delivers to To + Cc from the headers
        msg["Cc"] = cc if isinstance(cc, str) else ", ".join(cc)
    msg["Reply-To"] = reply_to or cfg["from_email"]
    msg["Subject"] = subj
    # ─── RFC 5322 THREADING ─────────────────────────────────────────────────────
    # ⚠⚠ AN ALLOW-LIST, NOT A PASS-THROUGH DICT. An arbitrary caller-supplied header map is a
    #    header-injection surface; only these three can ever be set from here.
    # ⚠⚠ EACH ONE IS DELETED FIRST, because EmailMessage.__setitem__ APPENDS rather than
    #    replaces. Two Message-ID headers on one message is worse than none - receivers differ on
    #    which they honour, so a thread would split unpredictably.
    # ⚠ CR/LF is stripped before the value goes near a header, so a smuggled newline cannot
    #   inject a header of its own. Values here come from our own code today, not from a client,
    #   but the cost of the guard is one regex.
    for _hk in ("Message-ID", "In-Reply-To", "References"):
        _hv = (headers or {}).get(_hk)
        if not _hv: continue
        _hv = re.sub(r"[\r\n]+", " ", str(_hv)).strip()
        if not _hv: continue
        del msg[_hk]
        msg[_hk] = _hv
    # embed the signature card image inline (Content-ID) -> no "display images" prompt
    inline = []
    if _CARD_URL in html_body and os.path.exists(_CARD_LOCAL):
        html_body = html_body.replace(_CARD_URL, "cid:sigcard")
        with open(_CARD_LOCAL, "rb") as f:
            inline.append(("<sigcard>", f.read()))
    msg.set_content("This message is best viewed in an HTML-capable email client.")
    msg.add_alternative(html_body, subtype="html")
    if inline:
        html_part = msg.get_payload()[1]   # 0 = text/plain, 1 = text/html
        for (cid, data) in inline:
            html_part.add_related(data, maintype="image", subtype="jpeg", cid=cid)
    # file attachments promote the message to multipart/mixed automatically
    for (fn, data, mime) in (attachments or []):
        maintype, _, subtype = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=fn)

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx) as smtp:
        smtp.login(cfg["user"], cfg["password"])
        smtp.send_message(msg)
    # message_id is additive: callers read named keys, and the thread anchor has to come back from
    # the send rather than be guessed, because this is where it was actually set.
    return {"routed_to": real_to, "safe_mode": cfg["safe_mode"],
            "attachments": [a[0] for a in (attachments or [])],
            "message_id": msg.get("Message-ID")}

if __name__ == "__main__":
    # smoke test: send a sample to yourself (safe-mode routes to you anyway)
    r = send_email("client@example.com", "CRM mailer test",
                   "<p>Hi Simon - this is a test send from the new CRM mailer.</p>"
                   "<p>If you got this, Zoho SMTP is wired and safe-mode is working.</p>")
    print("sent:", r)
