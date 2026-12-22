# -*- coding: utf-8 -*-
"""Daily strip warning: a deal that is still OPEN while its show is <= 4 days away.

Simon, 2026-12-21: "if a deal is not closed and the event date is less than 4 days away, send a
notification warning to the zoho crm extension strip we built - (CLIENT NAME) show on (date) move
to closed lost if not booked. this should happen once a day"

Publishes one public.crm_messages row per qualifying deal, which is what the Zoho strip shows.
Dry-run by default; pass --send to publish.

⚠⚠ IT IS THE SIBLING OF likely_no_nag.py, NOT A REPLACEMENT FOR IT. That script already does
   exactly this for ONE stage - likely_no / "Ball in Their Court" - with the same 4-day window and
   the same "move it to Closed Lost" message, under kind 'likelyno'. So likely_no is EXCLUDED here
   or the strip would carry two lines per deal saying the same thing. If the two are ever merged,
   merge them; do not let both cover one stage.

⚠⚠ THE STAGE FILTER IS BY EXCLUSION, NOT A LIST OF LIVE STAGES, so a stage added to the enum
   later is covered BY EXISTING rather than by somebody remembering to add it here. What is
   excluded is only what the warning would be nonsense for:
     closed_won / refer_won  - already won, "if not booked" does not apply
     booked                  - Booked Pending Paperwork IS booked
     closed_lost             - already there; "move to closed lost" is meaningless
     likely_no               - likely_no_nag.py owns it (above)
     castle_invite_sent      - plus deal_kind='castle': a Magic Castle ticket request is not a
                               booking and has nothing to be moved to Closed Lost

⚠ NO EMAIL AND NO PIE BUBBLE. He asked for the strip, in those words, and the standing direction
  is to minimise self-addressed email. These deals are also already visible on the board (an
  inquiry flashes, and the shield counts it), so the strip is not the only place this shows.

⚠ A deal with NO show_date is skipped: "the event date is less than 4 days away" cannot be true of
  a deal that has no event date. Five of the eleven open deals are in that state today and stay
  quiet, correctly.
"""
import sys
import datetime

from db import connect
import msg
import tz

SEND = "--send" in sys.argv

KIND = "unclosed"
CRM_BASE = "https://crm.thesimonshow.com"       # keep in sync with send_due.py / likely_no_nag.py

# ⚠ <= 4, matching likely_no_nag.py's own window rather than a literal reading of "less than 4".
#   The two nags cover one pipeline, so a deal moving from Inquiry into Ball in Their Court must
#   not change the day the warning starts. Erring one day EARLY is also the safe side for a prompt
#   whose whole purpose is "deal with this before the show".
WINDOW_DAYS = 4

# ⚠⚠ NO LOWER BOUND, DELIBERATELY. A deal still sitting in Inquiry whose show was last week is
#    the single clearest case for "move it to closed lost" - it is why this was asked for. It does
#    mean such a deal nags every day until he acts, which is the point, and likely_no_nag.py has
#    behaved the same way since it shipped. *Measured 2026-12-21: exactly one deal is in that
#    state (Rachel Lebowitz, show 4 days ago), so there is no backlog to flood the strip.*

SKIP_STAGES = ("closed_won", "refer_won", "booked", "closed_lost", "likely_no",
               "castle_invite_sent")

MO = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _d(v):
    if v is None:
        return None
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    return datetime.date.fromisoformat(str(v)[:10])


def show_on(d):
    return "%s %d, %d" % (MO[d.month - 1], d.day, d.year)


def how_soon(n):
    """Plain English for a day delta. The one fact his wording does not carry that makes a daily
    nag actionable - and, unlike the stage, it needs no label table to derive."""
    if n == 0:
        return "TODAY"
    if n == 1:
        return "tomorrow"
    if n > 1:
        return "in %d days" % n
    if n == -1:
        return "yesterday"
    return "%d days ago" % (-n)


def main():
    today = tz.today()                      # Eastern, so a UTC cloud runner matches his own day
    c = connect()
    c.autocommit = True
    cur = c.cursor()

    cur.execute(
        "select d.id, d.show_date, coalesce(ct.full_name, d.deal_name, 'This deal'), d.stage::text "
        "  from deals d "
        "  left join contacts ct on ct.id = d.primary_contact_id "
        " where d.stage::text <> all(%s) "
        "   and coalesce(d.deal_kind, '') <> 'castle' "
        "   and d.show_date is not null "
        "   and d.show_date <= %s "
        " order by d.show_date",
        (list(SKIP_STAGES), today + datetime.timedelta(days=WINDOW_DAYS)))
    rows = cur.fetchall()

    # ⚠⚠ `standing` IS EVERY DEAL THAT QUALIFIES, GUARD OR NO GUARD, and `due` is only the ones
    #    to publish on THIS run. They must not be conflated: reconcile() deletes every singleton of
    #    this kind whose key is not in the set it is given, so reconciling from `due` would DELETE
    #    the warning a few hours after it was published, on the very runs the once-a-day guard had
    #    silenced. likely_no_nag.py carries the same distinction and says so twice.
    standing = []
    for (did, show_date, who, stage) in rows:
        sd = _d(show_date)
        if sd is None:
            continue
        standing.append((str(did), who, sd, (sd - today).days, stage))

    # The once-a-day guard, read from the MESSAGES rather than from cue_state.
    # ⚠⚠ crm_message_put resets created_at on every replace, so created_at IS "when it was last
    #    published" - which makes it the exact guard, with NO write to deals at all. likely_no_nag
    #    stamps cue_state instead and does it with a whole-column rewrite, the shape this project
    #    warns about everywhere else; keeping this nag off deals sidesteps that entirely.
    cur.execute(
        "select singleton_key, (created_at at time zone 'America/New_York')::date "
        "  from public.crm_messages where kind = %s and singleton_key is not null", (KIND,))
    last_pub = {k: v for (k, v) in cur.fetchall()}

    keep, due = [], []
    for (did, who, sd, days, stage) in standing:
        key = "%s:%s" % (KIND, did)
        keep.append(key)
        if last_pub.get(key) == today:
            continue                                   # already warned today
        due.append((did, who, sd, days, stage, key))

    print("%s  -  %d open deal(s) with a show within %d days; %d to warn about %s"
          % (today, len(standing), WINDOW_DAYS, len(due),
             "(SEND)" if SEND else "(dry-run)"))
    for (did, who, sd, days, stage, key) in due:
        title = "%s show on %s" % (who, show_on(sd))
        summary = "%s - move to closed lost if not booked" % how_soon(days)
        print("  -> [%s] %s | %s" % (stage, title, summary))
        if SEND:
            msg.put(c, KIND, title, summary, None, singleton=key,
                    deal_id=did, url="%s/?deal=%s" % (CRM_BASE, did),
                    severity="warn")
    already = len(standing) - len(due)
    if already:
        print("  (%d already warned about today)" % already)

    # Clears the line by itself the moment a deal is closed, booked, or its show moves out of the
    # window - rather than leaving it to be dismissed by hand.
    if SEND:
        msg.reconcile(c, KIND, keep)
    else:
        cur.execute("select count(*) from public.crm_messages "
                    " where kind = %s and singleton_key is not null and not (singleton_key = any(%s))",
                    (KIND, keep))
        print("  (dry-run) %d stale warning(s) would be cleared" % (cur.fetchone()[0] or 0))

    c.close()


if __name__ == "__main__":
    main()
