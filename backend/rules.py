"""Booking rules. All times are venue local (UTC+4, no daylight saving)."""
import json, os, re, urllib.request
from datetime import datetime, timezone, timedelta as td
from math import ceil

class Bad(Exception):
    def __init__(self, msg, code=400): self.msg, self.code = msg, code

def windows(e):
    """Blocked (from, to) for each weekly date, including setup and teardown."""
    s, f = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
    return [(s + td(weeks=i, minutes=-e["setup"]), f + td(weeks=i, minutes=e["teardown"])) for i in range(e["weeks"])]

def now(): return datetime.now(timezone.utc).replace(tzinfo=None) + td(hours=4)

def overlap(a, b): return a[0] < b[1] and b[0] < a[1]

def validate(c, e):
    try: s, f = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
    except ValueError: raise Bad("Invalid date or time")
    if s.tzinfo or f.tzinfo: raise Bad("Send venue local time without a zone")
    if not s < f <= s + td(hours=24): raise Bad("End must be after start, within 24 hours")
    if not 1 <= e["weeks"] <= 12 or min(e["setup"], e["teardown"]) < 0 or max(e["setup"], e["teardown"]) > 1440:
        raise Bad("Weeks must be 1-12; setup and teardown 0-1440 minutes")
    if s < now(): raise Bad("Start time is in the past")
    lay = c.execute("select l.*,s.open,s.close from layouts l join spaces s on s.id=space_id where l.id=?", (e["layout_id"],)).fetchone()
    if not lay: raise Bad("Unknown layout", 404)
    if not 0 < e["attendance"] <= lay["capacity"]: raise Bad(f"Attendance must be 1 to {lay['capacity']}")
    day = s.replace(hour=0, minute=0, second=0)
    # the previous day covers opening hours that run past midnight
    if not any(d + td(hours=lay["open"]) <= s and f <= d + td(hours=lay["close"]) for d in (day, day - td(days=1))):
        raise Bad("Outside the space's opening hours")

def clashes(c, e, viewer=None):
    """Approved events reserve space. For a preview, also check visible requests."""
    space = lambda i: c.execute("select space_id from layouts where id=?", (i,)).fetchone()[0]
    if viewer is None:
        others = [dict(r) for r in c.execute("select * from events where status='Approved' and id!=?", (e.get("id", 0),))]
    else:
        # Staff can see all requests; organisers can see only their own unconfirmed ones.
        others = [dict(r) for r in c.execute(
            """select * from events where id!=? and (status='Approved' or
               (status in ('Draft','Submitted','Changes Requested') and (? or owner=?)))""",
            (e.get("id", 0), viewer["role"] in ("admin", "ops"), viewer["id"]))]
    mine, found = windows(e), []
    if not c.execute("select active from spaces where id=?", (space(e["layout_id"]),)).fetchone()[0]:
        found.append("This space is inactive")
    for o in others:
        if space(o["layout_id"]) == space(e["layout_id"]):
            label = "Space already booked" if o["status"] == "Approved" else f"Space requested ({o['status']})"
            found += [f"{label} from {b[0]:%d %b %H:%M} to {b[1]:%d %b %H:%M}"
                      for b in windows(o) if any(overlap(a, b) for a in mine)]
    for m in c.execute("select * from maintenance where status in ('Scheduled','In Progress')").fetchall():
        period = (datetime.fromisoformat(m["start"]), datetime.fromisoformat(m["end"]))
        used = m["space_id"] == space(e["layout_id"]) or (m["resource_id"] and e["needs"].get(m["resource_id"], 0) > 0)
        if used and any(overlap(w, period) for w in mine):
            found.append(f"Under maintenance: {m['title']} until {period[1]:%d %b %H:%M}")
    for rid, qty in e["needs"].items():
        r = c.execute("select * from resources where id=?", (rid,)).fetchone()
        if not r or qty < 0: raise Bad("Invalid resource request")
        if qty and not r["active"]: found.append(f"{r['name']} is inactive")
        used = [(w, n["qty"]) for o in others for n in c.execute("select qty from needs where event_id=? and resource_id=?", (o["id"], rid)) for w in windows(o)]
        for a in mine:
            points = [a[0]] + [w[0] for w, _ in used if a[0] < w[0] < a[1]]
            peak = max(sum(q for w, q in used if w[0] <= p < w[1]) for p in points)
            if peak + qty > r["qty"]:
                found.append(f"{r['name']}: need {qty}, only {r['qty']-peak} free on {a[0]:%d %b}")
    return found

