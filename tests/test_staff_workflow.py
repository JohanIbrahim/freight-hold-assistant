"""End-to-end staff review against loopback Telegram and SMTP protocol simulators."""

import hashlib
import json
import os
import re
import secrets
import socketserver
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.fernet import Fernet

from src.freight_hold_assistant.config import load_settings
from src.freight_hold_assistant.harness import Provider
from src.freight_hold_assistant.privacy import Vault
from src.freight_hold_assistant.private_store import open_store, persist
from src.freight_hold_assistant.rag_corpus import POL02
from src.freight_hold_assistant.retrieval import build_index, save_index
from src.freight_hold_assistant.staff_web import app_factory
from src.freight_hold_assistant.ticket_store import GENERIC_REPLY, add_staff, fetch_ticket, initialize, pwd_hash
from src.freight_hold_assistant.ticket_worker import Worker, ingest_updates, queue_reminders, recover
from src.freight_hold_assistant.transports import Mailer, Telegram

import test_rag as fixtures


class TelegramFixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/getUpdates"):
            self.server.offsets.append(data["offset"])
            # Deliberately redeliver old updates to exercise application's durable deduplication.
            response = {"ok": True, "result": self.server.updates}
            code = 200
        elif self.path.endswith("/sendMessage"):
            self.server.deliveries.append(data)
            if self.server.rate_limit_once:
                self.server.rate_limit_once = False
                code, response = 429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 5}}
            else:
                code = 502 if self.server.uncertain else 200
                response = {"ok": True, "result": {"message_id": len(self.server.deliveries) + 100}}
        else:
            code, response = 404, {"ok": False, "error_code": 404}
        payload = json.dumps(response).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class SMTPFixture(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 local SMTP test\n")
        recipients = []
        while command := self.rfile.readline():
            name = command.upper()
            if name.startswith(b"EHLO"):
                self.wfile.write(b"250 local SMTP test\r\n")
            elif name.startswith(b"MAIL FROM"):
                recipients.clear()
                self.wfile.write(b"250 accepted\r\n")
            elif name.startswith(b"RCPT TO"):
                recipients.append(command.decode().strip())
                self.wfile.write(b"250 accepted\r\n")
            elif name.startswith(b"DATA"):
                self.wfile.write(b"354 end with period\r\n")
                body = []
                while line := self.rfile.readline():
                    if line == b".\r\n":
                        break
                    body.append(line)
                self.server.deliveries.append((recipients.copy(), b"".join(body)))
                self.wfile.write(b"250 queued\r\n")
            else:
                self.wfile.write(b"250 accepted\r\n")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="freight-workflow-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.directory = self.root / "state"
        company = self.root / "company"
        procedures, cases = company / "procedures", company / "closed_cases"
        for path in (self.directory, company, procedures, cases):
            path.mkdir()
        (procedures / "PROCEDURE_REGISTER.csv").write_text(
            "doc_code,version,title,effective_date,status,file\nPOL-02,4,Communication,2026-04-01,Current,policy.pdf\n", encoding="utf-8")
        (cases / "CASE_INDEX.csv").write_text("case_id,closed_date,direction,carrier,job_no,file\n", encoding="utf-8")
        policy = {num: item[0] for num, item in POL02.items()}
        fixtures.write_pdf(procedures / "policy.pdf", [["POL-02 version 4", *[f"{n} {clause}" for n, clause in policy.items()]]])
        hashes = {num: hashlib.sha256(clause.encode()).hexdigest()[:24] for num, clause in policy.items()}
        (self.root / ".env").write_text(f"COMPANY_FILES_DIR={company.as_posix()}\nPRIVATE_STATE_DIR={self.directory.as_posix()}\n", encoding="utf-8")
        with patch.dict(os.environ, {"COMPANY_FILES_DIR": str(company), "PRIVATE_STATE_DIR": str(self.directory)}):
            self.settings = load_settings(self.root)
        self.key = Fernet.generate_key().decode()
        self.vault = Vault(self.key)
        self.now = time.time()
        self.password = secrets.token_urlsafe(19)
        initialize(self.directory, self.vault)
        self.party = self.vault.token("party", "TEST-PARTY-ONE")
        self.other_party = self.vault.token("party", "TEST-PARTY-TWO")
        self.job = self.vault.token("job", "AB123456")
        self.source = "masked-example-evidence"
        evidence = [
            {"id": "party-one", "kind": "party", "party": self.party},
            {"id": "party-two", "kind": "party", "party": self.other_party},
            {"id": self.job, "kind": "job", "job": self.job, "owner_state": "verified", "party": self.party,
             "bl": self.vault.token("bl", "TEST88888888")},
            {"id": self.source, "kind": "tracker", "job": self.job, "facts": [{"code": "permit"}],
             "provenance": {"area": "exports", "file": "test-masked-file", "row": 3, "page": None}},
            {"id": "assessment-" + self.job, "kind": "assessment", "job": self.job, "causes": {
                "state": "supported", "primary": "permit", "current": [{"cause": "permit", "sources": [self.source]}]}},
        ]
        with open_store(self.directory) as db:
            self.users = {role: add_staff(db, username, username + "@example.invalid", role, pwd_hash(self.password))
                          for role, username in (("admin", "admin-test"), ("operations", "ops-test"), ("supervisor", "sup-test"))}
            self.other_user = add_staff(db, "ops-other", "other@example.invalid", "operations", pwd_hash(self.password))
            persist(db, evidence, self.vault, {}, self.settings.retention_days, now=datetime.now(timezone.utc))
        with patch("src.freight_hold_assistant.rag_corpus.POL02_HASHES", hashes):
            entries, metadata = build_index(company, self.settings.scenario_date, self.vault, fixtures.FakeEmbedder())
        self.assertTrue(metadata["policy"])
        with open_store(self.directory) as db:
            save_index(db, entries, metadata, self.vault, self.settings.retention_days)
        self.app = app_factory(self.settings, self.directory, self.vault, secrets.token_urlsafe(36), provider=Provider("mock"),
                               embedder=fixtures.FakeEmbedder(), clock=lambda: self.now)
        self.app.testing = True
        self.admin, self.ops, self.supervisor, self.other = (
            self.login(name) for name in ("admin-test", "ops-test", "sup-test", "ops-other"))
        self.telegram_server = self.server(HTTPServer(("127.0.0.1", 0), TelegramFixture))
        self.telegram_server.deliveries, self.telegram_server.updates, self.telegram_server.offsets = [], [], []
        self.telegram_server.uncertain = False
        self.telegram_server.rate_limit_once = False
        self.smtp_server = self.server(socketserver.TCPServer(("127.0.0.1", 0), SMTPFixture))
        self.smtp_server.deliveries = []
        self.telegram = Telegram(f"http://127.0.0.1:{self.telegram_server.server_port}", "synthetic-test-token")
        self.mailer = Mailer("127.0.0.1", self.smtp_server.server_address[1], "desk@example.invalid", "http://127.0.0.1:8845")
        self.link(50100, self.party)
        self.link(50300, self.other_party)

    def server(self, server):
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        thread.start()
        def cleanup():
            server.shutdown()
            thread.join(5)
            server.server_close()
        self.addCleanup(cleanup)
        return server

    def worker(self):
        return Worker(self.settings, self.directory, Vault(self.key), telegram=self.telegram, mailer=self.mailer,
                      provider=Provider("mock"), clock=lambda: self.now)

    def post(self, client, path, data=None):
        with client.session_transaction() as state:
            csrf = state["csrf"]
        return client.post(path, data={**(data or {}), "csrf": csrf})

    def login(self, username):
        client = self.app.test_client()
        self.assertEqual(client.get("/sign-in").status_code, 200)
        self.assertEqual(self.post(client, "/sign-in", {"username": username, "password": self.password}).status_code, 302)
        return client

    def link(self, number, party):
        self.assertEqual(self.post(self.admin, "/admin/links", {"chat": str(number), "party": party}).status_code, 302)

    def update(self, number, chat, text, *, message=None, mode="private"):
        return {"update_id": number, "message": {"message_id": message or number, "chat": {"id": chat, "type": mode}, "text": text}}

    def records(self):
        with open_store(self.directory) as db:
            return [fetch_ticket(db, row[0]) for row in db.execute("SELECT id FROM tickets ORDER BY telegram_message")]

    def action(self, client, ticket, action, revision=None, **fields):
        return self.post(client, f"/tickets/{ticket['id']}/{action}",
                         {"revision": ticket["revision"] if revision is None else revision, **fields})

    def test_simulator_approval_edit_send_generic_and_role_denials(self):
        self.telegram_server.updates = [
            self.update(30, 50100, "Why is AB123456 held?"),
            self.update(31, 50200, "Why is AB123456 held?"),
            self.update(32, 50300, "Why is AB123456 held?"),
            self.update(33, 50100, "I dispute the charge for AB123456."),
            self.update(34, 50100, "Ignored group", mode="group"),
            self.update(35, 50100, "Why is AB123456 held?", message=30),
        ]
        worker = self.worker()
        for step in range(5):
            self.now += 2
            worker.cycle()
        owned, unlinked, wrong, policy = self.records()
        self.assertTrue(owned["draft_mock"])
        self.assertEqual(owned["status"], "pending_review")
        for item, reason in ((unlinked, "sender_not_linked"), (wrong, "unclear_shipment_reference"), (policy, "money_complaint")):
            self.assertEqual((item["status"], item["reason"], item["revision"]), ("manual", reason, 0))
        self.assertIsNone(wrong["job"])
        self.assertIsNone(unlinked["job"])
        self.assertEqual(self.telegram_server.deliveries, [])
        self.assertIn(36, self.telegram_server.offsets)
        ref = owned["id"]
        self.assertEqual(self.admin.get(f"/tickets/{ref}").status_code, 403)
        self.assertEqual(self.action(self.admin, owned, "approve").status_code, 403)
        self.assertEqual(self.other.get(f"/tickets/{ref}/evidence/{self.source}").status_code, 404)
        self.assertEqual(self.ops.get(f"/tickets/{ref}/evidence/{self.source}").status_code, 200)
        self.assertEqual(self.action(self.ops, owned, "approve").status_code, 302)
        worker.cycle()
        self.assertFalse(self.telegram_server.deliveries)
        self.assertEqual(self.action(self.ops, owned, "edit", reply="The import permit is still pending.").status_code, 302)
        changed = self.records()[0]
        self.assertIsNone(changed["approved_revision"])
        self.assertEqual(self.action(self.ops, changed, "reply").status_code, 409)
        self.assertEqual(self.action(self.ops, changed, "approve", revision=1).status_code, 409)
        self.assertEqual(self.action(self.supervisor, changed, "approve").status_code, 302)
        self.assertEqual(self.action(self.ops, changed, "reply").status_code, 302)
        self.worker().cycle()
        self.worker().cycle()
        self.assertEqual(self.telegram_server.deliveries, [{"chat_id": 50100, "text": "The import permit is still pending."}])
        self.assertEqual(self.records()[0]["status"], "sent")
        self.assertEqual(self.records()[0]["approved_by"], self.users["supervisor"])
        # The second Operations account owns the unlinked ticket. Only the exact generic reply can be prepared.
        self.assertEqual(self.action(self.other, unlinked, "edit", reply="This shipment exists.").status_code, 409)
        self.assertEqual(self.action(self.other, unlinked, "generic").status_code, 302)
        unlinked = self.records()[1]
        self.assertEqual(self.action(self.other, unlinked, "reply").status_code, 409)
        self.assertEqual(self.action(self.other, unlinked, "approve").status_code, 302)
        self.assertEqual(self.action(self.other, unlinked, "reply").status_code, 302)
        self.worker().cycle()
        self.assertEqual(self.telegram_server.deliveries[-1], {"chat_id": 50200, "text": GENERIC_REPLY})
        self.assertIn(b"Audit activity", self.supervisor.get("/audit").data)
        self.assertEqual(self.ops.get("/audit").status_code, 403)

    def test_restart_reminder_boundary_and_uncertain_delivery(self):
        self.telegram_server.updates = [self.update(40, 50100, "Why is AB123456 held?")]
        self.worker().cycle()
        record = self.records()[0]
        self.assertEqual(record["status"], "pending_review")
        self.now = record["review_since"] + 120 * 60
        self.worker().cycle()
        self.assertFalse(self.smtp_server.deliveries)
        self.now += 1
        self.assertEqual(self.ops.get("/api/pending").json["overdue"], 1)
        self.assertIn(record["id"].encode(), self.supervisor.get("/tickets?view=overdue").data)
        self.worker().cycle()
        self.worker().cycle()
        self.assertEqual(len(self.smtp_server.deliveries), 1)
        recipients, mail = self.smtp_server.deliveries[0]
        self.assertEqual(len(recipients), 2)
        self.assertIn("ops-test@example.invalid", recipients[0])
        self.assertIn("sup-test@example.invalid", recipients[1])
        self.assertIn(record["id"].encode(), mail)
        self.assertNotIn(b"50100", mail)
        self.assertNotIn(b"AB123456", mail)
        self.assertEqual(self.action(self.ops, record, "approve").status_code, 302)
        self.assertEqual(self.action(self.ops, record, "reply").status_code, 302)
        self.telegram_server.uncertain = True
        self.worker().cycle()
        self.assertEqual(self.records()[0]["status"], "uncertain")
        self.now += 90
        self.worker().cycle()
        self.assertEqual(len(self.telegram_server.deliveries), 1)
        self.assertEqual(len(self.smtp_server.deliveries), 1)

    def test_read_only_assistant_and_link_revocation_before_send(self):
        self.telegram_server.updates = [self.update(60, 50100, "Why is AB123456 held?")]
        self.worker().cycle()
        record = self.records()[0]
        self.assertIn(record["id"].encode(), self.post(self.ops, "/assistant", {"mode": "tickets", "question": record["id"]}).data)
        self.assertNotIn(record["id"].encode(), self.post(self.other, "/assistant", {"mode": "tickets", "question": record["id"]}).data)
        self.assertIn(b"require an Operations or Supervisor", self.post(self.admin, "/assistant", {"mode": "tickets", "question": record["id"]}).data)
        assistant = self.post(self.ops, "/assistant", {"mode": "procedure", "question": "human approval before sending"})
        citation = re.search(rb'href="(/citation/[^" ]+)"', assistant.data)
        self.assertIsNotNone(citation)
        link = citation[1].decode()
        self.assertEqual(self.app.test_client().get(link).status_code, 302)
        self.assertEqual(self.ops.get(link).mimetype, "application/pdf")
        self.assertEqual(self.ops.get(link.rsplit("/", 1)[0] + "/99").status_code, 404)
        self.assertEqual(self.post(self.ops, "/admin/procedures", {"action": "suspend", "code": "POL-02"}).status_code, 403)
        self.assertEqual(self.post(self.admin, "/admin/procedures", {"action": "suspend", "code": "POL-02"}).status_code, 302)
        self.assertEqual(self.ops.get(link).status_code, 404)
        self.assertEqual(self.post(self.admin, "/admin/procedures", {"action": "restore", "code": "POL-02"}).status_code, 302)
        self.assertEqual(self.ops.get(link).status_code, 200)
        self.assertEqual(self.records()[0]["status"], "pending_review")
        self.assertEqual(self.action(self.ops, record, "approve").status_code, 302)
        self.assertEqual(self.action(self.ops, record, "reply").status_code, 302)
        self.link(50100, self.other_party)
        self.worker().cycle()
        self.assertFalse(self.telegram_server.deliveries)
        self.assertEqual(self.records()[0]["status"], "manual")
        self.assertEqual(self.ops.get(f"/tickets/{record['id']}/evidence/{self.source}").status_code, 404)
        self.assertEqual(self.ops.post(f"/tickets/{record['id']}/approve").status_code, 403)

    def test_telegram_rate_limit_retries_only_after_explicit_refusal(self):
        self.telegram_server.updates = [self.update(70, 50100, "Why is AB123456 held?")]
        self.worker().cycle()
        record = self.records()[0]
        self.assertEqual(self.action(self.ops, record, "approve").status_code, 302)
        self.assertEqual(self.action(self.ops, record, "reply").status_code, 302)
        self.telegram_server.rate_limit_once = True
        self.worker().cycle()
        self.assertEqual(self.records()[0]["status"], "queued")
        self.worker().cycle()
        self.assertEqual(len(self.telegram_server.deliveries), 1)
        self.now += 5
        self.worker().cycle()
        self.worker().cycle()
        self.assertEqual(len(self.telegram_server.deliveries), 2)
        self.assertEqual(self.records()[0]["status"], "sent")

    def test_concurrent_intake_pending_reads_and_delivery(self):
        updates = [self.update(400 + i, 50100, "Why is AB123456 held?") for i in range(8)]
        cookie_name = self.app.config["SESSION_COOKIE_NAME"]
        cookie = self.ops.get_cookie(cookie_name).value

        def intake(_):
            with open_store(self.directory) as db:
                return ingest_updates(db, Vault(self.key), self.telegram.namespace, updates, self.now)

        def read_pending(_):
            with self.app.test_client() as client:
                client.set_cookie(cookie_name, cookie)
                return client.get("/api/pending").status_code

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            writes = [pool.submit(intake, i) for i in range(8)]
            reads = [pool.submit(read_pending, i) for i in range(16)]
            self.assertEqual(sum(item.result() for item in writes), 8)
            self.assertEqual([item.result() for item in reads], [200] * 16)
        self.assertEqual(len(self.records()), 8)
        for _ in range(8):
            self.worker().assess(self.now)
        record = self.records()[0]
        self.assertEqual(self.action(self.ops, record, "approve").status_code, 302)
        self.assertEqual(self.action(self.ops, record, "reply").status_code, 302)
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(lambda _: self.worker().deliver(self.now), range(8))), 1)
        self.assertEqual(len(self.telegram_server.deliveries), 1)
        print(f"audit_load duplicate_update_attempts=64 unique=8 reads=16 delivery_workers=8 sends=1 "
              f"workflow_ms={(time.perf_counter() - started) * 1000:.2f}")

    def test_worker_crash_quarantines_claimed_reply_and_reassignment_scopes_access(self):
        self.telegram_server.updates = [self.update(80, 50100, "Why is AB123456 held?")]
        self.worker().cycle()
        record = self.records()[0]
        self.assertEqual(self.action(self.ops, record, "reassign", reviewer=self.other_user).status_code, 403)
        self.assertEqual(self.action(self.supervisor, record, "reassign", reviewer=self.other_user).status_code, 302)
        self.assertEqual(self.ops.get(f"/tickets/{record['id']}").status_code, 404)
        self.assertEqual(self.other.get(f"/tickets/{record['id']}").status_code, 200)
        self.assertEqual(self.action(self.supervisor, record, "approve").status_code, 302)
        self.assertEqual(self.action(self.other, record, "reply").status_code, 302)
        self.assertIsNotNone(self.worker().claim_delivery(self.now))
        self.assertEqual(self.records()[0]["status"], "sending")
        self.now += 76
        self.worker().cycle()
        self.assertEqual(self.records()[0]["status"], "uncertain")
        self.assertEqual(self.telegram_server.deliveries, [])


if __name__ == "__main__":
    unittest.main()
