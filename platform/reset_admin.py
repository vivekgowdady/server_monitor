"""
Set a user's password from the server's command line, e.g. when the first admin's
password was lost:

    python platform/reset_admin.py                 # user "admin", asks for the new password
    python platform/reset_admin.py alice           # another user (username or email)
    python platform/reset_admin.py --list          # list the users
    python platform/reset_admin.py --check         # test a login the way the login page does

Uses the database in the repo .env. The user is also re-enabled. Two-step sign-in is
left as it is unless --no-2fa is given. Creates the admin if the database has no
admin at all.
"""
import getpass
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

try:
    from dotenv import load_dotenv
    load_dotenv(REPO / ".env")
except ImportError:
    pass

from werkzeug.security import check_password_hash, generate_password_hash  # noqa: E402

import db  # noqa: E402  (legacy helpers: same database settings as the apps)

db.DB_CONFIG["application_name"] = "infrapulse-reset_admin"   # names its database session


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    cfg = db.DB_CONFIG
    print(f"Database: {cfg['dbname']} on {cfg['host']}:{cfg['port']} as {cfg['user']}")
    with db.get_db() as conn:
        cur = conn.cursor()
        if "--check" in flags:
            return check(cur)
        if "--list" in flags:
            cur.execute("SELECT username, email, role, is_active FROM webapp_users ORDER BY id")
            for r in cur.fetchall():
                print(f"{r['username']:<20} {r['email']:<35} {r['role']:<8} {'active' if r['is_active'] else 'disabled'}")
            return 0
        who = args[0] if args else "admin"
        cur.execute("SELECT id, username FROM webapp_users WHERE username = %s OR lower(email) = lower(%s)", (who, who))
        row = cur.fetchone()
        if row is None:
            cur.execute("SELECT COUNT(*) AS n FROM webapp_users WHERE role = 'admin'")
            if who != "admin" or cur.fetchone()["n"]:
                print(f"No user '{who}'. Run with --list to see the users.")
                return 1
    # Ask with no transaction open: one left open while someone types (or walks away) keeps
    # webapp_users locked, and sign-in and the apps' startup wait behind it.
    pw = getpass.getpass(f"New password for {row['username'] if row else 'admin (new)'}: ")
    if len(pw) < 8:
        print("Use at least 8 characters.")
        return 1
    if getpass.getpass("Again: ") != pw:
        print("The two passwords differ.")
        return 1
    h = generate_password_hash(pw)
    with db.get_db() as conn:
        cur = conn.cursor()
        if row is None:
            cur.execute("""
                INSERT INTO webapp_users (username, email, password_hash, role, is_active,
                                          can_view_dvr, can_view_dbmon, can_view_alerts, can_view_servers)
                VALUES ('admin', 'admin@infrapulse.local', %s, 'admin', TRUE, TRUE, TRUE, TRUE, TRUE)""", (h,))
            print("Created user 'admin'.")
        else:
            cur.execute("UPDATE webapp_users SET password_hash = %s, is_active = TRUE, reset_otp_attempts = 0 "
                        "WHERE id = %s", (h, row["id"]))
            if "--no-2fa" in flags:
                cur.execute("UPDATE webapp_users SET totp_enabled = FALSE, totp_secret = NULL WHERE id = %s", (row["id"],))
            print(f"Password set for '{row['username']}'.")
    return 0



def check(cur) -> int:
    """The login page's checks, one by one, saying which fails."""
    ident = input("Username or email (as typed on the login page): ").strip()
    pw = getpass.getpass("Password: ")
    cur.execute("SELECT id, username, email, is_active, totp_enabled, password_hash FROM webapp_users "
                "WHERE username = %s OR lower(email) = lower(%s) ORDER BY id", (ident, ident))
    rows = cur.fetchall()
    if not rows:
        cur.execute("SELECT username FROM webapp_users WHERE lower(username) = lower(%s)", (ident,))
        near = cur.fetchone()
        print(f"FAIL: no user '{ident}'." + (f" Usernames are case-sensitive: it is '{near['username']}'." if near else
                                             " Run with --list to see the users."))
        return 1
    u = rows[0]
    if not check_password_hash(u["password_hash"], pw):
        print(f"FAIL: wrong password for '{u['username']}'. Set a new one: python platform/reset_admin.py {u['username']}")
        return 1
    if not u["is_active"]:
        print(f"FAIL: '{u['username']}' is disabled. python platform/reset_admin.py {u['username']} re-enables it.")
        return 1
    print(f"OK: '{u['username']}' can sign in" + (" (then asks for the two-step code)." if u["totp_enabled"] else "."))
    print("If the page still says invalid, the backend uses a different database: compare the line above with "
          "the POSTGRES_* settings it was started with, and restart run_dev.py after changing .env.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