def next_slots(c, e, limit=3, viewer=None):
    s, f = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
    out = []
    for i in range(1, 673):  # 30-minute steps, 14 days
        shift = td(minutes=30 * i)
        t = {**e, "start": (s+shift).isoformat(timespec="minutes"), "end": (f+shift).isoformat(timespec="minutes")}
        try: validate(c, t)
        except Bad: continue
        if not clashes(c, t, viewer):
            out.append(t["start"])
            if len(out) == limit: break
    return out

def estimate(attendance):
    """Rule-of-thumb suggestion, keyed by resource id. A person can change it."""
    return {1: ceil(attendance/150), 2: ceil(attendance/400), 3: ceil(attendance/1000), 4: 2 if attendance > 1000 else 1}

def alternatives(c, e, viewer=None):
    """Other spaces that fit the crowd and are free on every date."""
    mine = c.execute("select space_id from layouts where id=?", (e["layout_id"],)).fetchone()[0]
    out = []
    for l in c.execute("select l.id,l.name,s.name space from layouts l join spaces s on s.id=space_id where space_id!=? and capacity>=?", (mine, e["attendance"])).fetchall():
        t = {**e, "layout_id": l["id"]}
        try: validate(c, t)
        except Bad: continue
        if not clashes(c, t, viewer): out.append(f"{l['space']} ({l['name']})")
    return out

def dashboard(c):
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    ev = [dict(r) for r in c.execute("select e.*,l.space_id from events e join layouts l on l.id=layout_id where status='Approved'")]
    spaces, load = [], []
    for s in c.execute("select * from spaces").fetchall():
        hours = sum(max(0, (min(b, start+td(days=30)) - max(a, start)).total_seconds())/3600
                    for e in ev if e["space_id"] == s["id"] for a, b in windows(e))
        spaces.append({"name": s["name"], "percent": round(100*hours/(30*(s["close"]-s["open"])))})
    for res in c.execute("select * from resources").fetchall():
        used = [(w, n[0]) for e in ev for n in c.execute("select qty from needs where event_id=? and resource_id=?", (e["id"], res["id"])) for w in windows(e)]
        days = []
        for i in range(14):
            a, b = start+td(days=i), start+td(days=i+1)
            points = [a] + [w[0] for w, _ in used if a < w[0] < b]
            days.append(round(100*max(sum(q for w, q in used if w[0] <= p < w[1]) for p in points)/res["qty"]))
        load.append({"name": res["name"], "days": days})
    pending = c.execute("select count(*) from events where status='Submitted'").fetchone()[0]
    upcoming = sum(any(b > now() for _, b in windows(e)) for e in ev)
    return {"pending": pending, "upcoming": upcoming, "spaces": spaces, "load": load}

