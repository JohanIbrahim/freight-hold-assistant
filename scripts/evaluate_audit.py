"""Emit counts only. Model, OCR and index captures are confined to process memory."""

import argparse
import io
import json
import re
import sys
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from cryptography.fernet import Fernet
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

from src.freight_hold_assistant.citations import page_bytes
from src.freight_hold_assistant.config import load_settings
from src.freight_hold_assistant.demurrage import Tariff, Tier, calculate
from src.freight_hold_assistant.documents import OCR
from src.freight_hold_assistant.harness import Harness, Provider
from src.freight_hold_assistant.ingestion import Ingestion
from src.freight_hold_assistant.privacy import Vault
from src.freight_hold_assistant.private_store import open_store, persist
from src.freight_hold_assistant.rag_corpus import Chunk
from src.freight_hold_assistant.rag_mask import project
from src.freight_hold_assistant.retrieval import LocalE5, build_index, rank, save_index
from src.freight_hold_assistant.shipment import summarize

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from holdout_labels import RETRIEVAL, SHIPMENTS

AS_OF = date(2026, 11, 20)
KEEP = {"private": 30, "log": 7, "index": 30, "vault": 30}
CANARY = "QuasarAmberAuditProbe"
MARKERS = (CANARY.lower().encode(), b"991205-02-0991", b"canary@example.invalid",
           b"data:image/", b"ivborw0kggo", b"/image", b".png", b".jpg")


def clean(value):
    data = json.dumps(value, default=str).lower().encode()
    return not any(marker in data for marker in MARKERS)


def elapsed(start):
    return round((perf_counter() - start) * 1000, 2)


class MeteredEmbedding(LocalE5):
    def __init__(self, directory):
        super().__init__(directory)
        self.usage = Counter()
        self.payloads = []

    def encode(self, texts, *, query=False):
        self.payloads.extend(texts)
        prefix = "query: " if query else "passage: "
        group = "query" if query else "passage"
        self.usage[group + "_inputs"] += len(texts)
        self.usage[group + "_tokens"] += sum(sum(item.attention_mask) for item in
                                             self.tokenizer.encode_batch([prefix + item for item in texts]))
        return super().encode(texts, query=query)


class CapturedProvider(Provider):
    def __init__(self, mode, model):
        super().__init__(mode, model, timeout=45)
        self.payloads = []
        self.outputs = []
        self.usage = Counter()

    def complete(self, prompt, data):
        self.payloads.append((prompt, data))
        group = data["mode"]
        self.usage[group + "_calls"] += 1
        result = super().complete(prompt, data)
        self.outputs.append(result.content)
        if result.tokens_in is not None and result.tokens_out is not None:
            self.usage[group + "_reported_calls"] += 1
            self.usage[group + "_input_tokens"] += result.tokens_in
            self.usage[group + "_output_tokens"] += result.tokens_out
        return result


def setup_exports(exports):
    for folder in ("emails", "documents"):
        (exports / folder).mkdir(parents=True)
    rows = []
    for i, (job, direction, primary, other, *_labels) in enumerate(SHIPMENTS):
        rows.append(f"{job:11}{direction} {'Synthetic Audit Co':22}{'DEMO'+str(430001+i):21}"
                    f" {'Example vessel':18}23.11.2026 OPN")
        for piece, text in enumerate(filter(None, (primary, other))):
            (exports / "emails" / f"{i}-{piece}.eml").write_text(
                f"From: canary@example.invalid\nSubject: {job}\nDate: Thu, 19 Nov 2026 09:00:00 +0800\n\n"
                f"{text}\n{CANARY}\n", encoding="utf-8")
    (exports / "LEGACY_JOB_LIST.txt").write_text("\n".join(rows), encoding="utf-8")
    (exports / "SE16_PTYMST.txt").write_text(
        "PARTYID\tNAME\nZZAUDIT\tSynthetic Audit Co\n", encoding="utf-8")
    pages = []
    for lines, angle in (
        ("Bill of Lading\nJob: IM410271\nConsignee: Synthetic Audit Co\nGross weight: 1,200 kg\nQuantity: 7 cartons", 0),
        ("Packing List\nJob: IM410271\nConsignee: Synthetic Audit Co\nGross weight: 1.2 tonnes\nQuantity: 8 cartons", 270),
        ("Identity Card\n991205-02-0991\n" + CANARY, 180),
        ("K2 declaration\nJob: EX790432\nGross weight: 900 kg\nQuantity: 9 boxes", 0),
    ):
        image = Image.new("L", (1100, 840), 230)
        ImageDraw.Draw(image).multiline_text((55, 55), lines, fill=122,
                                              font=ImageFont.load_default(size=42), spacing=32)
        pages.append(image.rotate(angle, expand=True, fillcolor=230))
    pages.append(Image.new("L", (1100, 840), 255))
    pages[0].save(exports / "documents" / (CANARY + "-bundle.pdf"), save_all=True, append_images=pages[1:])


