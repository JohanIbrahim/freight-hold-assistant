"""Flask staff interface, server-side sessions, and role-scoped review routes."""

import hmac
import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlsplit

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash

from .citations import CitationResolver, load_chunk, page_bytes
from .harness import Harness, Provider
from .private_store import open_store, purge
from .rag_corpus import registered
from .rag_mask import INJECTION, project
from .retrieval import IndexUnavailable, LocalE5, candidates, rank
from .ticket_store import (GENERIC_REPLY, ROLES, WorkflowError, add_staff, audit, can_view, current_reply, fetch_ticket,
                           initialize, limited, list_tickets, may_disclose, mutate_ticket, pending_counts,
                           pwd_hash, secret_id, set_link, staff_fields, update_staff)

STATUSES = {"new": "In queue", "processing": "Assessing", "pending_review": "Needs approval", "manual": "Manual handover",
            "approved": "Approved", "queued": "Queued to send", "sending": "Sending", "sent": "Sent",
            "rejected": "Rejected", "uncertain": "Delivery uncertain", "failed": "Delivery failed", "expired": "Expired"}
REASONS = {
    "sender_not_linked": "The sender has no verified chat link.",
    "unclear_shipment_reference": "The request cannot be matched to one shipment the sender is authorised to access.",
    "money_complaint": "POL-02 requires staff review for a complaint about money.",
    "legal_threat": "POL-02 requires staff review for a legal threat.",
    "personal_data_request": "POL-02 requires staff review for a personal data request.",
    "instruction_attempt": "POL-02 requires staff review for an instruction attempt.",
    "intake_rate_or_size_limit": "The message exceeded the automatic intake limit.",
    "assessment_unavailable": "Assessment is unavailable. Review the request manually.",
    "unsupported_shipment_evidence": "The available evidence does not support a draft.",
    "communication_policy_unverified": "The current communication policy could not be verified.",
    "model_unavailable": "The configured model is unavailable.",
    "approval_or_scope_changed": "Approval or customer access changed before sending.",
    "telegram_delivery_unknown": "Telegram may have accepted the reply. Verify delivery before taking further action.",
    "worker_interrupted": "Delivery was interrupted. Verify receipt before taking further action.",
    "telegram_rejected": "Telegram refused the delivery.",
    "retention_expired": "The private ticket content expired.",
}
ALL = ("operations", "supervisor", "admin")
REVIEWERS = ("operations", "supervisor")
SESSION_SECONDS = 8 * 60 * 60
TICKET_ID = re.compile(r"\bT-[A-F0-9]{12}\b", re.I)


def rows(db, statement, args=()):
    result = db.execute(statement, args)
    return [dict(zip((field[0] for field in result.description), row)) for row in result]


def timestamp(value):
    if value is None:
        return "—"
    return datetime.fromtimestamp(value, timezone(timedelta(hours=8))).strftime("%d %b %Y, %H:%M MYT")


