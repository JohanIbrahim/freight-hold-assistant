"""Configure, ingest and inspect the local freight evidence store."""

import argparse
import json
import os
import re
import sqlite3
import sys

from .config import PROJECT_ROOT, ConfigurationError, load_settings
from .storage import initialize_database


def private_directory(settings):
    from .private_store import validate_state_dir

    if settings.private_state_dir is None:
        raise ConfigurationError("Configure PRIVATE_STATE_DIR for local ingestion storage.")
    excluded = (PROJECT_ROOT, *(p for p in (settings.exports_dir, settings.company_files_dir) if p))
    if settings.exports_dir and settings.company_files_dir:
        excluded += (settings.exports_dir.parent if settings.exports_dir.parent == settings.company_files_dir.parent
                     else settings.exports_dir,)
    validate_state_dir(settings.private_state_dir, excluded)
    return settings.private_state_dir


def local_vault():
    from .privacy import Vault

    key = os.environ.get("FREIGHT_VAULT_KEY", "")
    try:
        return Vault(key)
    except ValueError:
        raise ConfigurationError("Set FREIGHT_VAULT_KEY to a valid local Fernet key.") from None


def ingest(settings, counts_only=False):
    from cryptography.fernet import Fernet

    from .documents import OCR
    from .ingestion import Ingestion
    from .private_store import open_store, persist
    from .privacy import Vault
    from .shipment import summarize

    if not settings.exports_dir or not settings.company_files_dir:
        raise ConfigurationError("Configure EXPORTS_DIR and COMPANY_FILES_DIR before ingesting.")
    exports, company = settings.exports_dir, settings.company_files_dir
    if exports == company or exports.is_relative_to(company) or company.is_relative_to(exports):
        raise ConfigurationError("Configure separate permitted source directories.")
    directory = None if counts_only else private_directory(settings)
    vault = Vault(Fernet.generate_key().decode("ascii")) if counts_only else local_vault()
    ocr = OCR(settings.tesseract, settings.pdf_renderer, settings.ocr_languages)
    app = Ingestion(exports, company, vault, settings.scenario_date, ocr)
    rows, summary = app.run()
    carrier_names = {vault.token("carrier", code): code for code in app.carrier_codes}
    assessments = list(summarize(rows, settings.scenario_date, app.tariffs, carrier_names,
                                 bool(summary["applicable_policy_versions"])))
    summary["shipment_assessments"] = len(assessments)
    summary["documents_linked"] = sum(row["kind"] == "shipment_pdf" and bool(row["job"]) for row in rows)
    summary["d_and_d_calculated"] = sum(bool(entry["calculation"]) for row in assessments
                                        for container in row["d_and_d"]["containers"] for entry in container["charges"])
    if directory is not None:
        with open_store(directory, create=True) as db:
            persist(db, [*rows, *assessments], vault, summary, settings.retention_days)
    print(json.dumps(summary, sort_keys=True))


def query(settings):
    from .private_store import open_store, purge

    directory = private_directory(settings)
    vault = local_vault()
    reference = sys.stdin.readline(128)
    with open_store(directory) as db:
        vault.verify_store_key(db)
        purge(db, settings.retention_days)
        job = lookup_job(db, vault, reference)
        assessment = (db.execute("SELECT payload FROM evidence WHERE kind = 'assessment' AND job = ?", (job,)).fetchone()
                      if job else None)
        if not assessment:
            print("No unique shipment found.")
            return
        result = json.loads(assessment[0])
        result["evidence"] = [json.loads(locator) for locator, in db.execute("""SELECT
            json_object('id', id, 'source', kind, 'provenance', json_extract(payload, '$.provenance'))
            FROM evidence WHERE job = ? AND kind <> 'assessment' ORDER BY kind, id""", (job,))]
        print(json.dumps(result))


def lookup_job(db, vault, reference):
    from .shipment import resolve_job

    return resolve_job(db, vault, reference)