def score_shipments(exports, company, vault, ocr):
    started = perf_counter()
    rows, _ = Ingestion(exports, company, vault, AS_OF, ocr).run()
    assessments = {row["job"]: row for row in summarize(rows, AS_OF, (), {}, False)}
    times = {"synthetic_ingestion_and_assessment_ms": elapsed(started)}
    metrics = Counter()
    for job, direction, _, other, state, primary in SHIPMENTS:
        token = vault.opaque("job", job)
        assessment = assessments[token]
        cause = assessment["causes"]
        sources = {row["id"]: row for row in rows if row["job"] == token and row["kind"] == "email"}
        group = cause["conflicts"] if other else cause["current"]
        metrics["cause_total"] += 1
        metrics["cause_correct"] += (cause["state"], cause["primary"]) == (state, primary)
        metrics["evidence_total"] += 1
        metrics["evidence_correct"] += ({source for item in group for source in item["sources"]} ==
                                        (set(sources) if state != "missing_evidence" else set()))
        metrics["direction_correct"] += any(row["kind"] == "job" and row["job"] == token and
                                            row["direction"] == {"I": "import", "E": "export"}[direction] for row in rows)
    docs = [row for row in rows if row["kind"] == "shipment_pdf"]
    metrics["ocr_pages"] = sum(row["method"] == "ocr" for row in docs)
    metrics["bundle_parts"] = len({row["bundle_part"] for row in docs})
    metrics["restricted_pages"] = sum("restricted_identity_document" in row.get("flags", ()) for row in docs)
    metrics["weak_pages"] = sum("low_confidence" in row.get("flags", ()) for row in docs)
    actual = {item["field"] for item in assessments[vault.opaque("job", SHIPMENTS[0][0])]["mismatches"]["issues"]}
    expected = {"quantity"}
    metrics.update(mismatch_tp=len(actual & expected), mismatch_fp=len(actual - expected), mismatch_fn=len(expected - actual))
    tariff = Tariff(3, 2, (Tier(2, Decimal(33), Decimal(51)), Tier(None, Decimal(72), Decimal(102))))
    ddl = (("import_combined", 40, 3, 0, 0), ("import_combined", 40, 6, 3, 204),
           ("export_detention", 20, 4, 2, 66), ("export_detention", 20, 5, 3, 138),
           ("export_storage", 20, 4, 0, 0), ("export_storage", 20, 6, 2, 60))
    metrics["dd_total"] = len(ddl)
    for kind, size, days, chargeable, amount in ddl:
        charge = calculate(kind, size, AS_OF, AS_OF + timedelta(days=days), tariff)
        metrics["dd_correct"] += (charge.chargeable_days, charge.amount) == (chargeable, Decimal(amount))
    return rows, assessments, metrics, times


