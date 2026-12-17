"""Analytics, CSV report and calendar (.ics) export. Staff see all; .ics also allows owners."""
import csv, io
from datetime import datetime, date, timedelta as td
import rules
from rules import Bad

def select(c, q):
    """Events with at least one date inside the range, plus the venue and status filters."""
    a = datetime.combine(date.fromisoformat(q["from"]), datetime.min.time())
    b = datetime.combine(date.fromisoformat(q["to"]), datetime.min.time()) + td(days=1)
    if not a < b <= a + td(days=731): raise Bad("Choose a valid date range of up to two years")
    out = []
    for r in c.execute("select e.*,s.name venue,s.id space_id from events e join layouts l on l.id=layout_id join spaces s on s.id=space_id order by start").fetchall():
        e = dict(r)
        e["hits"] = [w for w in rules.windows(e) if rules.overlap(w, (a, b))]
        if e["hits"] and q.get("space") in ("", None, str(e["space_id"])) and q.get("status") in ("", None, e["status"]):
            out.append(e)
    return out, a, b

def count(values):
    out = {}
    for v in values: out[v] = out.get(v, 0) + 1
    return out

def analytics(c, q):
    ev, a, b = select(c, q)
    days = (b - a).days
    ok = [e for e in ev if e["status"] == "Approved"]
    hours = lambda w: (min(w[1], b) - max(w[0], a)).total_seconds() / 3600
    status = count(e["status"] for e in ev)
    decided = len(ok) + status.get("Rejected", 0)
    spaces = [s for s in c.execute("select * from spaces").fetchall() if q.get("space") in ("", None, str(s["id"]))]
    open_hours = sum(s["close"] - s["open"] for s in spaces) * days
    used = stock = 0
    for res in c.execute("select * from resources where active=1").fetchall():
        stock += 24 * days  # each resource counts equally, whatever its unit
        for e in ok:
            n = c.execute("select coalesce(sum(qty),0) from needs where event_id=? and resource_id=?", (e["id"], res["id"])).fetchone()[0]
            used += sum(hours(w) for w in e["hits"]) * n / res["qty"]
    pct = lambda x, y: round(100 * x / y, 1) if y else 0
    return {"kpi": {"Events": len(ev), "Approved": len(ok), "Pending": status.get("Submitted", 0),
                    "Approval rate %": pct(len(ok), decided),
                    "Venue use %": pct(sum(hours(w) for e in ok for w in e["hits"]), open_hours),
                    "Resource use %": pct(used, stock),
                    "Expected attendees": sum(e["attendance"] * len(e["hits"]) for e in ok),
                    "Active maintenance": c.execute("select count(*) from maintenance where status in ('Scheduled','In Progress')").fetchone()[0]},
            "status": status, "venues": count(e["venue"] for e in ev),
            "months": dict(sorted(count(f"{max(w[0], a):%Y-%m}" for e in ev for w in e["hits"]).items())),
            "hours": count(int(e["start"][11:13]) for e in ev)}

def safe(v):  # stop spreadsheet programs running user text as a formula
    s = str(v)
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@")) else s

def report(c, q):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Booking ID", "Title", "Venue", "Start", "End", "Weeks", "Attendance", "Status"])
    for e in select(c, q)[0]:
        w.writerow([safe(x) for x in (f"TA-{e['id']:05}", e["title"], e["venue"], e["start"], e["end"], e["weeks"], e["attendance"], e["status"])])
    return out.getvalue()

def ics(c, user, event_id):
    rows = c.execute("select e.*,s.name venue from events e join layouts l on l.id=layout_id join spaces s on s.id=space_id where status='Approved' and (? or owner=?) and (?=0 or e.id=?)",
                     (user["role"] in ("admin", "ops"), user["id"], event_id, event_id)).fetchall()
    if not rows: raise Bad("No approved event you can export", 404)
    esc = lambda s: s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")
    utc = lambda s: f"{datetime.fromisoformat(s) - td(hours=4):%Y%m%dT%H%M%SZ}"  # venue is UTC+4
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Turnaround//EN"]
    for e in rows:
        lines += ["BEGIN:VEVENT", f"UID:event-{e['id']}@turnaround", f"DTSTAMP:{utc(rules.now().isoformat())}",
                  f"DTSTART:{utc(e['start'])}", f"DTEND:{utc(e['end'])}", f"SUMMARY:{esc(e['title'])}",
                  f"LOCATION:{esc(e['venue'])}", f"DESCRIPTION:{esc(e['summary'])}"]
        if e["weeks"] > 1: lines.append(f"RRULE:FREQ=WEEKLY;COUNT={e['weeks']}")
        lines.append("END:VEVENT")
    return "\r\n".join(lines + ["END:VCALENDAR"]) + "\r\n"
