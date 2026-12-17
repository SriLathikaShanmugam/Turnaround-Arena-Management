"""Maintenance, notifications and audit log, layered around the core API."""
import json
from datetime import datetime, timedelta as td
import rules
from rules import Bad

def rows(c, sql, *a): return [dict(r) for r in c.execute(sql, a)]
def stamp(): return rules.now().isoformat(sep=" ", timespec="seconds")

def notify(c, users, category, message):
    for u in set(users):
        c.execute("insert into notifications(user_id,category,message,created) values(?,?,?,?)", (u, category, message, stamp()))

def staff_ids(c): return [r["id"] for r in rows(c, "select id from users where role in ('admin','ops')")]

def log(c, user, action, entity, before, after):
    c.execute("insert into audit(user_id,action,entity,before,after,at) values(?,?,?,?,?,?)",
              (user["id"], action, entity, json.dumps(before), json.dumps(after), stamp()))

def row(c, table, i):  # table names come only from fixed lists, never from free text
    found = rows(c, f"select * from {table} where id=?", i)
    return found[0] if found else None

def schedule_maintenance(c, body, user):
    title, priority = str(body["title"]).strip(), str(body["priority"])
    kind, target = str(body["target"]).split(":")
    if kind not in ("space", "resource") or priority not in ("Low", "Medium", "High") or not title:
        raise Bad("Check the title, priority and venue or resource")
    item = row(c, "spaces" if kind == "space" else "resources", int(target))
    if not item: raise Bad("Venue or resource not found", 404)
    s, f = datetime.fromisoformat(body["start"]), datetime.fromisoformat(body["end"])
    if s.tzinfo or f.tzinfo or not s < f or f < rules.now(): raise Bad("End must be after start and in the future")
    hit, pending, free = [], [], s
    for e in rows(c, "select e.*,l.space_id from events e join layouts l on l.id=layout_id where status in ('Approved','Submitted','Draft','Changes Requested')"):
        uses = e["space_id"] == item["id"] if kind == "space" else c.execute("select 1 from needs where event_id=? and resource_id=? and qty>0", (e["id"], item["id"])).fetchone()
        if not uses: continue
        for w in rules.windows(e):
            if rules.overlap(w, (s, f)):
                if e["status"] == "Approved": hit.append(e["title"]); free = max(free, w[1])
                else: pending.append(e)
    if hit: raise Bad(f"Clashes with approved booking(s): {', '.join(sorted(set(hit)))}. Try starting from {free:%d %b %H:%M} or later (check that time too).", 409)
    i = c.execute(f"insert into maintenance({kind}_id,title,description,start,end,priority,created_by) values(?,?,?,?,?,?,?)",
                  (item["id"], title, str(body.get("description", "")), body["start"], body["end"], priority, user["id"])).lastrowid
    for e in pending:
        notify(c, [e["owner"]], "Maintenance", f"Maintenance '{title}' affects your request '{e['title']}'. Check clashes.")
    log(c, user, "create", f"maintenance {i}", None, row(c, "maintenance", i))
    return {"id": i}

def handle(c, method, p, body, user, core, path):
    if p[:1] in (["notifications"], ["maintenance"], ["audit"]):
        if not user: raise Bad("Please log in", 401)
        if p[0] == "notifications":  # always limited to the signed-in user
            if method == "GET": return rows(c, "select * from notifications where user_id=? order by id desc limit 50", user["id"])
            c.execute("update notifications set read=1 where user_id=? and (?=0 or id=?)", (user["id"], *[int(body.get("id", 0))]*2))
            return {"ok": True}
        if p == ["audit"]:
            if user["role"] != "admin": raise Bad("Only an admin can view the audit log", 403)
            return rows(c, "select a.*,u.email from audit a join users u on u.id=user_id order by a.id desc limit 500")
        if user["role"] not in ("admin", "ops"): raise Bad("Your role cannot do this", 403)
        if method == "GET":
            return rows(c, "select m.*,coalesce(s.name,r.name) target from maintenance m left join spaces s on s.id=space_id left join resources r on r.id=resource_id order by start desc")
        if len(p) == 1: return schedule_maintenance(c, body, user)
        old = row(c, "maintenance", int(p[1]))
        allowed = {"Scheduled": ("In Progress", "Completed", "Cancelled"), "In Progress": ("Completed", "Cancelled")}
        if not old: raise Bad("Maintenance not found", 404)
        if body["status"] not in allowed.get(old["status"], ()): raise Bad("That status change is not allowed", 409)
        c.execute("update maintenance set status=? where id=?", (body["status"], old["id"]))
        log(c, user, body["status"].lower(), f"maintenance {old['id']}", old, row(c, "maintenance", old["id"]))
        return {"ok": True}

    table = p[0] if p else ""
    tracked = method == "POST" and table in ("events", "spaces", "layouts", "resources") and p[-1] not in ("check", "announce")
    key = p[1] if table == "events" and len(p) > 1 else body.get("id") if tracked else None
    before = row(c, table, key) if tracked and key else None
    out = core(c, method, path, body, user)
    if method == "GET" and p == ["schedule"]:  # show maintenance in the event calendar
        for m in rows(c, "select m.*,coalesce(s.name,r.name) target from maintenance m left join spaces s on s.id=space_id left join resources r on r.id=resource_id where status in ('Scheduled','In Progress')"):
            out.append({"space": m["target"], "title": "Maintenance: " + m["title"], "setup": 0, "teardown": 0, "windows": [[m["start"], m["end"]]]})
    if tracked:
        key = key or (out["id"] if table == "events" else c.execute("select last_insert_rowid()").fetchone()[0])
        after = row(c, table, key)
        action = p[2] if len(p) == 3 else "edit" if before else "create"
        log(c, user, action, f"{table} {key}", before, after)
        if table == "events":
            moved = action == "edit" and before["start"] != after["start"]
            if action == "submit" or moved: notify(c, staff_ids(c), "Booking", f"{'Rescheduled' if moved else 'New request'}: {after['title']}")
            if action in ("approve", "reject", "changes", "cancel") or moved:
                notify(c, [after["owner"]], "Booking", f"{after['title']}: {'rescheduled' if moved else after['status']}")
    return out
