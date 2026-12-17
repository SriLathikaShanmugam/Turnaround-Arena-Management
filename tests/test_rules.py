import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
import db, app
from rules import Bad

class Rules(unittest.TestCase):
    def setUp(self):
        if os.path.exists(db.DB): os.remove(db.DB)
        db.init(); self.c = db.connect()
        self.org, self.ops = ({"id": i, "role": r} for i, r in ((3, "organiser"), (2, "ops")))
    def tearDown(self): self.c.close()
    def call(self, path, body, user=None): return app.api(self.c, "POST", path, body, user or self.org)
    def make(self, **kw):
        e = dict(title="Match", layout_id=1, attendance=500, start="2027-01-10T18:00", end="2027-01-10T20:00", setup=60, teardown=60, weeks=1, needs={})
        i = self.call("/api/events", {**e, **kw})["id"]
        self.call(f"/api/events/{i}/submit", {})
        return i
    def approve(self, i): return self.call(f"/api/events/{i}/approve", {"summary": "x"}, self.ops)
    def fails(self, code, fn):
        with self.assertRaises(Bad) as x: fn()
        self.assertEqual(x.exception.code, code)
    def test_teardown_blocks_and_cancel_releases(self):
        a = self.make(); self.approve(a)
        b = self.make(start="2027-01-10T21:30", end="2027-01-10T23:00")
        self.fails(409, lambda: self.approve(b))
        self.assertTrue(self.call(f"/api/events/{b}/check", {})["slots"])
        self.call(f"/api/events/{a}/cancel", {}); self.approve(b)
    def test_recurring_clash(self):
        self.approve(self.make(start="2027-01-17T18:00", end="2027-01-17T20:00"))
        b = self.make(weeks=3); self.fails(409, lambda: self.approve(b))
    def test_resources_across_spaces(self):
        self.approve(self.make(needs={1: 150}))
        b = self.make(layout_id=3, needs={1: 100}); self.fails(409, lambda: self.approve(b))
    def test_past_midnight_capacity_roles(self):
        i = self.make(start="2027-01-10T23:00", end="2027-01-11T01:00")
        self.fails(403, lambda: self.call(f"/api/events/{i}/approve", {}))
        self.fails(400, lambda: self.make(attendance=20000))
    def test_alternative_space_and_dashboard(self):
        self.approve(self.make(attendance=100))
        b = self.make(attendance=100)
        self.assertIn("Exhibition Hall (Expo)", self.call(f"/api/events/{b}/check", {})["spaces"])
        self.assertEqual(app.api(self.c, "GET", "/api/dashboard", {}, self.ops)["pending"], 1)

    def test_past_start_rejected(self):
        self.fails(400, lambda: self.make(start="2020-01-01T18:00", end="2020-01-01T20:00"))
    def test_draft_without_key(self):
        os.environ.pop("GROQ_API_KEY", None)
        f = self.call("/api/draft", {"text": "Basketball tomorrow 7pm for 8,000 people"})
        self.assertEqual((f["fields"]["layout_id"], f["fields"]["attendance"]), (2, 8000))
    def test_setup_change_cannot_break_bookings(self):
        self.approve(self.make(needs={1: 150}))
        admin = {"id": 1, "role": "admin"}
        self.fails(409, lambda: self.call("/api/resources", {"id": 1, "name": "Security staff", "qty": 100, "active": 1}, admin))
        self.fails(403, lambda: self.call("/api/resources", {}, self.ops))

    def test_usage_counts_allocation(self):
        self.approve(self.make(needs={1: 150}))
        self.assertEqual(app.api(self.c, "GET", "/api/usage/2027-01-10", {}, self.ops)[0]["days"][0]["peak"], 150)
    def upkeep(self, user=None, **kw):
        body = dict(title="Repair", target="space:1", priority="High", start="2027-01-10T17:00", end="2027-01-10T19:00")
        return self.call("/api/maintenance", {**body, **kw}, user or self.ops)

    def test_maintenance_blocks_booking_until_completed(self):
        m = self.upkeep()["id"]
        i = self.make()
        self.fails(409, lambda: self.approve(i))
        self.call(f"/api/maintenance/{m}", {"status": "Completed"}, self.ops)
        self.approve(i)

    def test_maintenance_respects_approved_bookings_and_roles(self):
        self.approve(self.make())
        self.fails(409, self.upkeep)
        self.fails(403, lambda: self.upkeep(self.org))

    def test_notifications_are_private(self):
        self.approve(self.make())
        get = lambda u: app.api(self.c, "GET", "/api/notifications", {}, u)
        mine = get(self.org)
        self.assertIn("Approved", mine[0]["message"])
        self.call("/api/notifications/read", {"id": mine[0]["id"]}, self.ops)
        self.assertEqual(get(self.org)[0]["read"], 0)

    def test_audit_is_admin_only_and_records_changes(self):
        self.approve(self.make())
        self.fails(403, lambda: app.api(self.c, "GET", "/api/audit", {}, self.ops))
        logs = app.api(self.c, "GET", "/api/audit", {}, {"id": 1, "role": "admin"})
        self.assertEqual([x["action"] for x in logs], ["approve", "submit", "create"])
    def test_analytics_and_safe_csv(self):
        self.approve(self.make(title="=1+1"))
        q = {"from": "2027-01-01", "to": "2027-01-31"}
        self.assertEqual(self.call("/api/analytics", q, self.ops)["kpi"]["Approved"], 1)
        self.assertIn("'=1+1", self.call("/api/report", q, self.ops)["csv"])
        self.fails(403, lambda: self.call("/api/report", q))

    def test_draft_clash_is_warned_without_rescheduling(self):
        body = dict(title="First event", layout_id=1, attendance=100,
                    start="2027-01-10T10:00", end="2027-01-10T12:00",
                    setup=30, teardown=30, weeks=1, needs={})
        a = self.call("/api/events", body)
        # Another seating layout in the SAME space must still overlap.
        b = self.call("/api/events", {**body, "title": "Second event", "layout_id": 2})
        path = f"/api/events/{b['id']}/check"
        result = self.call(path, {})
        self.assertFalse(result["clashes"])  # a draft does not reserve
        self.assertTrue(result["potential_clashes"])
        self.assertIn("Draft", result["potential_clashes"][0])
        self.assertEqual(result["slots"][0], "2027-01-10T13:00")
        saved = app.load(self.c, b["id"])
        self.assertEqual((saved["start"], saved["end"]), (body["start"], body["end"]))
        self.assertEqual((a["start"], a["end"]), (body["start"], body["end"]))
        self.call(f"/api/events/{a['id']}/submit", {})
        self.assertIn("Submitted", self.call(path, {})["potential_clashes"][0])
        self.approve(a["id"])
        result = self.call(path, {})
        self.assertTrue(result["clashes"])
        self.assertFalse(result["potential_clashes"])
        self.call(f"/api/events/{b['id']}/submit", {})
        self.fails(409, lambda: self.approve(b["id"]))

    def test_nonoverlapping_requests_and_self_check(self):
        a = self.make(setup=0, teardown=0)
        b = self.make(layout_id=3, setup=0, teardown=0)
        c = self.make(start="2027-01-10T20:00", end="2027-01-10T22:00", setup=0, teardown=0)
        for i in (a, b, c):
            result = self.call(f"/api/events/{i}/check", {})
            self.assertFalse(result["clashes"])
            self.assertFalse(result["potential_clashes"])

    def test_unconfirmed_shared_resource_and_cancel(self):
        a = self.make(needs={1: 150}, weeks=2)
        b = self.make(layout_id=3, start="2027-01-17T18:30", end="2027-01-17T20:00", needs={1: 100})
        path = f"/api/events/{b}/check"
        self.assertTrue(any("Security staff" in msg for msg in self.call(path, {})["potential_clashes"]))
        self.call(f"/api/events/{a}/cancel", {})
        self.assertFalse(self.call(path, {})["potential_clashes"])

    def test_tentative_requests_respect_visibility(self):
        self.make()
        other_id = self.c.execute("insert into users(email,pw,role) values(?,?,?)",
                                  ("other@demo.com", db.hash_pw("demo1234"), "organiser")).lastrowid
        other = {"id": other_id, "role": "organiser"}
        body = dict(title="Private draft", layout_id=1, attendance=100,
                    start="2027-01-10T18:00", end="2027-01-10T20:00",
                    setup=60, teardown=60, weeks=1, needs={})
        b = self.call("/api/events", body, other)
        path = f"/api/events/{b['id']}/check"
        self.assertFalse(self.call(path, {}, other)["potential_clashes"])
        self.assertTrue(self.call(path, {}, self.ops)["potential_clashes"])

    def test_edit_retains_exact_venue_time(self):
        body = dict(title="Overnight", layout_id=1, attendance=100,
                    start="2027-01-10T23:30", end="2027-01-11T01:00",
                    setup=30, teardown=30, weeks=1, needs={})
        e = self.call("/api/events", body)
        e = self.call(f"/api/events/{e['id']}", {**body, "title": "Renamed"})
        self.assertEqual((e["start"], e["end"]), (body["start"], body["end"]))
        self.assertEqual((app.load(self.c, e["id"])["start"], app.load(self.c, e["id"])["end"]),
                         (body["start"], body["end"]))

    def test_ics_uses_utc_and_checks_owner(self):
        self.approve(self.make(weeks=2))
        text = self.call("/api/ics", {})["ics"]
        self.assertIn("DTSTART:20270110T140000Z", text)
        self.assertIn("COUNT=2", text)
        self.fails(404, lambda: self.call("/api/ics", {}, {"id": 99, "role": "organiser"}))

if __name__ == "__main__": unittest.main()
