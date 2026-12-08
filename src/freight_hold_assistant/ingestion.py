"""Read permitted sources locally and construct a masked, provenance-bearing snapshot."""

import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from itertools import repeat
from pathlib import Path

from openpyxl import load_workbook
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .demurrage import current_rules
from .documents import fields, read_pages, split_bundle
from .parsing import CONTAINER, JOB, decimal, delimited, header, identifier, legacy_jobs, parse_date, party_name
from .privacy import ID_DOCUMENT, facts, mask_message

EXPORT_TABLES = {
    "containers": ("LEGACY_CONTAINER_LIST.csv", ";", "job"),
    "charges": ("LEGACY_CHARGES.csv", ";", "job"),
    "parties": ("SE16_PTYMST.txt", "\t", "partyid"),
    "customs": ("SE16_CUSREF.txt", "\t", "jobno"),
    "permits": ("SE16_PRMMST.txt", "\t", "jobno"),
    "tariffs": ("REF_carrier_free_time_and_tariff.csv", ",", "carrier_code"),
}
COMPANY_TABLES = {
    "procedures": ("procedures/PROCEDURE_REGISTER.csv", ",", "doc_code"),
    "cases": ("closed_cases/CASE_INDEX.csv", ",", "case_id"),
    "contacts": ("telegram_contacts.csv", ",", "chat_id"),
    "samples": ("sample_messages.csv", ",", "msg_id"),
}
TRACKER_JOB = {"job", "job_no"}
TRACKER_CONTAINER = ("container", "cntr_no", "cont")
TRACKER_BL = ("bl", "b_l_no", "booking_bl")
TRACKER_CUSTOMER = ("customer", "company", "consignee", "shipper")
STATUS = {"CLS", "OPN", "HLD", "BKD", "REL", "QRY", "APR", "PND", "SUB", "REJ",
          "CLOSED", "OPEN", "HOLD", "HELD", "PENDING", "RELEASED", "BOOKED"}
CHARGES = {"DEM", "DET", "STO", "CRD", "THC", "HAU", "CCF", "DOC", "OFR"}
FORM_TYPES = {"K1", "K2"}
PARTY_COLUMNS = {"name", "ptype", "country", "addr", "regno", "nric", "contact", "phone", "email"}
MAX_FILE_BYTES = 64 * 1024 * 1024


def permitted(root: Path, relative: str | Path) -> Path | None:
    candidate = root / relative
    try:
        if (candidate.resolve() == candidate and candidate.is_relative_to(root)
                and candidate.is_file() and candidate.stat().st_size <= MAX_FILE_BYTES):
            return candidate
    except (OSError, RuntimeError):
        pass
    return None


def enumerate_files(root: Path, directory: str, suffix: str):
    folder = root / directory
    if not folder.is_dir() or folder.resolve() != folder:
        return
    for candidate in sorted(folder.rglob(f"*{suffix}")):
        if file := permitted(root, candidate.relative_to(root)):
            yield file


def first(row: dict, names: tuple[str, ...]):
    return next((row[name] for name in names if row.get(name) not in (None, "")), "")


def iso(value):
    return value.isoformat() if value is not None else None


def number(value, **options):
    parsed = decimal(value, **options)
    return format(parsed, "f") if parsed is not None else None


def doc_measure(value: str, *, weight: bool) -> str | None:
    matched = re.fullmatch(r"\s*([\d.,]+)\s*([A-Za-z .]+)?\s*", value)
    if not matched:
        return None
    raw, unit = matched.groups()
    value = decimal(raw)
    unit = header(unit)
    if value is None or value < 0:
        return None
    if weight:
        if unit in {"t", "tonne", "tonnes", "mt"}:
            value *= 1000
        elif unit not in {"", "kg", "kgs", "kilogram", "kilograms"}:
            return None
        return f"{value.normalize():f}:kg"
    groups = {"package": {"package", "packages", "pkg", "pkgs", "bungkusan"},
              "carton": {"carton", "cartons", "ctn", "ctns"}, "piece": {"piece", "pieces", "pcs", "unit", "units"},
              "pallet": {"pallet", "pallets", "plt"}, "box": {"box", "boxes"}, "bag": {"bag", "bags"}}
    normalized = next((name for name, forms in groups.items() if unit in forms), "unspecified" if not unit else None)
    return f"{value.normalize():f}:{normalized}" if normalized else None