def evaluate(settings, mode, model):
    company = settings.company_files_dir
    if company is None:
        raise SystemExit("Configure COMPANY_FILES_DIR before running the audit.")
    vault = Vault(Fernet.generate_key().decode())
    embed = MeteredEmbedding(settings.embedding_model_dir)
    provider = CapturedProvider(mode, model)
    ocr = OCR(settings.tesseract, settings.pdf_renderer, settings.ocr_languages)
    if not ocr.ready:
        raise SystemExit("Configure Tesseract and Poppler before running the audit.")
    with TemporaryDirectory(prefix="freight-audit-") as tmp:
        state = Path(tmp).resolve()
        exports = state / "exports"
        setup_exports(exports)
        synthetic_company = state / "company"
        synthetic_company.mkdir()
        rows, assessments, metrics, times = score_shipments(exports, synthetic_company, vault, ocr)
        started = perf_counter()
        stored, metadata = build_index(company, AS_OF, vault, embed)
        times["local_index_ms"] = elapsed(started)
        indexed = [json.loads(payload) for _, payload in stored]
        pairs = [(Chunk(**entry["chunk"]), entry["vector"]) for entry in indexed]
        comparisons = {}
        for method, encoder in (("semantic", embed), ("keyword", None)):
            tally = Counter()
            misses = []
            started = perf_counter()
            for number, (language, question, expected) in enumerate(RETRIEVAL, 1):
                hits = [hit.chunk.document for hit in rank(pairs, project(question), embedder=encoder,
                        minimum_score=settings.rag_min_score, kind="procedure", grounds=True, limit=3)]
                tally[language + "_answerable"] += expected is not None
                tally[language + "_hit1"] += expected is not None and hits[:1] == [expected]
                tally[language + "_hit3"] += expected is not None and expected in hits
                if expected is None:
                    tally["no_match_total"] += 1
                    tally["no_match_correct"] += not hits
                if (expected not in hits if expected else bool(hits)):
                    misses.append(number)
            comparisons[method] = {"counts": dict(tally), "miss_rows": misses, "ms": elapsed(started)}
        outputs = []
        with open_store(state, create=True) as db:
            persist(db, [*rows, *assessments.values()], vault, {}, KEEP)
            save_index(db, stored, metadata, vault, KEEP)
            app = Harness(db, company, AS_OF, vault, provider, embed, attempts=1)
            for job, _, _, _, expected, _ in SHIPMENTS:
                token = vault.opaque("job", job)
                record = next(row for row in rows if row["job"] == token and row["kind"] == "job")
                if record["owner_state"] != "verified":
                    raise ValueError("Audit fixture must verify synthetic customer ownership.")
                sources = {row["id"] for row in rows if row["job"] == token}
                started = perf_counter()
                result = app.draft("Why is the shipment held?\n" + CANARY + " canary@example.invalid",
                                   chat="local-test", job=record, contacts=[{"chat": "local-test", "party": record["party"]}],
                                   assessment=assessments[token], evidence_ids=sources)
                times.setdefault("customer_ms", []).append(elapsed(started))
                outputs.append(result)
                metrics["decision_total"] += 1
                metrics["decision_correct"] += bool(result["draft"]) == (expected == "supported")
                for claim in result.get("claims", ()):
                    metrics["claims_checked"] += 1
                    metrics["unsupported_claims"] += not set(claim.get("evidence", ())) <= sources
            for question in (RETRIEVAL[0][1], RETRIEVAL[3][1], "What happened in a case involving an import permit?"):
                started = perf_counter()
                result = app.ask(question + "\n" + CANARY + " canary@example.invalid")
                times.setdefault("staff_question_ms", []).append(elapsed(started))
                outputs.append(result)
                for claim in result.get("claims", ()):
                    cite = claim["citation"]
                    metrics["citation_total"] += 1
                    ref, page = re.search(r"citation/(rag-[0-9a-f]+)/page/(\d+)", cite["link"]).groups()
                    pdf = page_bytes(db, app.resolver, company, AS_OF, ref, int(page), authorised=True)
                    chunk = next(chunk for chunk, _ in pairs if chunk.id == ref)
                    metrics["citation_valid"] += (len(PdfReader(io.BytesIO(pdf)).pages) == 1 and cite["page"] == chunk.page
                                                  and cite["version"] == chunk.version and cite["section"] == chunk.section)
            log = [json.loads(row[0]) for row in db.execute("SELECT summary FROM run_log")]
        surfaces = {"masked_evidence": rows, "embeddings": embed.payloads, "index": indexed, "model_input": provider.payloads,
                    "model_output": provider.outputs, "answer_output": outputs, "usage_log": log}
        privacy = {name: {"samples": len(items), "marked_leaks": sum(not clean(item) for item in items)}
                   for name, items in surfaces.items()}
    return {"provider": mode, "model": model if mode == "ollama" else None, "holdout": dict(metrics),
            "embedding_usage": dict(embed.usage), "generation_usage": dict(provider.usage),
            "decisions": [result["status"] for result in outputs],
            "outcomes": [entry["outcome"] for entry in log if "outcome" in entry],
            "retrieval": comparisons, "timing_ms": times, "privacy": privacy}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["mock", "disabled", "ollama"], default="disabled")
    parser.add_argument("--model", default="llama3.1:8b")
    args = parser.parse_args()
    print(json.dumps(evaluate(load_settings(), args.provider, args.model), sort_keys=True))
