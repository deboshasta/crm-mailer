# -*- coding: utf-8 -*-
"""The CRM message area: publish a self-addressed notification to public.crm_messages instead of
emailing it, and decide whether the email still goes too.

Simon, 2026-11-30: "i want to minimize emails to my self, and replace them with messages in the
crm as much as i can. i also want to have just one copy of some of the emails, such as morning
briefing." He then chose, in cards: all four groups move; **message only, EXCEPT outages**;
dismissal by hand.

Schema and the three read functions: build/db/crm_messages.sql.

─── the two rules that matter ────────────────────────────────────────────────────────────────────
⚠⚠ EVERY FUNCTION HERE FAILS OPEN, exactly as pie.py does. put() swallows its own errors and
   returns None, and suppresses_email() returns False on any problem at all - switch off,
   unreadable config, missing table, a raise inside the RPC. A notification that emails when it
   need not have is noise. One that goes nowhere is work Simon never learns about.

⚠⚠⚠ THE CALLER MUST GATE THE SUPPRESSION ON THE PUT HAVING SUCCEEDED. The shape is always:

       mid = msg.put(db, kind, ...)
       if mid and msg.suppresses_email(db, kind):
           print("... published as a CRM message - not emailing")
       else:
           mailer.send_email(...)

   Writing `if msg.suppresses_email(...)` on its own is the one way to produce total silence: a
   failed insert plus a suppressed email is a notification that reached nothing. inquiry_leads.py
   already carries the same gate for its Pie bubble, and its comment says why.
"""

# ⚠⚠ ONE SWITCH FOR THE WHOLE FEATURE, AND IT IS PIE'S. private.config
#    'pie_suppress_approvals' already governs approval holding and the six nags that bubble; a
#    second switch would mean two things to turn off when any of this misbehaves, and a session
#    finding one of them off would not know the other existed. pie.suppress_on() is imported
#    rather than re-read so there is exactly one reader of that row in Python.
try:
    import pie as _pie
except Exception:                                    # pragma: no cover - import-order safety
    _pie = None


# ⚠⚠⚠ THE KINDS THAT KEEP EMAILING AS WELL, AND WHY THIS LIST IS NOT EMPTY.
#    Simon's answer: "Message only, except outages ... heartbeat, backup and workflow failures keep
#    emailing on top of the message, because those are exactly the cases where the CRM or the
#    mailer is the broken thing."
#    That is the whole argument: a CRM message about the mailer being down is delivered BY the
#    thing that is down. These four therefore publish a message AND send their email, every time,
#    regardless of the switch.
#    ⚠ Do not add a kind here to make it "safer". Every other kind is about work, and work that is
#      quietly not nagged about is the failure this feature is meant to remove, not create.
OUTAGE_KINDS = frozenset((
    "infra_heartbeat",   # heartbeat.py - the mailer or a dispatch stopped
    "infra_backup",      # backup.py - the nightly dump failed
    "infra_workflow",    # notify_fail.py - a GitHub Actions job failed
    "infra_integrity",   # sending_flag_check.py - a stored _sending flag is hiding an approval
))


def _cur(db):
    """Accept a CONNECTION or a CURSOR, the way pie.py and join.py do.

    ⚠ These scripts disagree about autocommit - likely_no_nag sets it, vip_missing does not - so a
      helper that assumed either would silently write nothing in some of them.
    """
    return (db.cursor(), db) if hasattr(db, "cursor") else (db, None)


def _commit(conn):
    try:
        if conn is not None and not getattr(conn, "autocommit", False):
            conn.commit()
    except Exception as e:
        print("msg: commit failed:", e)


def put(db, kind, title, summary=None, body_html=None, singleton=None,
        deal_id=None, url=None, severity="info", refresh=True):
    """Create or replace a CRM message. Returns its id, or None if anything went wrong.

    singleton: pass a stable key to make this kind hold only ONE message - the new one replaces
               the old and arrives UNREAD. That is the morning-briefing behaviour Simon asked for.
               Leave it None and messages accumulate.

    refresh:   whether re-publishing the same singleton should REPLACE the row (the default, and
               what a daily briefing wants) or leave an existing one completely alone.

    ⚠⚠ refresh=False IS FOR A STANDING CONDITION THAT NAGS EVERY DAY. crm_message_put clears
       read_at on a replace, so a daily publish of the same singleton makes the line go bold again
       every morning. Simon ruled that out for GCal!: "One item until confirmed ... It does not
       come back unread each morning, and you cannot accidentally dismiss it away for good." With
       refresh=False the first publish creates it and every later one is a no-op, so a message he
       has read stays read and one he has dismissed stays dismissed.
    ⚠ It returns the EXISTING id in that case, not None, because the caller's gate is
      `if mid and suppresses_email(...)` - answering None would make it email instead.

    ⚠ body_html may be None, and then the one-line row IS the whole message: the strip renders it
      with no click target. A nag like "proposal not sent yet" needs no document.
    """
    cur, conn = _cur(db)
    try:
        if singleton and not refresh:
            cur.execute("select id from public.crm_messages where singleton_key = %s", (singleton,))
            _row = cur.fetchone()
            if _row and _row[0]:
                print("msg: %s already standing (singleton %s) - left as it is" % (kind, singleton))
                return _row[0]
        cur.execute(
            "select public.crm_message_put(%s,%s,%s,%s,%s,%s,%s,%s)",
            (kind, title, summary, body_html, singleton, deal_id, url, severity))
        row = cur.fetchone()
        _commit(conn)
        mid = row[0] if row else None
        if mid:
            print("msg: published %s%s" % (kind, " (singleton %s)" % singleton if singleton else ""))
        return mid
    except Exception as e:
        # Loud, because the caller is about to decide whether to email on the strength of this.
        print("msg: put failed for %s - the email will go instead:" % kind, e)
        try:
            if conn is not None:
                conn.rollback()
        except Exception:
            pass
        return None