class Ingestion:
    def __init__(self, exports: Path, company: Path, vault, scenario_date, ocr):
        self.exports, self.company = exports, company
        self.vault, self.scenario_date, self.ocr = vault, scenario_date, ocr
        self.records = []
        self.counts = Counter()
        self.jobs = defaultdict(list)
        self.references = defaultdict(set)
        self.containers = set()
        self.container_refs = defaultdict(set)
        self.party_names = defaultdict(set)
        self.party_aliases = defaultdict(set)
        self.party_ids = set()
        self.owner_observations = defaultdict(set)
        self.owner_displays = defaultdict(list)
        self.carrier_codes = {}
        self.document_register = {}
        self.roots = {"exports": exports, "company": company}

    def run(self):
        exports = {kind: self.table(self.exports, definition) for kind, definition in EXPORT_TABLES.items()}
        company = {kind: self.table(self.company, definition) for kind, definition in COMPANY_TABLES.items()}
        self.load_parties(*exports["parties"])
        self.load_jobs()
        self.load_containers(*exports["containers"])
        self.load_tariffs(*exports["tariffs"], company["procedures"][1])
        self.load_operations(exports, company)
        self.load_tracker()
        self.load_owners()
        self.load_emails()
        self.load_pdfs()
        return self.records, dict(sorted(self.counts.items()))

    def table(self, root, definition):
        relative, delimiter, first_column = definition
        path = permitted(root, relative)
        if path is None:
            self.counts["missing_expected_file"] += 1
            return None, []
        return path, list(delimited(path, delimiter, first_column))

    def add(self, kind, path, *, job=None, row=None, sheet=None, page=None, item=None, **payload):
        root_type = "exports" if path.is_relative_to(self.exports) else "company"
        relative = path.relative_to(self.roots[root_type]).as_posix()
        source = self.vault.token("file", f"{root_type}/{relative}")
        sheet_ref = self.vault.token("sheet", f"{root_type}/{relative}/{sheet}", sheet) if sheet is not None else None
        rid = self.vault.token("evidence", f"{source}/{kind}/{row}/{sheet_ref}/{page}/{item}")
        provenance = {"file": source, "area": root_type, "row": row, "sheet": sheet_ref, "page": page}
        self.records.append({"id": rid, "kind": kind, "job": job, "provenance": provenance, **payload})
        self.counts[kind] += 1
        return rid

    def load_parties(self, path, rows):
        for line, row in rows:
            value = identifier(row["partyid"])
            if not value:
                continue
            party = self.vault.token("party", value, row["partyid"])
            self.party_ids.add(party)
            name = party_name(row.get("name"))
            self.party_names[name].add(party)
            if name:
                self.party_aliases[party].add(name)
            private = {key: self.vault.token(f"party_{key}", val) for key, val in row.items()
                       if key in PARTY_COLUMNS and val}
            self.add("party", path, row=line, party=party, fields=private)

    def owners_named(self, name):
        return self.party_names.get(party_name(name), set()) if name else set()

    def observe_owner(self, job, name, *, legacy=False):
        if job and name:
            self.owner_observations[job].update(self.owners_named(name))
            self.owner_displays[job].append((party_name(name), legacy and len(str(name)) >= 21))

    def load_jobs(self):
        path = permitted(self.exports, "LEGACY_JOB_LIST.txt")
        if path is None:
            raise ValueError("The legacy job report is required.")
        for line, row in legacy_jobs(path):
            job = self.vault.token("job", identifier(row["job"]), row["job"])
            self.jobs[identifier(row["job"])].append(job)
            self.references[identifier(row["bl"])].add(job)
            self.observe_owner(job, row["customer"], legacy=True)
            self.add("job", path, job=job, row=line, direction="import" if row["direction"] == "I" else "export",
                     bl=self.vault.token("bl", identifier(row["bl"]), row["bl"]),
                     status=row["status"] if row["status"] in STATUS else None,
                     planned=iso(parse_date(row["planned"])))
        if not self.jobs:
            raise ValueError("The legacy job report did not contain usable rows.")

    def known_job(self, value):
        jobs = set(self.jobs.get(identifier(value), ()))
        return next(iter(jobs)) if len(jobs) == 1 else None

    def load_containers(self, path, rows):
        for line, row in rows:
            raw_container = row.get("cntr_no", "")
            if not CONTAINER.fullmatch(raw_container):
                continue
            key = identifier(raw_container)
            container = self.vault.token("container", key, raw_container)
            job = self.known_job(row["job"])
            if job:
                self.references[key].add(job)
                self.container_refs[key].add((job, container))
                self.containers.add(key)
            size = int(row["sz"]) if row.get("sz") in {"20", "40"} else None
            dates = {col: iso(parse_date(row.get(col))) for col in ("disch", "gate_out", "gate_in", "empty_rtn")}
            self.add("container", path, row=line, job=job, container=container, size=size, dates=dates)

    def load_tariffs(self, path, rows, register):
        versions = current_rules(register, self.scenario_date) and self.verify_policy_files(register)
        self.counts["applicable_policy_versions"] = int(versions)
        for line, row in rows:
            code = identifier(row.get("carrier_code"))
            name = row.get("carrier", "")
            if code and name:
                self.carrier_codes[code] = name
            self.add("tariff_row", path, row=line, carrier=self.vault.token("carrier", code),
                     effective=iso(parse_date(row.get("valid_from"))),
                     import_free=number(row.get("import_combined_free_days")),
                     export_free=number(row.get("export_empty_detention_free_days")),
                     tier=number(row.get("tier_days")), rate20=number(row.get("rate_20ft_rm_per_day")),
                     rate40=number(row.get("rate_40ft_rm_per_day")))
        self.tariffs = rows if self.counts["applicable_policy_versions"] else []

    def verify_policy_files(self, register):
        checks = {"TAR-01": (4, "Tiers are applied in order"), "POL-01": (3, "amount for a cause")}
        for _, row in register:
            code = row.get("doc_code", "").upper()
            if code not in checks or row.get("status", "").casefold() != "current":
                continue
            name = row.get("file", "")
            path = permitted(self.company, Path("procedures") / name) if name and Path(name).name == name else None
            if not path or path.suffix.casefold() != ".pdf":
                return False
            pages, phrase = checks[code]
            try:
                source = PdfReader(path)
                if len(source.pages) != pages:
                    return False
                first = source.pages[0].extract_text() or ""
                text = " ".join(page.extract_text() or "" for page in source.pages)
            except (OSError, ValueError, PdfReadError):
                return False
            if f"{code} version {row['version']}" not in first or phrase.casefold() not in text.casefold():
                return False
        return True

    def load_operations(self, exports, company):
        for group, id_col in (("customs", "formno"), ("permits", "prmno")):
            path, rows = exports[group]
            for line, row in rows:
                job = self.known_job(row["jobno"])
                if job and row.get(id_col):
                    self.references[identifier(row[id_col])].add(job)
                status = row.get("cusstatus") if group == "customs" else row.get("status")
                self.add(group, path, row=line, job=job, code=status if status in STATUS else None,
                         form=row.get("formtype") if row.get("formtype") in FORM_TYPES else None,
                         applied=iso(parse_date(row.get("submitdt") or row.get("appldt"))),
                         approved=iso(parse_date(row.get("apprdt"))),
                         declaration=self.vault.token(group, identifier(row.get(id_col)), row.get(id_col)),
                         cif=number(row.get("cifmyr"), decimal_comma=True),
                         duty=number(row.get("dutymyr"), decimal_comma=True),
                         classification=hs_code(row.get("hscode")),
                         permit_type=self.vault.token("permit_type", row.get("prmtype", "")))
        path, rows = exports["charges"]
        for line, row in rows:
            if not JOB.fullmatch(row["job"]):
                continue
            self.add("posted_charge", path, row=line, job=self.known_job(row["job"]),
                     code=row.get("code") if row.get("code") in CHARGES else None,
                     amount=number(row.get("amount"), decimal_comma=True), rate=number(row.get("rate"), decimal_comma=True),
                     currency="MYR" if row.get("cur") in {"RM", "MYR"} else None,
                     invoice=self.vault.token("invoice", identifier(row.get("invoice")), row.get("invoice")),
                     posted=iso(parse_date(row.get("posted"))))
        for group, (path, rows) in company.items():
            for line, row in rows:
                if group in {"contacts", "samples"}:
                    chat = self.vault.token("chat", row.get("chat_id", ""))
                    party = self.vault.token("party", identifier(row.get("party_id")))
                    self.add(group, path, row=line, chat=chat, party=party if party in self.party_ids else None,
                             intents=mask_message(row.get("text", "")).intents if group == "samples" else (),
                             **self.extract_facts(row.get("text", "")))
                else:
                    # Closed cases never join active shipment evidence.
                    current = row.get("status", "").casefold() == "current"
                    register = self.add(group, path, row=line,
                                        effective=iso(parse_date(row.get("effective_date") or row.get("closed_date"))),
                                        current=current)
                    file = row.get("file", "")
                    indexed = None
                    if file and Path(file).name == file:
                        indexed = permitted(self.company, path.parent.relative_to(self.company) / file)
                    if indexed and indexed.suffix.casefold() == ".pdf" and indexed.parent == path.parent:
                        self.document_register[indexed] = {"register": register, "current": current,
                                                           "version": number(row.get("version"))}
        for path in sorted(self.exports.glob("REF_*.csv")):
            if path.name.casefold() == EXPORT_TABLES["tariffs"][0].casefold() or not permitted(self.exports, path.name):
                continue
            for line, row in delimited(path, ",", "code" if path.stem.casefold() == "ref_terminals" else "hs_code"):
                self.add("other_reference", path, row=line, classification=hs_code(row.get("hs_code")),
                         direction=row.get("direction", "").lower() if row.get("direction", "").upper() in {"IMPORT", "EXPORT"} else None,
                         rule=self.vault.token("permit_reference", row.get("permit_or_approval_needed", "")),
                         terminal=self.vault.token("terminal", identifier(row.get("code")), row.get("terminal")))

    def load_tracker(self):
        path = permitted(self.exports, "Ops_Tracker.xlsx")
        if not path:
            self.counts["missing_expected_file"] += 1
            return
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in workbook:
                columns = None
                for line, values in enumerate(sheet.values, 1):
                    if not values:
                        continue
                    first_header = header(values[0])
                    if first_header in TRACKER_JOB:
                        columns = [header(value) for value in values]
                        continue
                    if columns is None or not JOB.fullmatch(str(values[0] or "").strip()):
                        continue
                    row = dict(zip(columns, values))
                    job = self.known_job(values[0])
                    self.observe_owner(job, first(row, TRACKER_CUSTOMER))
                    container_values = CONTAINER.findall(str(first(row, TRACKER_CONTAINER)))
                    tokens = [self.vault.token("container", identifier(value), value) for value in container_values]
                    for value in container_values:
                        if job:
                            self.references[identifier(value)].add(job)
                    tracker_bl = first(row, TRACKER_BL)
                    tracker_bl_token = None
                    if tracker_bl and job and re.fullmatch(r"[A-Z0-9./-]{6,30}", str(tracker_bl), re.I):
                        self.references[identifier(tracker_bl)].add(job)
                        tracker_bl_token = self.vault.token("bl", identifier(tracker_bl), str(tracker_bl))
                    text = str(first(row, ("remarks", "remark", "notes", "status_remarks")))
                    self.add("tracker", path, row=line, sheet=sheet.title, job=job, containers=tokens, bl=tracker_bl_token,
                             planned=iso(parse_date(first(row, ("eta", "etd", "arrival", "eta_pkl")))),
                             cut_off=iso(parse_date(row.get("cut_off"))), **self.extract_facts(text))
        finally:
            workbook.close()

    def load_owners(self):
        for row in self.records:
            if row["kind"] != "job":
                continue
            choices = self.owner_observations[row["job"]]
            candidate = next(iter(choices)) if len(choices) == 1 else None
            known_names = self.party_aliases[candidate]
            conflicting_display = any(display not in known_names and not (
                truncated and confirms_truncated_name(display, known_names))
                for display, truncated in self.owner_displays[row["job"]])
            state = "missing" if not choices else "ambiguous" if not candidate or conflicting_display else "verified"
            row["owner_state"] = state
            row["party"] = candidate if state == "verified" else None
            self.counts[f"ownership_{row['owner_state']}"] += 1

    @staticmethod
    def extract_facts(text, default=None):
        from .rag_mask import INJECTION

        if INJECTION.search(text):
            return {"facts": [], "untrusted_instruction": True}
        return {"facts": [{"code": f.code, "date": iso(f.day), "reported_on": iso(default),
                           "until": iso(f.until), "state": f.state} for f in facts(text)]}

    def identify(self, text):
        # Only exact recognized operational identifiers support joins. Distinct references must agree.
        values = {identifier(value) for value in JOB.findall(text) + CONTAINER.findall(text)}
        values.update(identifier(value) for value in re.findall(r"\b[A-Z0-9]{3,}(?:[-/][A-Z0-9]+)*\b", text, re.I)
                      if any(character.isdigit() for character in value))
        known = [set(self.jobs.get(value, ())) | self.references.get(value, set()) for value in values]
        relevant = [matches for matches in known if matches]
        matches = set.intersection(*relevant) if relevant else set()
        if len(matches) == 1:
            job = next(iter(matches))
            containers = {token for value in values for owner, token in self.container_refs.get(value, ()) if owner == job}
            return job, sorted(containers), "linked"
        return None, [], "ambiguous" if relevant else "unlinked"

    def get_carrier(self, text):
        normalized = re.sub(r"[^a-z0-9]", "", text.casefold())
        matches = [code for code, name in self.carrier_codes.items()
                   if identifier(text) == code or re.sub(r"[^a-z0-9]", "", name.casefold()) in normalized]
        if len(matches) == 1:
            return self.vault.token("carrier", matches[0])
        return None

    def load_emails(self):
        for path in enumerate_files(self.exports, "emails", ".eml"):
            try:
                message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
                body = message.get_body(preferencelist=("plain",))
                text = str(body.get_content()) if body else ""
                subject = str(message.get("subject", ""))
                date_header = str(message.get("date", ""))
                try:
                    received = parsedate_to_datetime(date_header)
                    day = received.astimezone(timezone(timedelta(hours=8))).date() if received.tzinfo else received.date()
                except (ValueError, TypeError, OverflowError):
                    day = None
                job, containers, link = self.identify(f"{subject}\n{text}")
                self.add("email", path, job=job, containers=containers, link=link, reported_on=iso(day),
                         carrier=self.get_carrier(str(message.get("from", ""))),
                         message=self.vault.token("message", str(message.get("message-id", ""))),
                         **self.extract_facts(f"{subject}\n{text}", day))
            except (OSError, ValueError, LookupError, TypeError):
                self.add("email", path, flags=["low_confidence", "email_parse_failed"])

    def load_pdfs(self):
        document_roots = ((self.exports, "documents", "shipment_pdf"),
                          (self.company, "procedures", "procedure_pdf"),
                          (self.company, "closed_cases", "case_pdf"))
        pending_invoices = []
        for root, folder, kind in document_roots:
            with ThreadPoolExecutor(max_workers=4) as workers:
                files = enumerate_files(root, folder, ".pdf")
                for path, pages in workers.map(self.read_pdf, files, repeat(kind)):
                    if pages is None:
                        self.add(kind, path, flags=["low_confidence", "pdf_parse_failed"])
                        continue
                    for part, page in pages:
                        if kind == "shipment_pdf" and page.kind == "invoice" and not page.flags:
                            pending_invoices.append((kind, path, part, page))
                        else:
                            self.save_page(kind, path, part, page)
        for pending in pending_invoices:
            self.save_page(*pending)

    def read_pdf(self, path, kind):
        try:
            return path, list(split_bundle(read_pages(path, self.ocr, classify=kind == "shipment_pdf")))
        except (OSError, PdfReadError, ValueError, KeyError, TypeError, IndexError):
            return path, None

    def save_page(self, kind, path, part, page):
        self.counts[f"pdf_method_{page.method}"] += 1
        for flag in page.flags:
            self.counts[flag] += 1
        if kind != "shipment_pdf" or page.flags or not page.kind or ID_DOCUMENT.search(page.text):
            flags = page.flags or (("unclassified_document",) if kind == "shipment_pdf" and not page.kind else ())
            if flags == ("unclassified_document",):
                self.counts["unclassified_document"] += 1
            projection = self.extract_facts(page.text) if kind in {"procedure_pdf", "case_pdf"} and not flags else {}
            self.add(kind, path, page=page.number, bundle_part=part, document_type=page.kind, method=page.method,
                     confidence=page.confidence, flags=flags, **self.document_register.get(path, {}), **projection)
            return
        values = fields(page.text)
        job, containers, link = self.identify(page.text)
        if job and page.kind == "packing_list" and (invoice := values.get("invoice")):
            self.references[identifier(invoice)].add(job)
        consignee = values.get("consignee", "")
        self.add(kind, path, job=job, page=page.number, containers=containers, link=link, bundle_part=part,
                 document_type=page.kind, method=page.method, confidence=page.confidence,
                 carrier=self.get_carrier(values.get("carrier", "")),
                 consignee=self.vault.token("consignee", party_name(consignee), consignee),
                 weight=doc_measure(values.get("weight", ""), weight=True),
                 quantity=doc_measure(values.get("quantity", ""), weight=False), **self.extract_facts(page.text))


def hs_code(value):
    code = identifier(value)
    return code if code.isascii() and code.isdecimal() and 6 <= len(code) <= 10 else None


def confirms_truncated_name(display, names):
    if len(display) < 8:
        return False
    suffixes = ("sdnbhd", "sendirianberhad", "sdnberhad")
    for name in names:
        if len(name) < 8:
            continue
        if name.startswith(display):
            return True
        if display.startswith(name) and any(suffix.startswith(display[len(name):]) for suffix in suffixes):
            return True
    return False