def app_factory(settings, directory, vault, secret, *, provider=None, embedder=None, clock=time.time, secure=False):
    if len(secret) < 32:
        raise ValueError("Set STAFF_SESSION_SECRET to a random secret of at least 32 characters.")
    initialize(directory, vault)
    app = Flask(__name__, template_folder="staff_templates", static_folder="staff_static", static_url_path="/assets")
    origin = urlsplit(settings.staff_public_url)
    trusted = {"127.0.0.1", "localhost", "[::1]"}
    if origin.hostname:
        trusted.add(origin.hostname)
    app.config.update(SECRET_KEY=secret, SESSION_COOKIE_NAME="freight_staff", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_SECURE=secure or origin.scheme == "https",
                      PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
                      MAX_CONTENT_LENGTH=32768, MAX_FORM_MEMORY_SIZE=32768, TRUSTED_HOSTS=list(trusted))
    provider = provider or Provider(settings.ai_provider, settings.ai_model, settings.ai_base_url, settings.ai_timeout)
    dummy = pwd_hash(secrets.token_hex(24))
    model_lock = threading.Lock()
    model = embedder

    def local_model():
        nonlocal model
        with model_lock:
            if model is None:
                model = LocalE5(settings.embedding_model_dir)
        return model

    def who(db):
        raw = session.get("staff_token")
        if not isinstance(raw, str):
            return None
        values = rows(db, """SELECT u.id,u.username,u.role FROM staff_users u JOIN staff_sessions s ON s.user_id=u.id
                             WHERE s.token=? AND s.expires>? AND u.active=1""", (secret_id(raw), clock()))
        return values[0] if values else None

    def guard(*roles):
        def wrap(func):
            @wraps(func)
            def checked(*args, **kwargs):
                with open_store(directory) as db:
                    g.db = db
                    g.staff = who(db)
                    if not g.staff:
                        session.pop("staff_token", None)
                        return redirect(url_for("sign_in"))
                    if g.staff["role"] not in roles:
                        abort(403)
                    return func(*args, **kwargs)
            return checked
        return wrap

    @app.before_request
    def csrf_guard():
        if request.method == "POST":
            expected = session.get("csrf")
            value = request.form.get("csrf", "")
            if not isinstance(expected, str) or not hmac.compare_digest(expected.encode(), value.encode()):
                abort(403)

    @app.after_request
    def headers(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        return response

    @app.context_processor
    def globals_for_templates():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return {"csrf": session["csrf"], "staff": getattr(g, "staff", None), "statuses": STATUSES,
                "reasons": REASONS, "stamp": timestamp, "threshold": settings.review_reminder_minutes,
                "cutoff": clock() - settings.review_reminder_minutes * 60}

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(429)
    def friendly_error(error):
        defaults = {403: "You do not have access to this action.", 404: "This item is unavailable.",
                    429: "Too many attempts. Please try again later."}
        return render_template("error.html", code=error.code, message=defaults.get(error.code, error.description)), error.code

    @app.errorhandler(WorkflowError)
    def workflow_error(error):
        return render_template("error.html", code=409, message=str(error)), 409

    @app.route("/sign-in", methods=["GET", "POST"])
    def sign_in():
        if request.method == "GET":
            return render_template("login.html")
        username = request.form.get("username", "").strip().lower()[:80]
        password = request.form.get("password", "")
        source = secret_id(request.remote_addr or "local")
        now = clock()
        with open_store(directory) as db:
            # Apply both account and address limits before doing the password hash.
            limited_ip = limited(db, f"login-address:{source}", 35, 300, now)
            limited_user = limited(db, f"login-account:{secret_id(username)}", 8, 300, now)
            user = db.execute("SELECT id,password,role,active FROM staff_users WHERE username=?", (username,)).fetchone()
        if limited_ip or limited_user:
            abort(429)
        correct = len(password) <= 128 and check_password_hash(user[1] if user else dummy, password)
        if not user or not user[3] or not correct:
            return render_template("login.html", error="The username or password is incorrect."), 401
        token = secrets.token_urlsafe(40)
        with open_store(directory) as db:
            fresh = db.execute("SELECT password,active,role FROM staff_users WHERE id=?", (user[0],)).fetchone()
            if fresh != (user[1], 1, user[2]):
                abort(403)
            if isinstance(session.get("staff_token"), str):
                db.execute("DELETE FROM staff_sessions WHERE token=?", (secret_id(session["staff_token"]),))
            db.execute("INSERT INTO staff_sessions VALUES (?,?,?)", (secret_id(token), user[0], now + SESSION_SECONDS))
            db.execute("DELETE FROM limits WHERE key=?", (f"login-account:{secret_id(username)}",))
            audit(db, "signed_in", actor=user[0], now=now)
        session.clear()
        session.update(staff_token=token, csrf=secrets.token_urlsafe(32), _permanent=True)
        return redirect(url_for("admin_panel" if user[2] == "admin" else "tickets"))

    @app.post("/sign-out")
    @guard(*ALL)
    def sign_out():
        g.db.execute("DELETE FROM staff_sessions WHERE token=?", (secret_id(session["staff_token"]),))
        session.clear()
        return redirect(url_for("sign_in"))

    @app.get("/")
    @guard(*ALL)
    def home():
        return redirect(url_for("admin_panel" if g.staff["role"] == "admin" else "tickets"))

    def counts():
        return pending_counts(g.db, g.staff["role"], g.staff["id"], clock() - settings.review_reminder_minutes * 60)

    @app.get("/tickets")
    @guard(*REVIEWERS)
    def tickets():
        selected = request.args.get("view", "all")
        page = min(100000, max(1, request.args.get("page", 1, type=int)))
        cutoff = clock() - settings.review_reminder_minutes * 60 if selected == "overdue" else None
        status = selected if selected in STATUSES else None
        listing = list_tickets(g.db, g.staff["role"], g.staff["id"], status=status, overdue_before=cutoff,
                               limit=41, offset=(page - 1) * 40)
        return render_template("tickets.html", listing=listing[:40], counts=counts(), selected=selected,
                               page=page, has_next=len(listing) > 40)

    @app.get("/api/pending")
    @guard(*REVIEWERS)
    def api_pending():
        return jsonify(counts())

    def scoped_ticket(ticket_id):
        ticket = fetch_ticket(g.db, ticket_id)
        if not ticket or not can_view(g.staff["role"], g.staff["id"], ticket):
            abort(404)
        return ticket

    @app.get("/tickets/<ticket_id>")
    @guard(*REVIEWERS)
    def ticket_detail(ticket_id):
        ticket = scoped_ticket(ticket_id)
        owned = may_disclose(g.db, ticket)
        body = current_reply(g.db, vault, ticket)
        # Only disclose shipment-derived material when the current chat link still agrees.
        reply = body if owned or body == GENERIC_REPLY else ""
        message = vault.unseal(ticket["message"]) if owned and ticket["message"] else None
        sources = []
        if owned:
            available = rows(g.db, """SELECT id,kind,json_extract(payload,'$.provenance.page') AS page FROM evidence
                WHERE job=? AND kind NOT IN ('assessment','job') AND julianday(expires_at)>julianday('now') ORDER BY kind LIMIT 45""",
                             (ticket["job"],))
            sources = sorted(available, key=lambda item: item["id"] not in set(json.loads(ticket["cites"])))
        reviewers = rows(g.db, "SELECT id,username FROM staff_users WHERE role='operations' AND active=1 ORDER BY username")
        reviewers_by_id = {user["id"]: user["username"] for user in reviewers}
        history = rows(g.db, """SELECT a.event,a.happened,a.revision,a.detail,u.username FROM ticket_audit a
             LEFT JOIN staff_users u ON u.id=a.actor WHERE a.ticket=? ORDER BY a.id DESC LIMIT 30""", (ticket_id,))
        approval = g.db.execute("SELECT username FROM staff_users WHERE id=?", (ticket["approved_by"],)).fetchone()
        versions = rows(g.db, """SELECT r.revision,r.edited,r.body,u.username FROM reply_versions r
                         LEFT JOIN staff_users u ON u.id=r.author WHERE r.ticket=? ORDER BY r.revision DESC LIMIT 10""", (ticket_id,))
        for version in versions:
            content = vault.unseal(version.pop("body"))
            version["text"] = content if owned or content == GENERIC_REPLY else None
        return render_template("ticket.html", ticket=ticket, owned=owned, reply=reply, message=message, sources=sources,
                               reviewers=reviewers, reviewer=reviewers_by_id.get(ticket["reviewer"]), history=history,
                               approver=approval[0] if approval else None, versions=versions, generic_reply=GENERIC_REPLY)

    @app.post("/tickets/<ticket_id>/<action>")
    @guard(*REVIEWERS)
    def ticket_action(ticket_id, action):
        ticket = scoped_ticket(ticket_id)
        if action not in {"edit", "generic", "approve", "reject", "reply", "reassign"}:
            abort(404)
        try:
            expected = int(request.form.get("revision", ""))
            reviewer = int(request.form.get("reviewer", "0"))
        except ValueError:
            abort(409, "The revision or reviewer is invalid.")
        try:
            mutate_ticket(g.db, vault, ticket, g.staff["id"], g.staff["role"], action, expected, clock(),
                          text=request.form.get("reply", ""), reviewer=reviewer)
        except PermissionError:
            abort(403)
        flash({"approve": "Reply approved. Delivery still needs to be queued.", "reply": "Approved reply queued.",
               "edit": "Revision saved for review.", "generic": "Account-handler reply saved for review.",
               "reject": "Reply rejected.", "reassign": "Reviewer reassigned."}[action])
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))

    @app.get("/tickets/<ticket_id>/evidence/<ref>")
    @guard(*REVIEWERS)
    def evidence(ticket_id, ref):
        ticket = scoped_ticket(ticket_id)
        if not may_disclose(g.db, ticket):
            abort(404)
        saved = g.db.execute("""SELECT kind,payload FROM evidence WHERE id=? AND job=? AND kind NOT IN ('assessment','job')
                                AND julianday(expires_at)>julianday('now')""", (ref, ticket["job"])).fetchone()
        if not saved:
            abort(404)
        kind, payload = saved
        item = json.loads(payload)
        return render_template("evidence.html", ticket=ticket, item=item, kind=kind,
                               fields={key: value for key, value in item.items() if key not in {
                                   "id", "job", "kind", "provenance", "containers", "consignee", "message", "party"} and value is not None})

    @app.get("/audit")
    @guard("supervisor")
    def audit_view():
        page = min(100000, max(1, request.args.get("page", 1, type=int)))
        events = rows(g.db, """SELECT a.ticket,a.event,a.revision,a.detail,a.happened,u.username
            FROM ticket_audit a LEFT JOIN staff_users u ON u.id=a.actor ORDER BY a.id DESC LIMIT 61 OFFSET ?""",
                      ((page - 1) * 60,))
        return render_template("audit.html", events=events[:60], page=page, has_next=len(events) > 60)

    @app.get("/admin")
    @guard("admin")
    def admin_panel():
        tab = request.args.get("view", "users")
        purge(g.db, settings.retention_days)
        users = rows(g.db, "SELECT id,username,email,role,active FROM staff_users ORDER BY username")
        parties = rows(g.db, """SELECT DISTINCT json_extract(payload,'$.party') AS token FROM evidence WHERE kind='party'
                                ORDER BY token LIMIT 400""")
        for party in parties:
            party["label"] = vault.lookup(g.db, party["token"], authorised=True) if party["token"] else None
        known = {party["token"]: party["label"] for party in parties}
        links = rows(g.db, "SELECT chat,party,sealed_chat,changed FROM chat_links ORDER BY changed DESC LIMIT 100")
        for link in links:
            raw = vault.unseal(link.pop("sealed_chat"))
            link["masked"] = "••••" + raw[-4:]
            link["party_label"] = known.get(link["party"])
        suspended = {row[0] for row in g.db.execute("SELECT code FROM suspended_procedures")}
        procedures = []
        if settings.company_files_dir:
            try:
                documents, _ = registered(settings.company_files_dir, settings.scenario_date)
                procedures = [doc for doc in documents if doc.kind == "procedure"]
            except ValueError:
                pass
        refresh = g.db.execute("SELECT state FROM staff_jobs WHERE name='reindex'").fetchone()
        return render_template("admin.html", tab=tab, users=users, roles=sorted(ROLES), parties=parties, links=links,
                               procedures=procedures, suspended=suspended, refresh=refresh[0] if refresh else None)

    @app.post("/admin/users")
    @guard("admin")
    def create_user():
        username, email = staff_fields(request.form.get("username", ""), request.form.get("email", ""), request.form.get("role", ""))
        add_staff(g.db, username, email, request.form["role"], pwd_hash(request.form.get("password", "")), actor=g.staff["id"])
        flash("Staff account created.")
        return redirect(url_for("admin_panel", view="users"))

    @app.post("/admin/users/<int:user_id>")
    @guard("admin")
    def change_user(user_id):
        password = request.form.get("password", "")
        update_staff(g.db, g.staff["id"], user_id, request.form.get("email", ""), request.form.get("role", ""),
                     request.form.get("active") == "1", pwd_hash(password) if password else None)
        flash("Staff account updated.")
        return redirect(url_for("admin_panel", view="users"))

    @app.post("/admin/links")
    @guard("admin")
    def change_link():
        set_link(g.db, vault, request.form.get("chat", "").strip(), request.form.get("party") or None, g.staff["id"], clock())
        flash("Chat link updated.")
        return redirect(url_for("admin_panel", view="links"))

    @app.post("/admin/links/<key>/revoke")
    @guard("admin")
    def revoke_link(key):
        row = g.db.execute("SELECT sealed_chat FROM chat_links WHERE chat=?", (key,)).fetchone()
        if not row:
            abort(404)
        set_link(g.db, vault, vault.unseal(row[0]), None, g.staff["id"], clock())
        flash("Chat link revoked.")
        return redirect(url_for("admin_panel", view="links"))

    @app.post("/admin/procedures")
    @guard("admin")
    def procedures_action():
        action, code = request.form.get("action"), request.form.get("code")
        if not settings.company_files_dir:
            abort(409, "Configure the permitted company files first.")
        try:
            documents, _ = registered(settings.company_files_dir, settings.scenario_date)
        except ValueError:
            abort(409, "The procedure register is unavailable.")
        if action == "refresh":
            if g.db.execute("SELECT 1 FROM staff_jobs WHERE name='reindex' AND state IN ('pending','working')").fetchone():
                abort(409, "A procedure refresh is already queued.")
            g.db.execute("INSERT OR REPLACE INTO staff_jobs VALUES ('reindex','pending',?,NULL,?,NULL)", (clock(), g.staff["id"]))
            audit(g.db, "procedure_refresh_requested", actor=g.staff["id"], now=clock())
            flash("Procedure refresh queued.")
        elif action in {"suspend", "restore"} and any(doc.kind == "procedure" and doc.code == code for doc in documents):
            if action == "suspend":
                g.db.execute("INSERT OR IGNORE INTO suspended_procedures VALUES (?)", (code,))
            else:
                g.db.execute("DELETE FROM suspended_procedures WHERE code=?", (code,))
            audit(g.db, f"procedure_{action}", actor=g.staff["id"], detail=code, now=clock())
            flash("Procedure visibility updated.")
        else:
            abort(404)
        return redirect(url_for("admin_panel", view="procedures"))

    @app.get("/citation/<ref>/page/<int:page>")
    @guard(*ALL)
    def citation(ref, page):
        if not settings.company_files_dir:
            abort(404)
        try:
            chunk = load_chunk(g.db, ref)
            if not chunk or (g.staff["role"] == "admin" and chunk.kind != "procedure"):
                abort(404)
            resolver = CitationResolver(settings.company_files_dir, vault, settings.staff_port)
            pdf = page_bytes(g.db, resolver, settings.company_files_dir, settings.scenario_date, ref, page, authorised=True)
        except (OSError, ValueError, LookupError):
            abort(404)
        return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": 'inline; filename="cited-page.pdf"'})

    def inquiry(question):
        role, user_id = g.staff["role"], g.staff["id"]
        if role == "admin":
            return {"notice": "Ticket queries require an Operations or Supervisor account."}
        if ticket_ref := TICKET_ID.search(question):
            record = fetch_ticket(g.db, ticket_ref[0].upper())
            if not record or not can_view(role, user_id, record):
                return {"notice": "No ticket is available in your scope."}
            return {"ticket": {"id": record["id"], "status": STATUSES[record["status"]],
                               "assigned": (g.db.execute("SELECT username FROM staff_users WHERE id=?", (record["reviewer"],)).fetchone() or ("Unassigned",))[0]}}
        old = bool(re.search(r"\b(?:overdue|late|tertunggak)\b", question, re.I))
        listing = list_tickets(g.db, role, user_id, overdue_before=clock() - settings.review_reminder_minutes * 60 if old else None,
                               status="pending_review" if re.search(r"\b(?:pending|approval|kelulusan)\b", question, re.I) else None,
                               limit=10)
        return {"tickets": listing, "counts": counts(), "notice": "Showing the most recent matching tickets within your role."}

    def cited_answer(question, kind):
        if not settings.company_files_dir:
            return {"notice": "The procedure index is unavailable."}
        if g.staff["role"] == "admin":
            kind = "procedure"
        purge(g.db, settings.retention_days)
        try:
            embed = local_model()
            args = (g.db, settings.company_files_dir, settings.scenario_date)
            if provider.mode == "disabled":
                _, corpus = candidates(*args, embed)
                resolver = CitationResolver(settings.company_files_dir, vault, settings.staff_port)
                hits = rank(corpus, project(question), embedder=embed, minimum_score=settings.rag_min_score, kind=kind, grounds=True)
                result = {"claims": [{"text": hit.chunk.claims[0], "citation": resolver.citation(g.db, hit.chunk, authorised=True),
                                      "historical_only": hit.chunk.kind == "case",
                                      "quality_review": resolver.case_quality(g.db, hit.chunk, authorised=True)}
                                     for hit in hits], "notice": "Retrieved passages", "mock": False}
                for claim in result["claims"]:
                    citation = claim["citation"]
                    claim["citation"] = vars(citation)
                if not result["claims"]:
                    result["notice"] = "No matching procedure or case."
            else:
                result = Harness(*args, vault, provider, embed, minimum_score=settings.rag_min_score,
                                 attempts=settings.ai_attempts, log_days=settings.retention_days["log"]).ask(question, kind=kind)
                staff_now = who(g.db)
                if staff_now != g.staff:
                    abort(403)
        except (OSError, ValueError, RuntimeError, ImportError, IndexUnavailable):
            return {"notice": "A verified retrieval answer is unavailable."}
        for claim in result.get("claims", []):
            claim["citation"]["link"] = urlsplit(claim["citation"]["link"]).path
            for quality in claim.get("quality_review", ()):
                quality["citation"]["link"] = urlsplit(quality["citation"]["link"]).path
        return result

    @app.route("/assistant", methods=["GET", "POST"])
    @guard(*ALL)
    def assistant_page():
        answer = None
        mode = request.form.get("mode", "all")
        if request.method == "POST":
            question = request.form.get("question", "").strip()
            if not question or len(question) > 1200:
                abort(409, "Enter a question up to 1,200 characters.")
            if limited(g.db, f"assistant:{g.staff['id']}", 12, 60, clock()):
                g.db.commit()
                abort(429)
            if INJECTION.search(question):
                answer = {"notice": "Instruction attempts cannot be used as questions."}
            elif mode == "tickets":
                answer = inquiry(question)
            else:
                answer = cited_answer(question, mode if mode in {"procedure", "case"} else "all")
        return render_template("assistant.html", answer=answer, mode=mode)

    return app
