"""Checks for offline_conversions.rows_for.

A live run against the database reports zero and will for weeks, so it exercises
none of the row logic - this is what actually tests it. Run it from build/mailer:
    python test_offline_conversions.py
db is stubbed, so it needs no credentials and opens no connection.
"""
import datetime, importlib.util, io, os, sys, types

# Stub db so importing the module does not open a connection.
stub = types.ModuleType("db")
stub.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("must not connect"))
sys.modules["db"] = stub

P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "offline_conversions.py")
spec = importlib.util.spec_from_file_location("oc", P)
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)

TZ = datetime.timezone(datetime.timedelta(hours=-5))
def rec(**kw):
    base = dict(id="x", full_name="ZZTEST Person", company="ZZTEST Co", event_type="corporate",
                stage="closed_won", amount=3500, stage_changed_at=None, clicked_at=None,
                gclid=None, gbraid=None, wbraid=None, gclid_from=None)
    base.update(kw)
    return base

clicked = datetime.datetime(2026, 12, 10, 9, 0, 0, tzinfo=TZ)
soon    = datetime.datetime(2026, 12, 20, 14, 30, 0, tzinfo=TZ)        # 10 days
day89   = clicked + datetime.timedelta(days=89)
day91   = clicked + datetime.timedelta(days=91)

fails = 0
def ck(label, cond, extra=""):
    global fails
    if cond: print("  ok   " + label)
    else: fails += 1; print("  FAIL " + label + ("  " + str(extra) if extra else ""))

recs = [
    rec(gclid="EAIaGOOD", gclid_from="cookie", clicked_at=clicked, stage_changed_at=soon, amount=5000),
    rec(gclid="EAIaEDGE", clicked_at=clicked, stage_changed_at=day89, amount=3500),   # just inside
    rec(gclid="EAIaLATE", clicked_at=clicked, stage_changed_at=day91, amount=2500),   # just outside
    rec(gclid=None, gbraid="0AAAA", clicked_at=clicked, stage_changed_at=soon),
    rec(gclid=None, wbraid="CjkKC", clicked_at=clicked, stage_changed_at=soon),
    rec(gclid=None, clicked_at=clicked, stage_changed_at=soon),                        # organic
    rec(gclid="EAIaNODATE", clicked_at=None, stage_changed_at=None, amount=1200),      # no dates
]
ready, late, braid, noid = oc.rows_for(recs, "Booked deal")

ck("3 ready (incl. the day-89 edge and the dateless one)", len(ready) == 3, len(ready))
ck("1 past the window", len(late) == 1 and late[0][2][0] == "EAIaLATE", [len(late)])
ck("2 braid-only", len(braid) == 2, len(braid))
ck("1 with no click id", len(noid) == 1, len(noid))

ck("day 89 is inside the window", any(r[2][0] == "EAIaEDGE" for r in ready))
ck("day 91 is outside the window", any(r[2][0] == "EAIaLATE" for r in late))

row = [r[2] for r in ready if r[2][0] == "EAIaGOOD"][0]
ck("row has 5 columns matching the header", len(row) == len(oc.HEADER), row)
ck("conversion name is used verbatim", row[1] == "Booked deal", row[1])
ck("Eastern-aware input is converted to UTC for the file",
   row[2] == "2026-12-20 19:30:00", row[2])
ck("value is 2dp, unformatted", row[3] == "5000.00", row[3])
ck("currency USD", row[4] == "USD", row[4])
ck("a dateless deal yields an empty time rather than crashing",
   [r[2][2] for r in ready if r[2][0] == "EAIaNODATE"][0] == "", "")
ck("timezone declaration is UTC", oc.TZ_DECL.endswith("=UTC"), oc.TZ_DECL)
ck("window is Google's 90-day maximum", oc.WINDOW_DAYS == 90, oc.WINDOW_DAYS)

# vacuity: a record set with nothing uploadable must produce an empty ready list
r2 = oc.rows_for([rec(gclid=None, clicked_at=clicked, stage_changed_at=soon)], "Booked deal")
ck("vacuity - no click ids means nothing ready", r2[0] == [], r2[0])

print(("\nFAILED: %d" % fails) if fails else "\nall checks passed")
sys.exit(1 if fails else 0)
