"""Local SQLite transactions for staff, revisions, approvals and delivery."""

import hashlib
import json
import re
import secrets
import time

from werkzeug.security import generate_password_hash

from .privacy import CONTACT_TEXT, PRIVATE_LINE
from .private_store import open_store
from .rag_mask import INJECTION

ROLES = {"operations", "supervisor", "admin"}
GENERIC_REPLY = "Please contact your account handler."
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,39}")
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_{|}~-]{1,64}@[A-Za-z0-9][A-Za-z0-9.-]{0,180}\.[A-Za-z]{2,20}")
PROMISE = re.compile(r"\b(?:guarantee|promise|will be released|will sail|will be delivered|will refund|will waive|refund approved|waiver approved|dijamin|akan dilepaskan|akan dihantar|akan dibayar balik)\b", re.I)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS staff_users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL, email TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS staff_sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
        expires REAL NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS limits (key TEXT PRIMARY KEY, start REAL NOT NULL, hits INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS chat_links (chat TEXT PRIMARY KEY, party TEXT, sealed_chat BLOB NOT NULL,
        changed_by INTEGER NOT NULL, changed REAL NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS bot_cursor (bot TEXT PRIMARY KEY, next_update INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS telegram_seen (bot TEXT NOT NULL, update_id INTEGER NOT NULL, received REAL NOT NULL,
        PRIMARY KEY(bot, update_id))""",
    """CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, bot TEXT NOT NULL, chat TEXT NOT NULL,
        telegram_message INTEGER NOT NULL, sealed_chat BLOB, message BLOB, summary TEXT NOT NULL, created REAL NOT NULL,
        status TEXT NOT NULL, reason TEXT, reviewer INTEGER, job TEXT, party TEXT,
        scope TEXT NOT NULL DEFAULT 'generic', cites TEXT NOT NULL DEFAULT '[]', revision INTEGER NOT NULL DEFAULT 0,
        approved_revision INTEGER, approved_by INTEGER, approved_at REAL, review_since REAL,
        lease TEXT, lease_until REAL, send_result INTEGER, draft_mock INTEGER NOT NULL DEFAULT 0,
        UNIQUE(bot, chat, telegram_message))""",
    "CREATE INDEX IF NOT EXISTS tickets_reviewer ON tickets(reviewer, status, review_since)",
    """CREATE TABLE IF NOT EXISTS reply_versions (ticket TEXT NOT NULL, revision INTEGER NOT NULL,
        body BLOB NOT NULL, author INTEGER, edited REAL NOT NULL, PRIMARY KEY(ticket, revision))""",
    """CREATE TABLE IF NOT EXISTS ticket_audit (id INTEGER PRIMARY KEY, ticket TEXT, actor INTEGER,
        event TEXT NOT NULL, revision INTEGER, detail TEXT, happened REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS ticket_outbox (id INTEGER PRIMARY KEY, ticket TEXT NOT NULL,
        kind TEXT NOT NULL, revision INTEGER NOT NULL, state TEXT NOT NULL, due REAL NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, started REAL, note TEXT, UNIQUE(ticket, kind, revision))""",
    "CREATE INDEX IF NOT EXISTS outbox_ready ON ticket_outbox(state,due)",
    "CREATE TABLE IF NOT EXISTS suspended_procedures (code TEXT PRIMARY KEY)",
    """CREATE TABLE IF NOT EXISTS staff_jobs (name TEXT PRIMARY KEY, state TEXT NOT NULL, requested REAL NOT NULL,
        started REAL, actor INTEGER, note TEXT)""",
)


class WorkflowError(ValueError):
    pass


def initialize(directory, vault):
    with open_store(directory, create=True) as db:
        vault.verify_store_key(db, create=True)
        for statement in SCHEMA:
            db.execute(statement)


def pwd_hash(password):
    if not 12 <= len(password) <= 128 or not password.strip():
        raise WorkflowError("Use a password between 12 and 128 characters.")
    return generate_password_hash(password, method="scrypt")


def staff_fields(username, email, role):
    name, mail = username.strip().lower(), email.strip()
    if not USERNAME.fullmatch(name) or not EMAIL.fullmatch(mail) or role not in ROLES:
        raise WorkflowError("Enter a valid username, staff email and role.")
    return name, mail


def audit(db, event, *, ticket=None, actor=None, revision=None, detail=None, now=None):
    db.execute("INSERT INTO ticket_audit(ticket,actor,event,revision,detail,happened) VALUES (?,?,?,?,?,?)",
               (ticket, actor, event, revision, detail, time.time() if now is None else now))


def limited(db, key, maximum, window, now):
    row = db.execute("SELECT start,hits FROM limits WHERE key=?", (key,)).fetchone()
    if row is None or row[0] + window <= now:
        db.execute("INSERT OR REPLACE INTO limits VALUES (?,?,1)", (key, now))
        return False
    if row[1] >= maximum:
        return True
    db.execute("UPDATE limits SET hits=hits+1 WHERE key=?", (key,))
    return False


def secret_id(value):
    return hashlib.sha256(value.encode()).hexdigest()


def add_staff(db, username, email, role, password_hash, *, actor=None, bootstrap=False):
    if bootstrap and db.execute("SELECT 1 FROM staff_users WHERE role='admin' AND active=1").fetchone():
        raise WorkflowError("An active administrator already exists.")
    if db.execute("SELECT 1 FROM staff_users WHERE username=?", (username,)).fetchone():
        raise WorkflowError("That username is already in use.")
    identifier = db.execute("INSERT INTO staff_users(username,password,email,role) VALUES (?,?,?,?)",
                            (username, password_hash, email, role)).lastrowid
    audit(db, "staff_created", actor=actor, detail=str(identifier))
    return identifier


def update_staff(db, actor, user_id, email, role, active, new_hash):
    user = db.execute("SELECT username,role,active FROM staff_users WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise WorkflowError("Staff account not found.")
    _, email = staff_fields(user[0], email, role)
    if user[1:] == ("admin", 1) and (role != "admin" or not active) and not db.execute(
            "SELECT 1 FROM staff_users WHERE id<>? AND role='admin' AND active=1", (user_id,)).fetchone():
        raise WorkflowError("At least one administrator must remain active.")
    if (role != user[1] or not active) and db.execute("""SELECT 1 FROM ticket_outbox o JOIN tickets t ON t.id=o.ticket
            WHERE o.state='sending' AND o.kind='reply' AND t.approved_by=?""", (user_id,)).fetchone():
        raise WorkflowError("Wait for this staff member's active delivery to finish.")
    db.execute("UPDATE staff_users SET email=?,role=?,active=?,password=COALESCE(?,password) WHERE id=?",
               (email, role, int(active), new_hash, user_id))
    if new_hash or role != user[1] or not active:
        db.execute("DELETE FROM staff_sessions WHERE user_id=?", (user_id,))
    if (not active or role != "operations") and user[1] == "operations":
        db.execute("UPDATE tickets SET reviewer=NULL WHERE reviewer=? AND status NOT IN ('sent','uncertain')", (user_id,))
    audit(db, "staff_updated", actor=actor, detail=str(user_id))


def linked_party(db, chat):
    row = db.execute("SELECT party FROM chat_links WHERE chat=?", (chat,)).fetchone()
    return row[0] if row else None


def set_link(db, vault, raw_chat, party, actor, now):
    if not re.fullmatch(r"[1-9][0-9]{0,15}", raw_chat):
        raise WorkflowError("Enter a private Telegram chat ID.")
    if party and not db.execute("""SELECT 1 FROM evidence WHERE kind='party' AND json_extract(payload,'$.party')=?
                                AND julianday(expires_at)>julianday('now')""", (party,)).fetchone():
        raise WorkflowError("The customer party is unavailable in the local snapshot.")
    chat = vault.opaque("chat", raw_chat)
    if db.execute("""SELECT 1 FROM ticket_outbox o JOIN tickets t ON t.id=o.ticket
                    WHERE o.state='sending' AND o.kind='reply' AND t.chat=?""", (chat,)).fetchone():
        raise WorkflowError("Wait for the active Telegram delivery before changing this link.")
    if party:
        db.execute("INSERT OR REPLACE INTO chat_links VALUES (?,?,?,?,?)", (chat, party, vault.seal(raw_chat), actor, now))
    else:
        db.execute("DELETE FROM chat_links WHERE chat=?", (chat,))
    audit(db, "chat_linked" if party else "chat_unlinked", actor=actor, now=now)


def owns_job(db, job, party):
    if not job or not party:
        return False
    rows = db.execute("""SELECT payload FROM evidence WHERE job=? AND kind='job'
        AND julianday(expires_at) > julianday('now')""", (job,)).fetchall()
    if len(rows) != 1:
        return False
    record = json.loads(rows[0][0])
    return record.get("party") == party and record.get("owner_state") == "verified"


def can_view(role, user_id, ticket):
    return role == "supervisor" or (role == "operations" and ticket["reviewer"] == user_id)


def fetch_ticket(db, ticket_id):
    fields = db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    row = fields.fetchone()
    return dict(zip((field[0] for field in fields.description), row)) if row else None


def list_tickets(db, role, user_id, *, status=None, overdue_before=None, limit=100, offset=0):
    if role not in {"operations", "supervisor"}:
        return []
    conditions, params = ["1=1"], []
    if role == "operations":
        conditions.append("t.reviewer=?")
        params.append(user_id)
    if status:
        conditions.append("t.status=?")
        params.append(status)
    if overdue_before is not None:
        conditions.append("t.status='pending_review' AND t.review_since < ?")
        params.append(overdue_before)
    rows = db.execute(f"""SELECT t.id,t.summary,t.status,t.reason,t.created,t.review_since,u.username,t.draft_mock
        FROM tickets t LEFT JOIN staff_users u ON u.id=t.reviewer WHERE {' AND '.join(conditions)}
        ORDER BY CASE WHEN t.status='pending_review' THEN 0 ELSE 1 END, t.created DESC, t.id LIMIT ? OFFSET ?""",
                      (*params, limit, offset))
    return [dict(zip((field[0] for field in rows.description), row)) for row in rows]


def pending_counts(db, role, user_id, cutoff):
    if role not in {"operations", "supervisor"}:
        return {"pending": 0, "overdue": 0, "manual": 0}
    scope = "" if role == "supervisor" else " WHERE reviewer=?"
    pending, overdue, manual = db.execute(f"""SELECT count(CASE WHEN status='pending_review' THEN 1 END),
        count(CASE WHEN status='pending_review' AND review_since < ? THEN 1 END),
        count(CASE WHEN status='manual' THEN 1 END) FROM tickets{scope}""",
        (cutoff,) if not scope else (cutoff, user_id)).fetchone()
    return {"pending": pending, "overdue": overdue, "manual": manual}


def choose_reviewer(db):
    row = db.execute("""SELECT u.id FROM staff_users u LEFT JOIN tickets t
        ON t.reviewer=u.id AND t.status NOT IN ('sent','rejected','uncertain','expired')
        WHERE u.role='operations' AND u.active=1 GROUP BY u.id ORDER BY count(t.id), u.id LIMIT 1""").fetchone()
    return row[0] if row else None


def current_reply(db, vault, ticket):
    row = db.execute("SELECT body FROM reply_versions WHERE ticket=? AND revision=?",
                     (ticket["id"], ticket["revision"])).fetchone()
    return vault.unseal(row[0]) if row else ""


def may_disclose(db, ticket):
    return (ticket["scope"] == "owned" and linked_party(db, ticket["chat"]) == ticket["party"]
            and owns_job(db, ticket["job"], ticket["party"]))


def safe_reply(body):
    text = body.strip()
    if (not 1 <= len(text) <= 2500 or CONTACT_TEXT.search(text) or PRIVATE_LINE.search(text)
            or PROMISE.search(text) or INJECTION.search(text) or re.search(r"\b\d{9,}\b", text)):
        raise WorkflowError("Revise the reply. Keep it concise and remove personal details, links, or promises.")
    return text


def mutate_ticket(db, vault, ticket, actor, role, action, expected, now, *, text="", reviewer=None):
    if not can_view(role, actor, ticket):
        raise PermissionError
    if action in {"edit", "generic", "reject", "reply"} and role != "operations":
        raise PermissionError
    if action == "reassign" and role != "supervisor":
        raise PermissionError
    if ticket["revision"] != expected:
        raise WorkflowError("This revision changed. Reload before continuing.")
    identifier, revision, status = ticket["id"], ticket["revision"], ticket["status"]
    if status in {"new", "processing", "sending", "sent", "uncertain", "expired"}:
        raise WorkflowError("This ticket cannot be changed in its current state.")
    if action == "reassign":
        if not db.execute("SELECT 1 FROM staff_users WHERE id=? AND role='operations' AND active=1", (reviewer,)).fetchone():
            raise WorkflowError("Select an active Operations reviewer.")
        db.execute("UPDATE tickets SET reviewer=? WHERE id=?", (reviewer, identifier))
        audit(db, "reassigned", ticket=identifier, actor=actor, revision=revision, detail=str(reviewer), now=now)
        return
    if action in {"edit", "generic", "reject"}:
        if action == "edit" and not may_disclose(db, ticket):
            raise WorkflowError("This ticket can only use the account-handler reply.")
        db.execute("UPDATE ticket_outbox SET state='cancelled' WHERE ticket=? AND kind='reply' AND state='pending'", (identifier,))
        if action == "reject":
            db.execute("""UPDATE tickets SET status='rejected',approved_revision=NULL,approved_by=NULL,approved_at=NULL,
                          review_since=NULL WHERE id=?""", (identifier,))
        else:
            body = GENERIC_REPLY if action == "generic" else safe_reply(text)
            revision += 1
            db.execute("INSERT INTO reply_versions VALUES (?,?,?,?,?)", (identifier, revision, vault.seal(body), actor, now))
            db.execute("""UPDATE tickets SET revision=?,status='pending_review',approved_revision=NULL,approved_by=NULL,
                          approved_at=NULL,review_since=COALESCE(review_since,?),draft_mock=0 WHERE id=?""",
                       (revision, now, identifier))
        audit(db, {"edit": "reply_edited", "generic": "generic_prepared", "reject": "rejected"}[action], ticket=identifier,
              actor=actor, revision=revision, now=now)
        return
    if action == "approve":
        if status != "pending_review" or not revision:
            raise WorkflowError("Only a saved reply awaiting review can be approved.")
        body = current_reply(db, vault, ticket)
        if body != GENERIC_REPLY and not may_disclose(db, ticket):
            raise WorkflowError("The customer link no longer authorizes this reply.")
        safe_reply(body)
        db.execute("UPDATE tickets SET status='approved',approved_revision=?,approved_by=?,approved_at=?,review_since=NULL WHERE id=?",
                   (revision, actor, now, identifier))
        audit(db, "approved", ticket=identifier, actor=actor, revision=revision, now=now)
        return
    if action == "reply":
        if status != "approved" or ticket["approved_revision"] != revision:
            raise WorkflowError("Approve this exact reply before queueing delivery.")
        if current_reply(db, vault, ticket) != GENERIC_REPLY and not may_disclose(db, ticket):
            raise WorkflowError("The customer link no longer authorizes this reply.")
        db.execute("INSERT INTO ticket_outbox(ticket,kind,revision,state,due) VALUES (?,'reply',?,'pending',?)",
                   (identifier, revision, now))
        db.execute("UPDATE tickets SET status='queued' WHERE id=?", (identifier,))
        audit(db, "reply_queued", ticket=identifier, actor=actor, revision=revision, now=now)
        return
    raise WorkflowError("Unknown ticket action.")


def new_ticket_id():
    return "T-" + secrets.token_hex(6).upper()
