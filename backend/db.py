import os, sqlite3, hashlib, secrets
DB = os.getenv("DB_PATH", "arena.db")
SCHEMA = """
create table if not exists users(id integer primary key, email text unique, pw text, role text);
create table if not exists sessions(token text primary key, user_id int references users);
create table if not exists spaces(id integer primary key, name text, open int, close int);
create table if not exists layouts(id integer primary key, space_id int references spaces, name text, capacity int);
create table if not exists resources(id integer primary key, name text, qty int);
create table if not exists events(id integer primary key, owner int references users, title text,
 layout_id int references layouts, start text, end text, setup int, teardown int, weeks int,
 attendance int, status text default 'Draft', note text default '', summary text default '');
create table if not exists needs(event_id int references events, resource_id int references resources, qty int);
create table if not exists maintenance(id integer primary key, space_id int references spaces, resource_id int references resources,
 title text, description text, start text, end text, priority text, status text default 'Scheduled', created_by int references users);
create table if not exists notifications(id integer primary key, user_id int references users, category text, message text, created text, read int default 0);
create table if not exists audit(id integer primary key, user_id int references users, action text, entity text, before text, after text, at text);
"""
def connect():
    c = sqlite3.connect(DB, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100000).hex()
def init():
    c = connect()
    c.executescript(SCHEMA)
    for t in ("spaces", "resources"):  # migration that keeps existing data
        if "active" not in [x["name"] for x in c.execute(f"pragma table_info({t})")]:
            c.execute(f"alter table {t} add column active int default 1")
    if not c.execute("select 1 from users").fetchone():
        for r in ("admin", "ops", "organiser"):
            c.execute("insert into users(email,pw,role) values(?,?,?)", (r+"@demo.com", hash_pw("demo1234"), r))
        for i, (n, o, cl, ls) in enumerate([("Main Arena", 8, 26, [("Concert", 18000), ("Basketball", 12000)]),
                ("Exhibition Hall", 8, 22, [("Expo", 3000)]), ("Hospitality Suite", 10, 24, [("Banquet", 200)])], 1):
            c.execute("insert into spaces(id,name,open,close) values(?,?,?,?)", (i, n, o, cl))
            for name, cap in ls:
                c.execute("insert into layouts(space_id,name,capacity) values(?,?,?)", (i, name, cap))
        c.executemany("insert into resources(name,qty) values(?,?)",
            [("Security staff", 200), ("Cleaners", 80), ("Medics", 30), ("Screens", 12)])
    c.close()
