#!/usr/bin/env python3
"""Build the Google Ads offline-conversion upload from booked deals.

WHY THIS EXISTS
    Google Ads only ever saw a form fill, valued at $1. It never saw which of those
    form fills turned into a $5,000 corporate booking, so Smart Bidding has been
    optimising toward leads of wildly different worth as if they were identical.
    Uploading the real booked value is what lets it bid on money instead of volume.

    /!\\ THIS PRODUCES NOTHING UNTIL THE CLICK IDS HAVE ACCRUED. book.html and
        book-party.html only started capturing the gclid on 2026-12-07, and a click
        has to arrive, convert and be booked after that. Expect an empty report for
        weeks. An empty report is the correct answer, not a fault - the script says
        so explicitly rather than printing a bare header.

HOW THE JOIN WORKS, AND WHY THERE IS NO NEW COLUMN
    submit_booking stores the whole form payload verbatim in intake_submissions.raw
    and stamps deal_id on that row. So the click id rides in raw -> 'ad_attr' and
    joins to the deal with no column, no migration and no RLS work.

WHAT TO DO WITH THE OUTPUT
    Google Ads -> Tools -> Data manager (uploads moved out of Goals -> Uploads).
    The conversion action must be an IMPORT action; create it there if it does not
    exist yet, and leave it SECONDARY until it has ~30 conversions, or Smart Bidding
    will chase a signal with almost no history behind it.

    /!\\ THE 90-DAY WALL. Google refuses an offline conversion whose click is older
        than the action's click-through conversion window (90 days maximum). The
        report flags every row that is already past it, because those are silently
        dropped on upload rather than rejected loudly.

    /!\\ gbraid / wbraid clicks (iOS, privacy sandbox) CANNOT go in the same file as
        gclid rows - Google wants a different column and a separate upload. They are
        counted and listed separately rather than quietly mixed in.

Usage
    python offline_conversions.py                  # the report, nothing written
    python offline_conversions.py --csv out.csv    # also write the gclid upload file
    python offline_conversions.py --action "Booked deal"
"""

import argparse
import csv
import datetime
import io
import os
import sys

from db import connect

# Google's own header for a click-id upload. Do not reorder: the importer is positional
# in practice even though it reads the header row.
HEADER = ["Google Click ID", "Conversion Name", "Conversion Time",
          "Conversion Value", "Conversion Currency"]

# The conversion action's click-through window, and the hard ceiling Google allows.
WINDOW_DAYS = 90

# /!\ UTC, DELIBERATELY, AND NOT EASTERN. The first CSV line declares the zone every
#     timestamp in the file is read in, so the declaration and the timestamps have to
#     agree - and psycopg2 hands back stage_changed_at as a UTC-aware datetime (the
#     session timezone is UTC, measured). Declaring Eastern while writing UTC values
#     would shift every conversion 4 or 5 hours, which can push a row outside the
#     window or - worse - make the conversion look EARLIER than its own click, which
#     Google rejects outright. Declaring UTC means no conversion and no DST edge case.
TZ_DECL = "Parameters:TimeZone=UTC"

SQL = """
select d.id,
       c.full_name,
       d.company,
       d.event_type,
       d.stage::text                     as stage,
       d.amount,
       d.stage_changed_at,
       i.created_at                      as clicked_at,
       i.raw -> 'ad_attr' ->> 'gclid'    as gclid,
       i.raw -> 'ad_attr' ->> 'gbraid'   as gbraid,
       i.raw -> 'ad_attr' ->> 'wbraid'   as wbraid,
       i.raw -> 'ad_attr' ->> 'gclid_from' as gclid_from
  from public.intake_submissions i
  join public.deals d on d.id = i.deal_id
  left join public.contacts c on c.id = d.primary_contact_id
 where i.raw ? 'ad_attr'
   and d.stage in ('closed_won', 'refer_won')
   and d.amount is not null
   and d.amount > 0
 order by coalesce(d.stage_changed_at, d.created_at)
"""


def rows_for(recs, action):
    """Split the records into what can be uploaded and what cannot, with reasons."""
    ready, late, braid, noid = [], [], [], []
    for r in recs:
        booked = r["stage_changed_at"]
        clicked = r["clicked_at"]
        gap = None
        if booked and clicked:
            gap = (booked - clicked).days
        if r["gclid"]:
            # Conversion Time must be in the zone declared on line 1, i.e. UTC.
            # astimezone is belt and braces: the session is already UTC, but a future
            # change to it must not silently shift every row by the offset.
            when = (booked.astimezone(datetime.timezone.utc)
                          .strftime("%Y-%m-%d %H:%M:%S")) if booked else ""
            row = [r["gclid"], action, when, "%.2f" % float(r["amount"]), "USD"]
            if gap is not None and gap > WINDOW_DAYS:
                late.append((r, gap, row))
            else:
                ready.append((r, gap, row))
        elif r["gbraid"] or r["wbraid"]:
            braid.append((r, gap))
        else:
            noid.append((r, gap))
    return ready, late, braid, noid


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", help="write the gclid upload file to this path")
    ap.add_argument("--action", default="Booked deal",
                    help="the Google Ads import conversion action name (must match exactly)")
    args = ap.parse_args()

    con = connect()
    cur = con.cursor()
    cur.execute(SQL)
    cols = [d[0] for d in cur.description]
    recs = [dict(zip(cols, row)) for row in cur.fetchall()]
    cur.close()
    con.close()

    ready, late, braid, noid = rows_for(recs, args.action)

    print("Booked deals whose lead carried ad attribution: %d" % len(recs))
    if not recs:
        print("\nNothing yet, and that is expected. The forms only began capturing the")
        print("click id on 2026-12-07, so a click has to arrive, convert and be booked")
        print("after that date before anything can appear here.")
        return 0

    if ready:
        total = sum(float(r["amount"]) for r, _, _ in ready)
        print("\nREADY TO UPLOAD: %d conversion(s), $%s of booked value" % (len(ready), format(total, ",.0f")))
        for r, gap, _ in ready:
            print("  %-22s %-26s $%-9s  %s days from click  (%s)"
                  % ((r["full_name"] or "")[:22], (r["company"] or "-")[:26],
                     format(float(r["amount"]), ",.0f"),
                     "?" if gap is None else gap, r["gclid_from"] or "?"))
    else:
        print("\nREADY TO UPLOAD: none")

    if late:
        print("\nPAST THE %d-DAY WINDOW - Google will DROP these silently: %d" % (WINDOW_DAYS, len(late)))
        for r, gap, _ in late:
            print("  %-22s booked %s days after the click" % ((r["full_name"] or "")[:22], gap))

    if braid:
        print("\ngbraid / wbraid only - these need their own upload with a different")
        print("column, so they are NOT in the CSV: %d" % len(braid))
        for r, _ in braid:
            print("  %-22s %s" % ((r["full_name"] or "")[:22], r["gbraid"] or r["wbraid"]))

    if noid:
        print("\nHad ad_attr but no click id at all (organic, or the cookie was blocked): %d" % len(noid))

    if args.csv and ready:
        with io.open(args.csv, "w", encoding="utf-8", newline="") as fh:
            fh.write(TZ_DECL + "\n")
            w = csv.writer(fh)
            w.writerow(HEADER)
            for _, _, row in ready:
                w.writerow(row)
        print("\nWrote %s (%d row(s)). Upload it in Google Ads -> Tools -> Data manager." % (args.csv, len(ready)))
        print("The conversion action name in the file must match the one in the account")
        print("exactly, including case: \"%s\"" % args.action)
    elif args.csv:
        print("\nNothing ready to upload, so no file was written.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