def ask_ai(prompt):
    """Groq free tier. Returns None without a key or on any failure."""
    key = os.getenv("GROQ_API_KEY")
    if not key: return None
    body = {"model": os.getenv("AI_MODEL", "openai/gpt-oss-20b"), "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", json.dumps(body).encode(),
          {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "turnaround/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return json.load(res)["choices"][0]["message"]["content"].strip() or None
    except Exception: return None

def announce(title, space, start):
    text = f"Join us for {title} at the {space} on {datetime.fromisoformat(start):%A %d %B at %H:%M} (venue time)."
    out = ask_ai("Write a lively two sentence event announcement. Add no new facts. Facts: " + text)
    return {"text": out or text, "source": "AI" if out else "template"}

def draft(sentence, layouts):
    """Turn a sentence into form fields. The person reviews them before saving."""
    out = ask_ai(f"Now is {now():%A %Y-%m-%d %H:%M}. Layouts: {layouts}. Request: {sentence!r}. "
                 "Reply with only JSON with keys title, layout_id, attendance, start, end (YYYY-MM-DDTHH:MM). Omit unknown keys.")
    try:
        d = json.loads(out[out.index("{"):out.rindex("}")+1])
        keys = ("title", "layout_id", "attendance", "start", "end")
        return {"fields": {k: d[k] for k in keys if k in d}, "source": "AI"}
    except (AttributeError, ValueError, TypeError): pass
    s, f = sentence.lower(), {"title": sentence[:60]}
    for l in layouts:
        if l["name"].lower() in s: f["layout_id"] = l["id"]
    n = re.search(r"(\d+)\s*(people|guests|fans|seats)", s.replace(",", ""))
    if n: f["attendance"] = int(n[1])
    h = re.search(r"\b(1[0-2]|[1-9])(?::([0-5]\d))?\s*(am|pm)\b", s)
    day = next((i for i, w in enumerate("monday tuesday wednesday thursday friday saturday sunday".split()) if w in s), None)
    if h and (day is not None or "tomorrow" in s):
        ahead = 1 if day is None else (day - now().weekday()) % 7 or 7
        a = (now() + td(days=ahead)).replace(hour=int(h[1]) % 12 + (12 if h[3] == "pm" else 0), minute=int(h[2] or 0))
        f["start"], f["end"] = a.isoformat(timespec="minutes"), (a + td(hours=2)).isoformat(timespec="minutes")
    return {"fields": f, "source": "basic reader"}

def check_future_bookings(c):
    """After a setup change, every future approved booking must still be valid."""
    for row in c.execute("select * from events where status='Approved'").fetchall():
        e = dict(row)
        if windows(e)[-1][1] < now(): continue
        e["needs"] = dict(c.execute("select resource_id,qty from needs where event_id=?", (e["id"],)).fetchall())
        l = c.execute("select l.capacity,s.open,s.close from layouts l join spaces s on s.id=space_id where l.id=?", (e["layout_id"],)).fetchone()
        s, f = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
        day = s.replace(hour=0, minute=0)
        open_ok = any(x + td(hours=l["open"]) <= s and f <= x + td(hours=l["close"]) for x in (day, day - td(days=1)))
        if e["attendance"] > l["capacity"] or not open_ok or clashes(c, e):
            raise Bad(f"Change blocked: it would break the booking '{e['title']}'", 409)

def usage(c, first, span=7):
    """Seven days of allocation for each resource, from approved bookings."""
    start = datetime.fromisoformat(first)
    ev = [dict(x) for x in c.execute("select * from events where status='Approved'")]
    out = []
    for res in c.execute("select * from resources").fetchall():
        used = [(w, n[0], e["title"]) for e in ev for n in c.execute("select qty from needs where event_id=? and resource_id=?", (e["id"], res["id"])) if n[0] for w in windows(e)]
        days = []
        for i in range(span):
            a, b = start + td(days=i), start + td(days=i+1)
            today = [u for u in used if overlap(u[0], (a, b))]
            points = [a] + [w[0] for w, _, _ in today if w[0] > a]
            peak = max(sum(q for w, q, _ in today if w[0] <= p < w[1]) for p in points)
            days.append({"date": a.date().isoformat(), "peak": peak,
                         "items": [f"{t}: {q}, {w[0]:%d %b %H:%M} to {w[1]:%d %b %H:%M}" for w, q, t in today]})
        out.append({"name": res["name"], "qty": res["qty"], "days": days})
    return out
