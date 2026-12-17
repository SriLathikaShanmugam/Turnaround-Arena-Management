import json, os, secrets, sqlite3
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
import db, rules, features, reports
from rules import Bad
PAGE = Path(__file__).parent.parent / "frontend" / "index.html"
INTS = ("layout_id", "setup", "teardown", "weeks", "attendance")

def rows(c, sql, *a): return [dict(r) for r in c.execute(sql, a)]

def load(c, i):
    r = c.execute("select * from events where id=?", (i,)).fetchone()
    if not r: raise Bad("Event not found", 404)
    d = dict(r)
    if d["status"] == "Approved" and rules.windows(d)[-1][1] < rules.now(): d["status"] = "Completed"
    return {**d, "needs": {n["resource_id"]: n["qty"] for n in c.execute("select * from needs where event_id=?", (i,))}}

def api(c, method, path, body, user):
    p = path.strip("/").split("/")[1:]
    return features.handle(c, method, p, body, user, core, path)

def core(c, method, path, body, user):
    p = path.strip("/").split("/")[1:]
    if method == "GET" and p == ["public"]:
        return rows(c, "select title,start,end,weeks,summary from events where status='Approved' order by start")
    if method == "POST" and p in (["signup"], ["login"]):
        email, pw = str(body["email"]).strip().lower(), str(body["password"])
        if p == ["signup"]:
            if "@" not in email or len(pw) < 8: raise Bad("Enter an email and a password of 8+ characters")
            try: c.execute("insert into users(email,pw,role) values(?,?,'organiser')", (email, db.hash_pw(pw)))
            except sqlite3.IntegrityError: raise Bad("Email already registered", 409)
        u = c.execute("select * from users where email=?", (email,)).fetchone()
        if not u or db.hash_pw(pw, u["pw"].split("$")[0]) != u["pw"]: raise Bad("Wrong email or password", 401)
        token = secrets.token_hex(24)
        c.execute("insert into sessions values(?,?)", (token, u["id"]))
        return {"token": token, "role": u["role"]}
    if not user: raise Bad("Please log in", 401)
    staff = user["role"] in ("ops", "admin")
    if method == "GET" and p == ["meta"]:
        return {"layouts": rows(c, "select l.*,s.name space,s.active from layouts l join spaces s on s.id=space_id"),
                "resources": rows(c, "select * from resources"), "spaces": rows(c, "select * from spaces")}
    if method == "GET" and p == ["events"]:
        ids = rows(c, "select id from events where ? or owner=? order by start", staff, user["id"])
        return [load(c, r["id"]) for r in ids]
    if method == "GET" and p == ["schedule"]:
        data = rows(c, "select e.*,s.name space from events e join layouts l on l.id=layout_id join spaces s on s.id=space_id where status='Approved'")
        return [{"space": e["space"], "title": e["title"] if staff or e["owner"] == user["id"] else "Booked",
                 "setup": e["setup"], "teardown": e["teardown"],
                 "windows": [[a.isoformat(), b.isoformat()] for a, b in rules.windows(e)]} for e in data]
    if method == "GET" and p == ["dashboard"]:
        if not staff: raise Bad("Your role cannot do this", 403)
        return rules.dashboard(c)
    if method == "POST" and p == ["draft"]:
        sentence = str(body["text"])[:300]
        layouts = rows(c, "select l.id,l.name,s.name space from layouts l join spaces s on s.id=space_id")
        if c.in_transaction: c.execute("commit")  # no database lock during the network call
        out = rules.draft(sentence, layouts)
        if not c.in_transaction: c.execute("begin")
        return out
    if method == "GET" and len(p) in (2, 3) and p[0] == "usage":
        if not staff: raise Bad("Your role cannot do this", 403)
        return rules.usage(c, p[1], min(int(p[2]), 31) if len(p) == 3 else 7)
    if method == "POST" and p in (["spaces"], ["layouts"], ["resources"]):
        if user["role"] != "admin": raise Bad("Only an admin can change the setup", 403)
        table = p[0]
        cols = {"spaces": ["name", "open", "close", "active"], "layouts": ["space_id", "name", "capacity"],
                "resources": ["name", "qty", "active"]}[table]
        v = {k: str(body[k]).strip() if k == "name" else int(body[k]) for k in cols}
        if not v["name"]: raise Bad("Name is required")
        if table == "spaces" and not (0 <= v["open"] <= 23 and v["open"] < v["close"] <= v["open"] + 24):
            raise Bad("Check the opening and closing hours")
        if v.get("capacity", 1) < 1 or v.get("qty", 1) < 1 or v.get("active", 1) not in (0, 1):
            raise Bad("Capacity and quantity must be at least 1")
        if table == "layouts" and not c.execute("select 1 from spaces where id=?", (v["space_id"],)).fetchone():
            raise Bad("Space not found", 404)
        if body.get("id"):
            c.execute(f"update {table} set {','.join(k+'=?' for k in cols)} where id=?", (*v.values(), int(body["id"])))
        else:
            c.execute(f"insert into {table}({','.join(cols)}) values({','.join('?'*len(cols))})", tuple(v.values()))
        rules.check_future_bookings(c)  # raising here rolls the change back
        return {"ok": True}
    if method == "POST" and p in (["analytics"], ["report"]):
        if not staff: raise Bad("Your role cannot do this", 403)
        return reports.analytics(c, body) if p == ["analytics"] else {"csv": reports.report(c, body)}
    if method == "POST" and p == ["ics"]:
        return {"ics": reports.ics(c, user, int(body.get("id", 0)))}
    if method == "POST" and p == ["estimate"]:
        return rules.estimate(int(body["attendance"]))
    if method == "POST" and p[:1] == ["events"] and len(p) <= 2:  # create, or edit
        e = {k: int(body[k]) for k in INTS}
        e.update(title=str(body["title"]).strip(), start=str(body["start"]), end=str(body["end"]),
                 needs={int(k): int(v) for k, v in body.get("needs", {}).items()})
        if not e["title"]: raise Bad("Title is required")
        rules.validate(c, e)
        rules.clashes(c, e)  # rejects invalid resource requests
        cols = ["title", "start", "end", *INTS]
        vals = [e[k] for k in cols]
        if len(p) == 2:
            old = load(c, p[1])
            if old["owner"] != user["id"]: raise Bad("Not your event", 403)
            if old["status"] not in ("Draft", "Changes Requested"): raise Bad("This event can no longer be edited", 409)
            i = old["id"]
            c.execute(f"update events set {','.join(k+'=?' for k in cols)} where id=?", (*vals, i))
            c.execute("delete from needs where event_id=?", (i,))
        else:
            i = c.execute(f"insert into events(owner,{','.join(cols)}) values({','.join('?'*(len(cols)+1))})", (user["id"], *vals)).lastrowid
        c.executemany("insert into needs values(?,?,?)", [(i, k, v) for k, v in e["needs"].items()])
        return load(c, i)
    if method == "POST" and p[:1] == ["events"] and len(p) == 3:
        e, act = load(c, p[1]), p[2]
        mine = e["owner"] == user["id"]
        if not (mine or staff): raise Bad("Not your event", 403)
        if act == "check":
            found = rules.clashes(c, e)
            # Preview only: unconfirmed requests can overlap, but they do not reserve.
            potential = [msg for msg in rules.clashes(c, e, user) if msg not in found]
            has_clashes = bool(found or potential)
            return {"clashes": found, "potential_clashes": potential,
                    "slots": rules.next_slots(c, e, viewer=user) if has_clashes else [],
                    "spaces": rules.alternatives(c, e, viewer=user) if has_clashes else []}
        if act == "announce":
            if not staff: raise Bad("Your role cannot do this", 403)
            space = c.execute("select s.name from spaces s join layouts l on s.id=space_id where l.id=?", (e["layout_id"],)).fetchone()[0]
            if c.in_transaction: c.execute("commit")  # never hold a database lock during a network call
            out = rules.announce(e["title"], space, e["start"])
            if not c.in_transaction: c.execute("begin")
            return out
        flow = {"submit": (["Draft", "Changes Requested"], "Submitted", mine),
                "approve": (["Submitted"], "Approved", staff),
                "reject": (["Submitted"], "Rejected", staff),
                "changes": (["Submitted"], "Changes Requested", staff),
                "cancel": (["Draft", "Submitted", "Approved", "Changes Requested"], "Cancelled", mine or staff)}
        if act not in flow: raise Bad("Unknown action", 404)
        before, after, allowed = flow[act]
        if not allowed: raise Bad("Your role cannot do this", 403)
        if e["status"] not in before: raise Bad(f"Cannot {act} a {e['status']} event", 409)
        summary = e["summary"]
        if act == "approve":
            found = rules.clashes(c, e)
            if found: raise Bad("; ".join(found), 409)
            summary = str(body.get("summary", "")).strip()
            if not summary: raise Bad("Approve the public text too")
        c.execute("update events set status=?,summary=?,note=? where id=?", (after, summary, str(body.get("note", "")), e["id"]))
        return load(c, e["id"])
    raise Bad("Not found", 404)

class Handler(BaseHTTPRequestHandler):
    def send(self, code, data, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def handle_any(self):
        if self.command == "GET" and self.path == "/":
            return self.send(200, PAGE.read_bytes(), "text/html")
        c = db.connect()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 100_000: raise Bad("Request too large", 413)
            body = json.loads(self.rfile.read(n) or "{}")
            user = c.execute("select u.* from users u join sessions s on u.id=user_id where token=?", (self.headers.get("Authorization", ""),)).fetchone()
            c.execute("begin immediate" if self.command == "POST" and not self.path.endswith(("/announce", "/draft")) else "begin")  # one writer: no double booking
            out = api(c, self.command, self.path, body, user)
            c.execute("commit")
            code = 200
        except Bad as x: code, out = x.code, {"error": x.msg}
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError): code, out = 400, {"error": "Missing or invalid field"}
        finally: c.close()  # closing rolls back anything uncommitted
        self.send(code, json.dumps(out).encode())
    do_GET = do_POST = handle_any

if __name__ == "__main__":
    db.init()
    port = int(os.getenv("PORT", "8000"))
    print(f"Open http://localhost:{port}")
    ThreadingHTTPServer((os.getenv("HOST", "127.0.0.1"), port), Handler).serve_forever()
