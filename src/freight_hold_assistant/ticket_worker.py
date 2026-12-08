"""Restart-safe intake, assessment, reminders and approved delivery."""

import http.client
import json
import re
import secrets
import time

from .harness import Harness, Provider, handover_reason
from .parsing import CONTAINER, JOB
from .privacy import mask_message
from .private_store import open_store, purge
from .retrieval import LocalE5, build_index, save_index
from .shipment import resolve_job
from .ticket_store import (GENERIC_REPLY, WorkflowError, audit, choose_reviewer, current_reply, fetch_ticket,
                           linked_party, limited, may_disclose, new_ticket_id, owns_job, safe_reply)
from .transports import Delivery

BL = re.compile(r"\b(?:b\s*/\s*l|bl|bill of lading|booking)\s*(?:no\.?|number|ref\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9./-]{5,34})", re.I)
SEND_LEASE = 75
ASSESS_LEASE = 240
MAX_ATTEMPTS = 3


def ingest_updates(db, vault, bot, updates, now):
    """Advance the bot cursor only in the transaction that records the updates."""
    cursor = db.execute("SELECT next_update FROM bot_cursor WHERE bot=?", (bot,)).fetchone()
    offset, count = cursor[0] if cursor else 0, 0
    for update in sorted(updates, key=lambda value: value.get("update_id", -1) if isinstance(value, dict) and
                         type(value.get("update_id")) is int else -1):
        sequence = update.get("update_id") if isinstance(update, dict) else None
        if type(sequence) is not int or not 0 <= sequence < 2**53:
            continue
        if not db.execute("INSERT OR IGNORE INTO telegram_seen VALUES (?,?,?)", (bot, sequence, now)).rowcount:
            continue
        offset = max(offset, sequence + 1)
        message = update.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("chat"), dict):
            continue
        chat_data = message["chat"]
        chat_id, message_id, text = chat_data.get("id"), message.get("message_id"), message.get("text")
        if (chat_data.get("type") != "private" or type(chat_id) is not int or not 0 < chat_id < 2**52 or
                type(message_id) is not int or not 0 < message_id < 2**53 or not isinstance(text, str) or not text.strip()):
            continue
        chat = vault.opaque("chat", str(chat_id))
        if db.execute("SELECT 1 FROM tickets WHERE bot=? AND chat=? AND telegram_message=?", (bot, chat, message_id)).fetchone():
            continue
        restricted = limited(db, f"chat:{bot}:{chat}", 8, 60, now) or len(text) > 4096
        summary = ", ".join(mask_message(text[:4096]).intents)
        ref = new_ticket_id()
        db.execute("""INSERT INTO tickets(id,bot,chat,telegram_message,sealed_chat,message,summary,created,status,reason,reviewer)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (ref, bot, chat, message_id, vault.seal(str(chat_id)), vault.seal(text[:4096]),
                    summary or "General request", now, "manual" if restricted else "new",
                    "intake_rate_or_size_limit" if restricted else None, choose_reviewer(db)))
        audit(db, "telegram_received", ticket=ref, now=now)
        if restricted:
            audit(db, "manual_handover", ticket=ref, detail="intake_rate_or_size_limit", now=now)
        count += 1
    db.execute("""INSERT INTO bot_cursor VALUES (?,?) ON CONFLICT(bot) DO UPDATE
                  SET next_update=max(bot_cursor.next_update,excluded.next_update)""", (bot, offset))
    return count


def recover(db, now):
    db.execute("""UPDATE tickets SET status='new',lease=NULL,lease_until=NULL
                  WHERE status='processing' AND lease_until<=?""", (now,))
    rows = db.execute("SELECT id,ticket,kind,revision FROM ticket_outbox WHERE state='sending' AND started < ?",
                      (now - SEND_LEASE,)).fetchall()
    for outbox, ticket, kind, revision in rows:
        db.execute("UPDATE ticket_outbox SET state='uncertain',note='worker_interrupted' WHERE id=?", (outbox,))
        if kind == "reply":
            db.execute("UPDATE tickets SET status='uncertain' WHERE id=? AND status='sending'", (ticket,))
        audit(db, f"{kind}_uncertain", ticket=ticket, revision=revision, detail="worker_interrupted", now=now)
    db.execute("UPDATE staff_jobs SET state='pending',started=NULL WHERE state='working' AND started < ?", (now - 600,))


def expire_ticket_content(db, now, days):
    expiry = now - days["private"] * 86400
    for (identifier,) in db.execute("""SELECT id FROM tickets WHERE created<? AND status NOT IN ('expired','sending')
             AND NOT EXISTS (SELECT 1 FROM ticket_outbox WHERE ticket=tickets.id AND state='sending') LIMIT 100""",
                                    (expiry,)).fetchall():
        db.execute("DELETE FROM reply_versions WHERE ticket=?", (identifier,))
        db.execute("UPDATE ticket_outbox SET state='cancelled' WHERE ticket=? AND state='pending'", (identifier,))
        db.execute("""UPDATE tickets SET sealed_chat=NULL,message=NULL,summary='Expired request',job=NULL,party=NULL,cites='[]',
                      status='expired',reason='retention_expired',review_since=NULL,lease=NULL,lease_until=NULL WHERE id=?""", (identifier,))
        audit(db, "content_expired", ticket=identifier, now=now)
    db.execute("DELETE FROM ticket_audit WHERE happened<?", (now - days["log"] * 86400,))
    db.execute("DELETE FROM staff_sessions WHERE expires<=?", (now,))
    db.execute("DELETE FROM limits WHERE start<?", (now - 86400,))


def queue_reminders(db, now, minutes):
    # One logical reminder per ticket, independent of reply revisions.
    return db.execute("""INSERT OR IGNORE INTO ticket_outbox(ticket,kind,revision,state,due)
        SELECT t.id,'reminder',0,'pending',? FROM tickets t
        JOIN staff_users u ON u.id=t.reviewer AND u.active=1 AND u.role='operations'
        WHERE t.status='pending_review' AND t.review_since < ?
          AND EXISTS(SELECT 1 FROM staff_users WHERE role='supervisor' AND active=1)
          AND NOT EXISTS(SELECT 1 FROM ticket_outbox WHERE ticket=t.id AND kind='reminder') LIMIT 25""",
                      (now, now - minutes * 60)).rowcount


def reference_tokens(text):
    values = JOB.findall(text) + CONTAINER.findall(text)
    values.extend(item.rstrip(".") for item in BL.findall(text) if any(char.isdigit() for char in item))
    # Accept an otherwise unlabeled, structured bill of lading token in a short chat message.
    if not values:
        values.extend(re.findall(r"\b[A-Z]{3,6}\d{6,16}\b", text, re.I))
    return tuple(dict.fromkeys(values[:20]))


class Worker:
    def __init__(self, settings, directory, vault, *, telegram=None, mailer=None, provider=None, clock=time.time):
        self.settings, self.directory, self.vault = settings, directory, vault
        self.telegram, self.mailer, self.provider = telegram, mailer, provider or Provider("disabled")
        self.clock = clock
        self.poll_after = 0
        self.poll_failures = 0

    def poll(self, now, wait):
        if not self.telegram or now < self.poll_after:
            return 0
        bot = self.telegram.namespace
        with open_store(self.directory) as db:
            cursor = db.execute("SELECT next_update FROM bot_cursor WHERE bot=?", (bot,)).fetchone()
        try:
            updates = self.telegram.updates(cursor[0] if cursor else 0, wait=wait)
        except (OSError, http.client.HTTPException, ValueError):
            self.poll_failures += 1
            self.poll_after = now + min(60, 2 ** min(self.poll_failures, 6))
            return 0
        self.poll_failures = 0
        self.poll_after = now + 1
        with open_store(self.directory) as db:
            return ingest_updates(db, self.vault, bot, updates, now)

    def assess(self, now):
        lease = secrets.token_hex(12)
        with open_store(self.directory) as db:
            row = db.execute("SELECT id FROM tickets WHERE status='new' ORDER BY created LIMIT 1").fetchone()
            if not row:
                return 0
            ticket_id = row[0]
            db.execute("UPDATE tickets SET status='processing',lease=?,lease_until=? WHERE id=?", (lease, now + ASSESS_LEASE, ticket_id))
            ticket = fetch_ticket(db, ticket_id)
        job, party = None, None
        outcome = {"draft": None, "reason": "assessment_unavailable"}
        try:
            message = self.vault.unseal(ticket["message"])
            with open_store(self.directory) as db:
                purge(db, self.settings.retention_days)
                party = linked_party(db, ticket["chat"])
                references = reference_tokens(message)
                if not party:
                    outcome["reason"] = "sender_not_linked"
                elif not references:
                    outcome["reason"] = handover_reason(message) or "unclear_shipment_reference"
                else:
                    resolved = {resolve_job(db, self.vault, reference, owner=party) for reference in references}
                    if len(resolved) != 1 or None in resolved:
                        outcome["reason"] = "unclear_shipment_reference"
                    else:
                        job = resolved.pop()
                        if reason := handover_reason(message):
                            outcome["reason"] = reason
                        elif self.settings.company_files_dir:
                            outcome = self.draft(db, ticket, job, party, message)
        except (OSError, ValueError, LookupError, TypeError):
            outcome = {"draft": None, "reason": "assessment_unavailable"}
        with open_store(self.directory) as db:
            current = fetch_ticket(db, ticket_id)
            if current["lease"] != lease or current["status"] != "processing":
                return 0
            if not job or linked_party(db, ticket["chat"]) != party or not owns_job(db, job, party):
                job, party = None, None
                if outcome.get("draft"):
                    outcome = {"draft": None, "reason": "sender_not_linked"}
            draft = outcome.get("draft")
            claims = outcome.get("claims", [])
            refs = sorted({source for claim in claims if claim.get("kind") == "shipment" for source in claim.get("evidence", ())})
            body = None
            if draft and refs and job:
                try:
                    body = safe_reply(draft)
                except WorkflowError:
                    outcome["reason"] = "unsafe_draft"
            if body:
                db.execute("INSERT INTO reply_versions VALUES (?,?,?,?,?)", (ticket_id, 1, self.vault.seal(body), None, now))
            reason = None if body else (outcome.get("reason") or "unsupported_shipment_evidence")
            db.execute("""UPDATE tickets SET status=?,reason=?,job=?,party=?,scope=?,cites=?,revision=?,review_since=?,
                          lease=NULL,lease_until=NULL,draft_mock=? WHERE id=?""",
                       ("pending_review" if body else "manual", reason, job, party if job else None, "owned" if job else "generic",
                        json.dumps(refs if body else []), int(bool(body)), now if body else None,
                        int(bool(body and outcome.get("mock"))), ticket_id))
            audit(db, "draft_prepared" if body else "manual_handover", ticket=ticket_id, revision=int(bool(body)),
                  detail=reason, now=now)
        return 1

    def draft(self, db, ticket, job, party, message):
        record = db.execute("SELECT payload FROM evidence WHERE kind='job' AND job=?", (job,)).fetchone()
        result = db.execute("SELECT payload FROM evidence WHERE kind='assessment' AND job=?", (job,)).fetchone()
        evidence = {row[0] for row in db.execute("""SELECT id FROM evidence WHERE job=? AND kind<>'assessment'
                                                   AND NOT COALESCE(json_extract(payload,'$.untrusted_instruction'),0)""", (job,))}
        app = Harness(db, self.settings.company_files_dir, self.settings.scenario_date, self.vault, self.provider, None,
                      attempts=self.settings.ai_attempts, log_days=self.settings.retention_days["log"])
        return app.draft(message, chat=ticket["chat"], job=json.loads(record[0]),
                         contacts=[{"chat": ticket["chat"], "party": party}],
                         assessment=json.loads(result[0]) if result else None, evidence_ids=evidence)

    def claim_delivery(self, now):
        with open_store(self.directory) as db:
            row = db.execute("""SELECT id,ticket,kind,revision,attempts FROM ticket_outbox
                                WHERE state='pending' AND due<=? ORDER BY due,id LIMIT 1""", (now,)).fetchone()
            if not row:
                return None
            outbox, ref, kind, revision, attempts = row
            current = fetch_ticket(db, ref)
            if kind == "reminder":
                if (current["status"] != "pending_review" or not current["review_since"] or
                        current["review_since"] >= now - self.settings.review_reminder_minutes * 60):
                    # Review finished or the threshold changed before delivery. It has not been sent.
                    if current["status"] == "pending_review":
                        db.execute("UPDATE ticket_outbox SET due=? WHERE id=?",
                                   (current["review_since"] + self.settings.review_reminder_minutes * 60 + 1, outbox))
                    else:
                        db.execute("DELETE FROM ticket_outbox WHERE id=?", (outbox,))
                    return None
                reviewer = db.execute("SELECT email FROM staff_users WHERE id=? AND active=1 AND role='operations'",
                                      (current["reviewer"],)).fetchone()
                supervisor = db.execute("SELECT email FROM staff_users WHERE role='supervisor' AND active=1 ORDER BY id LIMIT 1").fetchone()
                if not reviewer or not supervisor:
                    db.execute("UPDATE ticket_outbox SET due=? WHERE id=?", (now + 60, outbox))
                    return None
                payload = (ref, [reviewer[0], supervisor[0]])
            else:
                if not self.telegram:
                    db.execute("UPDATE ticket_outbox SET due=? WHERE id=?", (now + 30, outbox))
                    return None
                approver = db.execute("SELECT role FROM staff_users WHERE id=? AND active=1", (current["approved_by"],)).fetchone()
                body = current_reply(db, self.vault, current)
                allowed = (current["status"] == "queued" and current["revision"] == revision == current["approved_revision"]
                           and current["approved_at"] is not None and approver and approver[0] in {"operations", "supervisor"}
                           and current["bot"] == self.telegram.namespace and current["sealed_chat"]
                           and body and (body == GENERIC_REPLY or may_disclose(db, current))
                           and not (current["draft_mock"] and self.telegram.endpoint.hostname not in
                                    {"127.0.0.1", "localhost", "::1", "host.docker.internal"}))
                try:
                    if allowed:
                        safe_reply(body)
                except WorkflowError:
                    allowed = False
                if not allowed:
                    db.execute("UPDATE ticket_outbox SET state='cancelled',note='approval_or_scope_changed' WHERE id=?", (outbox,))
                    db.execute("""UPDATE tickets SET status='manual',reason='approval_or_scope_changed',
                                  approved_revision=NULL,approved_by=NULL,approved_at=NULL WHERE id=? AND status='queued'""", (ref,))
                    audit(db, "reply_blocked", ticket=ref, revision=revision, now=now)
                    return None
                if (limited(db, f"outbound-bot:{current['bot']}", 20, 1, now) or
                        limited(db, f"outbound-chat:{current['bot']}:{current['chat']}", 1, 1, now)):
                    db.execute("UPDATE ticket_outbox SET due=? WHERE id=?", (now + 1, outbox))
                    return None
                payload = (self.vault.unseal(current["sealed_chat"]), body)
                db.execute("UPDATE tickets SET status='sending' WHERE id=?", (ref,))
            db.execute("UPDATE ticket_outbox SET state='sending',started=?,attempts=attempts+1 WHERE id=?", (now, outbox))
            audit(db, f"{kind}_sending", ticket=ref, revision=revision, now=now)
            return outbox, ref, kind, revision, attempts + 1, payload

    def deliver(self, now):
        claim = self.claim_delivery(now)
        if not claim:
            return 0
        outbox, ref, kind, revision, attempts, payload = claim
        try:
            transport = self.telegram if kind == "reply" else self.mailer
            result = transport.send(*payload) if transport else Delivery("retry", "smtp_unavailable", delay=30)
        except (OSError, ValueError):
            result = Delivery("uncertain", "transport_interrupted")
        state = "pending" if result.state == "retry" and attempts < MAX_ATTEMPTS else (
            "failed" if result.state == "retry" else result.state)
        with open_store(self.directory) as db:
            if not db.execute("""UPDATE ticket_outbox SET state=?,due=?,note=? WHERE id=? AND state='sending'""",
                              (state, self.clock() + max(result.delay, 2 ** attempts), result.reason, outbox)).rowcount:
                return 0
            if kind == "reply":
                status = {"sent": "sent", "pending": "queued", "uncertain": "uncertain", "failed": "failed"}[state]
                db.execute("UPDATE tickets SET status=?,send_result=?,reason=? WHERE id=?",
                           (status, result.message_id, None if state == "sent" else result.reason, ref))
            audit(db, f"{kind}_{state}", ticket=ref, revision=revision, detail=result.reason, now=self.clock())
        return 1

    def refresh_index(self, now):
        with open_store(self.directory) as db:
            if not db.execute("""UPDATE staff_jobs SET state='working',started=? WHERE name='reindex' AND state='pending'""", (now,)).rowcount:
                return 0
        state = "done"
        try:
            if not self.settings.company_files_dir:
                raise ValueError("Company sources are unavailable.")
            vault = self.vault
            vault.entries.clear()
            entries, metadata = build_index(self.settings.company_files_dir, self.settings.scenario_date, vault,
                                            LocalE5(self.settings.embedding_model_dir))
            with open_store(self.directory) as db:
                save_index(db, entries, metadata, vault, self.settings.retention_days)
        except Exception:
            state = "failed"
        finally:
            self.vault.entries.clear()
        with open_store(self.directory) as db:
            db.execute("UPDATE staff_jobs SET state=?,note=? WHERE name='reindex' AND started=?",
                       (state, "check_sources_and_embedding_assets" if state == "failed" else None, now))
            audit(db, f"procedure_refresh_{state}", now=self.clock())
        return 1

    def cycle(self, wait=0):
        now = self.clock()
        with open_store(self.directory) as db:
            recover(db, now)
            expire_ticket_content(db, now, self.settings.retention_days)
        count = self.poll(now, wait)
        count += self.assess(self.clock())
        with open_store(self.directory) as db:
            count += queue_reminders(db, self.clock(), self.settings.review_reminder_minutes)
        count += self.deliver(self.clock())
        count += self.refresh_index(self.clock())
        return count