def suppresses_email(db, kind):
    """Should the email be SKIPPED for this kind? False on any doubt whatsoever.

    ⚠⚠ An OUTAGE_KINDS kind always answers False, switch or no switch - see the list above.
    """
    if kind in OUTAGE_KINDS:
        return False
    cur, _ = _cur(db)
    try:
        if _pie is not None:
            return bool(_pie.suppress_on(cur))
        # pie.py unimportable for some reason: read the row ourselves rather than guessing, and
        # still fail towards emailing.
        cur.execute("select value from private.config where key='pie_suppress_approvals'")
        row = cur.fetchone()
        return bool(row and str(row[0]).strip().lower() in ("on", "true", "1", "yes"))
    except Exception as e:
        print("msg: could not read the suppression switch - emailing:", e)
        return False


def deliver(db, kind, title, send, summary=None, body_html=None, singleton=None,
            deal_id=None, url=None, severity="info", label=None, refresh=True):
    """put() + the gate + the email, in the one shape every caller wants.

    `send` is a zero-argument callable that actually sends the email. It is called unless the
    message was published AND this kind is suppressed.

    Returns (message_id_or_None, emailed_bool) so a dry run can report both halves.

    ⚠ The gate is `mid and suppresses_email(...)`, which is the rule the module docstring exists
      to state. Using this helper is how a caller gets it right without restating it.
    """
    mid = put(db, kind, title, summary=summary, body_html=body_html, singleton=singleton,
              deal_id=deal_id, url=url, severity=severity, refresh=refresh)
    name = label or kind
    if mid and suppresses_email(db, kind):
        print("msg: %s is a CRM message now - not emailing it" % name)
        return mid, False
    if mid and kind in OUTAGE_KINDS:
        print("msg: %s published as a CRM message AND emailed (outage kind)" % name)
    elif not mid:
        print("msg: %s could not be published - emailing instead" % name)
    try:
        send()
    except Exception as e:
        # Mirrors _safe_send's contract: a send failure is recorded, never raised, so one bad
        # notification cannot take down the rest of a sweep.
        print("msg: %s email failed:" % name, e)
        return mid, False
    return mid, True


def reconcile(db, kind, keep):
    """Drop every SINGLETON message of this kind whose key is not in `keep`. Returns how many went.

    This is pie.publish()'s reconcile half, for the message area: it is what makes a standing
    condition disappear by itself once it stops being true. GCal! uses it, so the line for a
    booking vanishes the moment Simon confirms the calendar entry rather than waiting to be
    dismissed by hand.

    ⚠⚠ AN EMPTY `keep` DELETES EVERY SINGLETON OF THE KIND, and that is correct, not a bug:
       it means nothing qualifies any more. It is also the normal state most days - today there
       are no bookings missing a calendar entry at all.
    ⚠⚠ IT ONLY EVER TOUCHES ROWS WITH A SINGLETON KEY. An event-shaped message of the same
       kind (no key, one per occurrence, dismissed by hand) must never be swept away by a
       reconcile it has nothing to do with.
    ⚠ Fails open like everything else here: on any error it reports 0 and deletes nothing, so
      the worst case is a stale line Simon can dismiss, never a lost one.
    """
    cur, conn = _cur(db)
    try:
        cur.execute(
            "delete from public.crm_messages "
            " where kind = %s and singleton_key is not null "
            "   and not (singleton_key = any(%s))",
            (kind, list(keep or [])))
        n = cur.rowcount or 0
        _commit(conn)
        if n:
            print("msg: reconciled %s - %d stale message(s) dropped" % (kind, n))
        return n
    except Exception as e:
        print("msg: reconcile of %s failed (leaving them):" % kind, e)
        try:
            if conn is not None:
                conn.rollback()
        except Exception:
            pass
        return 0
