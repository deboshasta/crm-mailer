# -*- coding: utf-8 -*-
"""Failure-alerting Phase 4: a daily 'errors in the last 24h' digest.

Reads the central error_log table (written by deposit-webhook / deposit-checkout / send-now / the mailer)
and emails Simon a summary when there's anything to report. Dry-run by default; --send emails.
Runs from the blocked-digest workflow (same daily cron)."""
import sys, html
from db import connect
import mailer
import msg

def _esc(s):
    return html.escape("" if s is None else str(s))

def main():
    c = connect(); cur = c.cursor()
    cur.execute("select ts, source, message, deal_id from error_log "
                "where ts >= now() - interval '24 hours' order by ts desc")
    rows = cur.fetchall()
    # ⚠ c used to be closed here. msg.deliver() needs it at the end of the run; it is
    #   closed at every exit below instead.
    print("errors in last 24h:", len(rows))
    if not rows:
        print("(nothing to report)")
        c.close()
        return

    items = []
    for ts, source, message, deal_id in rows:
        when = ts.strftime("%b %d %H:%M") if hasattr(ts, "strftime") else str(ts)
        link = ('https://crm.thesimonshow.com/?deal=%s' % deal_id) if deal_id else ""
        deal_a = (' &middot; <a href="%s" style="color:#1155cc">open deal</a>' % _esc(link)) if link else ""
        items.append(
            '<tr><td style="padding:6px 10px;border-bottom:1px solid #eee;white-space:nowrap;color:#666">%s</td>'
            '<td style="padding:6px 10px;border-bottom:1px solid #eee;font-weight:600">%s</td>'
            '<td style="padding:6px 10px;border-bottom:1px solid #eee">%s%s</td></tr>'
            % (_esc(when), _esc(source), _esc(message), deal_a))

    body = ('<div style="font-family:sans-serif;font-size:14px;color:#111">'
            '<p><b>%d error(s)</b> were logged in the last 24 hours:</p>'
            '<table style="border-collapse:collapse;font-size:13px">%s</table>'
            '<p style="color:#888;font-size:12px;margin-top:14px">Sources covered: deposit-webhook, '
            'deposit-checkout, send-now, mailer. (SMS escalation for the critical ones waits on the SMS '
            'foundation.)</p></div>') % (len(rows), "".join(items))

    _subj = "%d error(s) in the last 24h" % len(rows)
    if "--send" in sys.argv:
        _got = {}

        def _email():
            _got["r"] = mailer.send_email("simon@thesimonshow.com", _subj, body, owner=True)

        # ⚠ severity alert, but NOT an OUTAGE_KINDS kind: these are logged errors the system
        #   survived, not the mailer being down. The outage kinds are the ones that keep emailing.
        _mid, _sent = msg.deliver(
            c, "errors", _subj, _email,
            summary="logged by the webhooks, the mailer and send-now",
            body_html=body, singleton="errors", severity="alert",
            label="the error digest")
        if _sent and _got.get("r"):
            print("emailed ->", _got["r"].get("routed_to"))
    else:
        print("(dry-run; pass --send)")
        print("  would publish: %s" % _subj)
    c.close()

if __name__ == "__main__":
    main()