def delete(settings, categories, erase):
    from .private_store import open_store, purge

    with open_store(private_directory(settings)) as db:
        summary = purge(db, settings.retention_days, categories=categories, erase=erase)
    print(json.dumps(summary, sort_keys=True))


def rag_command(settings, args):
    from dataclasses import asdict

    from .citations import CitationResolver, citation_server
    from .harness import Harness, Provider
    from .private_store import open_store, purge
    from .retrieval import NO_MATCH, IndexUnavailable, LocalE5, build_index, save_index, search

    company = settings.company_files_dir
    if not company:
        raise ConfigurationError("Configure COMPANY_FILES_DIR for retrieval.")
    as_of = settings.scenario_date
    directory = None if getattr(args, "counts_only", False) else private_directory(settings)
    if directory is None:
        from cryptography.fernet import Fernet
        from .privacy import Vault

        vault = Vault(Fernet.generate_key().decode("ascii"))
    else:
        vault = local_vault()
    if args.command == "serve-citations":
        with citation_server(directory, company, as_of, vault, settings.citation_port,
                             os.environ.get("CITATION_ACCESS_TOKEN", ""), settings.retention_days) as server:
            print(f"Staff citation viewer listening at http://127.0.0.1:{settings.citation_port}.", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return
    embedder = None
    if args.command in {"rag-index", "rag-ask"} or (args.command == "rag-search" and args.method == "semantic"):
        try:
            embedder = LocalE5(settings.embedding_model_dir)
        except Exception as error:
            # The ONNX runtime exposes several backend-specific errors. Keep model/local paths out of CLI diagnostics.
            if args.command != "rag-ask":
                raise ConfigurationError("Local embedding assets are missing or could not be loaded.") from error
    if args.command == "rag-index":
        entries, metadata = build_index(company, as_of, vault, embedder)
        if directory is not None:
            with open_store(directory, create=True) as db:
                purge(db, settings.retention_days)
                save_index(db, entries, metadata, vault, settings.retention_days)
        print(json.dumps(metadata["counts"], sort_keys=True))
        return

    question = sys.stdin.read(12001).strip()
    if not question or len(question) > 12000:
        raise ConfigurationError("Provide a nonempty question or draft request on stdin.")
    create = args.command in {"rag-ask", "rag-draft"}
    with open_store(directory, create=create) as db:
        purge(db, settings.retention_days)
        vault.verify_store_key(db, create=create)
        if args.command == "rag-search":
            try:
                _, hits = search(db, company, as_of, question, embedder=embedder, kind=args.kind,
                                 minimum_score=settings.rag_min_score)
                resolver = CitationResolver(company, vault, settings.citation_port)
                results = []
                for entry in hits:
                    try:
                        citation = resolver.citation(db, entry.chunk, authorised=True)
                        quality = resolver.case_quality(db, entry.chunk, authorised=True)
                    except IndexUnavailable:
                        continue
                    results.append({"citation": asdict(citation), "score": round(entry.score, 5),
                                    "historical_only": entry.chunk.kind == "case",
                                    "quality_flags": sorted({item["flag"] for item in quality}), "quality_review": quality})
                output = {"method": args.method, "matches": results, "message": None if results else NO_MATCH}
            except IndexUnavailable as error:
                output = {"method": args.method, "matches": [], "reason": str(error)}
        else:
            provider = Provider(settings.ai_provider, settings.ai_model, settings.ai_base_url, settings.ai_timeout,
                                os.environ.get("LOCAL_AI_API_KEY", ""))
            app = Harness(db, company, as_of, vault, provider, embedder, citation_port=settings.citation_port,
                          minimum_score=settings.rag_min_score, attempts=settings.ai_attempts, log_days=settings.retention_days["log"])
            output = app.ask(question, kind=args.kind) if args.command == "rag-ask" else draft_request(app, db, vault, question)
    print(json.dumps(output, ensure_ascii=True))


def draft_request(app, db, vault, question):
    from .parsing import CONTAINER, JOB

    request = json.loads(question)
    if (not isinstance(request, dict) or request.keys() != {"chat", "shipment", "message"} or
            not all(isinstance(request[key], str) for key in request)):
        raise ConfigurationError("Draft input must contain chat, shipment and message strings.")
    chat = vault.token("chat", request["chat"].strip())
    message = request["message"]
    reference = lookup_job(db, vault, request["shipment"])
    # A second recognized reference must resolve to precisely the same job.
    explicit = JOB.findall(message) + CONTAINER.findall(message)
    explicit += [item.rstrip(".") for item in re.findall(r"\b(?:b\s*/\s*l|bl|bill of lading|booking)\s*(?:no\.?|number|ref\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9./-]{5,34})", message, re.I)
                 if any(character.isdigit() for character in item)]
    if reference and any(lookup_job(db, vault, match) != reference for match in explicit):
        reference = None
    job_rows = (db.execute("SELECT payload FROM evidence WHERE kind = 'job' AND job = ?", (reference,)).fetchall()
                if reference else [])
    job = json.loads(job_rows[0][0]) if len(job_rows) == 1 else None
    contacts = [json.loads(row[0]) for row in db.execute("SELECT payload FROM evidence WHERE kind = 'contacts' AND json_extract(payload, '$.chat') = ?", (chat,))]
    assessment = db.execute("SELECT payload FROM evidence WHERE kind = 'assessment' AND job = ?", (reference,)).fetchone()
    ids = {row[0] for row in db.execute("SELECT id FROM evidence WHERE job = ? AND kind <> 'assessment'", (reference,))}
    return app.draft(message, chat=chat, job=job, contacts=contacts, assessment=json.loads(assessment[0]) if assessment else None,
                     evidence_ids=ids)


def staff_command(settings, args):
    import getpass
    import hmac
    import logging
    import time

    from .harness import Provider
    from .private_store import open_store
    from .ticket_store import WorkflowError, add_staff, initialize, pwd_hash, staff_fields

    directory = private_directory(settings)
    vault = local_vault()
    if args.command == "staff-bootstrap":
        try:
            username, email = staff_fields(args.username, args.email, "admin")
            password = getpass.getpass("Choose administrator password: ")
            if not hmac.compare_digest(password.encode(), getpass.getpass("Confirm administrator password: ").encode()):
                raise WorkflowError("The passwords differ.")
            encoded = pwd_hash(password)
            initialize(directory, vault)
            with open_store(directory) as db:
                add_staff(db, username, email, "admin", encoded, bootstrap=True)
        except WorkflowError as error:
            raise ConfigurationError(str(error)) from None
        print("Administrator account created.")
        return
    try:
        provider = Provider(settings.ai_provider, settings.ai_model, settings.ai_base_url, settings.ai_timeout,
                            os.environ.get("LOCAL_AI_API_KEY", ""))
        if args.command == "staff-serve":
            from .staff_web import app_factory

            secret = os.environ.get("STAFF_SESSION_SECRET", "")
            app = app_factory(settings, directory, vault, secret, provider=provider)
            logging.getLogger("werkzeug").setLevel(logging.ERROR)
            print(f"Freight Desk listening at http://127.0.0.1:{settings.staff_port}.", flush=True)
            app.run(host="127.0.0.1", port=settings.staff_port, threaded=True, use_reloader=False)
        else:
            from .ticket_worker import Worker
            from .transports import Mailer, Telegram

            token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
            telegram = Telegram(settings.telegram_api_base, token) if token else None
            public = settings.staff_public_url or f"http://127.0.0.1:{settings.staff_port}"
            mailer = Mailer(settings.smtp_host, settings.smtp_port, settings.smtp_from, public)
            initialize(directory, vault)
            worker = Worker(settings, directory, vault, telegram=telegram, mailer=mailer, provider=provider)
            if args.once:
                print(json.dumps({"work_items": worker.cycle()}))
            else:
                print("Ticket worker ready." if telegram else "Ticket worker ready. Telegram intake is disabled.", flush=True)
                while True:
                    worker.cycle(wait=4 if telegram else 0)
                    time.sleep(settings.worker_interval)
    except KeyboardInterrupt:
        return
    except ValueError as error:
        if str(error) in {"Set STAFF_SESSION_SECRET to a random secret of at least 32 characters.",
                          "Set a valid TELEGRAM_BOT_TOKEN.", "Use HTTPS or a local simulator API address.",
                          "Configure a valid SMTP sender and staff link.", "Use a loopback HTTP provider and a valid local model name."}:
            raise ConfigurationError(str(error)) from None
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Verify configuration without opening source records.")
    commands.add_parser("init-db", help="Initialize the original scaffold database.")
    ingestion = commands.add_parser("ingest", help="Build the local private snapshot. Output counts only.")
    ingestion.add_argument("--counts-only", action="store_true", help="Inspect locally without persisting the snapshot.")
    commands.add_parser("shipment", help="Look up a masked assessment by an identifier read from stdin.")
    retention = commands.add_parser("purge", help="Delete expired application rows or explicitly erase categories.")
    retention.add_argument("--category", action="append", choices=("private", "index", "vault", "log"))
    retention.add_argument("--erase-selected", action="store_true", help="Erase all rows of each named category.")
    indexing = commands.add_parser("rag-index", help="Build the local masked semantic index.")
    indexing.add_argument("--counts-only", action="store_true", help="Build embeddings in memory and return aggregate counts.")
    retrieval = commands.add_parser("rag-search", help="Search the local semantic index or keyword baseline. Read the question from stdin.")
    retrieval.add_argument("--method", choices=("semantic", "keyword"), default="semantic")
    staff = commands.add_parser("rag-ask", help="Generate a grounded staff answer. Read the question from stdin.")
    for command in (staff, retrieval):
        command.add_argument("--kind", choices=("all", "procedure", "case"), default="all")
    commands.add_parser("rag-draft", help="Evaluate a draft request from stdin. This command only prepares a review item.")
    commands.add_parser("serve-citations", help="Run the staff-only loopback PDF citation viewer.")
    bootstrap = commands.add_parser("staff-bootstrap", help="Create the first administrator with a locally prompted password.")
    bootstrap.add_argument("--username", required=True)
    bootstrap.add_argument("--email", required=True)
    commands.add_parser("staff-serve", help="Start the local authenticated staff interface.")
    worker = commands.add_parser("ticket-worker", help="Run Telegram intake, the delivery queue and review reminders.")
    worker.add_argument("--once", action="store_true", help="Process one iteration and return aggregate counts.")
    args = parser.parse_args()
    if args.command == "purge" and args.erase_selected and not args.category:
        retention.error("--erase-selected requires at least one --category.")

    try:
        settings = load_settings()
        if args.command == "init-db":
            initialize_database(PROJECT_ROOT)
            print("Application database ready.")
        elif args.command == "check":
            print(f"Scenario date: {settings.scenario_date}")
            print(f"Review reminder delay (minutes): {settings.review_reminder_minutes}")
            print(f"Exports directory configured: {settings.exports_dir is not None}")
            print(f"Company files directory configured: {settings.company_files_dir is not None}")
            print(f"Private state directory configured: {settings.private_state_dir is not None}")
        elif args.command == "ingest":
            ingest(settings, args.counts_only)
        elif args.command == "shipment":
            query(settings)
        elif args.command == "purge":
            delete(settings, args.category, args.erase_selected)
        elif args.command in {"staff-bootstrap", "staff-serve", "ticket-worker"}:
            staff_command(settings, args)
        else:
            rag_command(settings, args)
    except ConfigurationError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, RuntimeError, ValueError, LookupError, TypeError):
        print(f"The local {args.command} command failed. Check configuration and source or storage availability.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
