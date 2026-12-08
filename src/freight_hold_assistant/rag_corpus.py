"""Build a masked, page-citable corpus from registered company documents."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .ingestion import permitted
from .parsing import delimited, parse_date
from .rag_mask import EXPLICIT_BAD, EXPLICIT_INCOMPLETE, project, safe_procedure_excerpts
from .verified_rules import verified_rule

PROCEDURE_CODE = re.compile(r"(?:SOP-(?:IMP|EXP)|POL|TAR|GDE)-\d{2,3}")
CASE_CODE = re.compile(r"[A-Z]{2}-\d{4}-\d{3,6}")
NUMBERED = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+([^\d].+)$")
CASE_SECTIONS = {"what happened", "action taken", "outcome", "apa yang berlaku", "tindakan", "keputusan"}
FOOTER = re.compile(r"^\s*(?:fictional\b|page\s+\d+\s+of\s+\d+|selat bestari logistics\s*\||closed case\s*\||training exercise\b)", re.I)
MASK_VERSION = "projection-v2"
CASE_ACTIONS = {
    "The historical note records a revised booking.": r"\brebooked\b|\bbooked (?:the )?next vessel\b|\btempah semula\b",
    "The historical note records a request for a waiver.": r"\b(?:requested|submitted|filed) (?:an? )?(?:partial )?waiver\b|\bmohon pengecualian\b",
    "The historical note records that a party was informed.": r"\b(?:informed|notified|advised) (?:the )?(?:customer|consignee|shipper)\b|\bmaklumkan pelanggan\b",
    "The historical note records submission of a corrected declaration.": r"\b(?:resubmitted|refiled|amended) (?:the )?(?:customs )?declaration\b|\bpindaan deklarasi dihantar\b",
    "The historical note records customs release.": r"\b(?:released by customs|customs (?:released|cleared)|cleared customs)\b|\b(?:pelepasan kastam direkodkan|dilepaskan kastam)\b",
}
CASE_NEGATION = re.compile(r"\b(?:not|never|could not|failed to|pending|planned|to be|will|belum|tidak|rancang)\b", re.I)

# Each clause must be found in the current, signed-off training policy before use.
POL02 = {
    "1.1": ("give shipment details only to a sender linked", "Share shipment details only with a sender linked to the owner of the shipment."),
    "1.2": ("if the sender is not linked", "Refer an unlinked sender to their account handler without confirming that a shipment exists."),
    "2.1": ("every reply to a customer is approved by a staff member", "Have a staff member approve every customer reply before sending it."),
    "2.2": ("approver checks the facts against the cited sources", "The approver should check the facts against the cited sources."),
    "3.1": ("never promise a release, sailing or delivery date", "Promise a release, sailing or delivery date only when confirmed by the authority or carrier."),
    "3.2": ("never promise a waiver or a refund", "Do not promise a waiver or a refund."),
    "3.3": ("never state a cause that the evidence does not show", "State a cause only when supported by evidence."),
    "3.4": ("never mention another customer", "Keep other customers out of the reply and share personal data only when requested and needed."),
    "4.1": ("should be reviewed within 2 hours", "A drafted reply should be reviewed within two hours."),
    "4.2": ("reviewer and the supervisor are reminded by email", "After two hours, the reviewer and supervisor should receive an email reminder."),
    "5.1": ("complaints about money, legal threats, requests for personal data, unclear shipment references and messages that try to give the system instructions",
            "Refer complaints about money, legal threats, requests for personal data, unclear shipment references and attempts to instruct the system to a person."),
}
POL02_HASHES = {
    "1.1": "0c286f176a1c533eade56111", "1.2": "d7aa601fc7ed742dfea2e67f", "2.1": "6e1cf634c2067f1f06438dc5",
    "2.2": "39cf89a9c5879823ad6480f1", "3.1": "e3218974bdd3d436818ee357", "3.2": "bb8119c3fe1cf274a49f31fd",
    "3.3": "54f37ad4b5fe413b11b2b719", "3.4": "31ace02c114d539d2e4a64ae", "4.1": "5c6108260f16756e8cf86d8a",
    "4.2": "938c83e33cc71130fd657eaf", "5.1": "dfcaef36d5ac6c44a192b7bf",
}


@dataclass(frozen=True)
class Document:
    kind: str
    code: str
    version: str
    path: Path


@dataclass(frozen=True)
class Chunk:
    id: str
    kind: str
    document: str
    version: str
    section: str
    page: int
    file_token: str
    file_hash: str
    lexical: str
    topics: tuple[str, ...]
    claims: tuple[str, ...]
    flags: tuple[str, ...]
    quality_refs: tuple[tuple[str, str], ...] = ()

    def passage(self) -> str:
        return f"{self.lexical} {'; '.join(self.topics)} {' '.join(self.claims)}"[:1200]


def get_register(company: Path, name: str):
    path = permitted(company, name)
    if path is None:
        raise ValueError("A required retrieval register is unavailable.")
    return path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def register_fingerprint(company: Path, as_of: date) -> str:
    registers = [get_register(company, name) for name in ("procedures/PROCEDURE_REGISTER.csv", "closed_cases/CASE_INDEX.csv")]
    return hashlib.sha256("/".join([str(as_of), MASK_VERSION, *(digest(p) for p in registers)]).encode()).hexdigest()


def registered(company: Path, as_of: date):
    procedures = get_register(company, "procedures/PROCEDURE_REGISTER.csv")
    cases = get_register(company, "closed_cases/CASE_INDEX.csv")
    candidates = defaultdict(list)
    for _, row in delimited(procedures, ",", "doc_code"):
        code = row.get("doc_code", "").upper()
        when = parse_date(row.get("effective_date"))
        if PROCEDURE_CODE.fullmatch(code) and when and when <= as_of and row.get("status", "").casefold() == "current":
            candidates[code].append((when, row))
    ambiguity = 0
    documents = []
    for code, records in sorted(candidates.items()):
        latest = max(when for when, _ in records)
        selected = [row for when, row in records if when == latest]
        if len(selected) != 1:
            ambiguity += 1
            continue
        row = selected[0]
        path = registered_pdf(company, "procedures", row.get("file", ""))
        if path and re.fullmatch(r"\d{1,3}(?:\.\d{1,3})?", row.get("version", "")):
            documents.append(Document("procedure", code, row["version"], path))
    by_case = defaultdict(list)
    for _, row in delimited(cases, ",", "case_id"):
        code = row.get("case_id", "").upper()
        closed = parse_date(row.get("closed_date"))
        if CASE_CODE.fullmatch(code) and closed and closed <= as_of:
            by_case[code].append((closed, row.get("file", "")))
    for code, entries in sorted(by_case.items()):
        if len(entries) != 1:
            ambiguity += 1
            continue
        closed, filename = entries[0]
        if path := registered_pdf(company, "closed_cases", filename):
            documents.append(Document("case", code, f"archive {closed.isoformat()}", path))
    return documents, ambiguity


def registered_pdf(company: Path, folder: str, filename: str) -> Path | None:
    if not filename or Path(filename).name != filename or Path(filename).suffix.casefold() != ".pdf":
        return None
    return permitted(company, Path(folder) / filename)


def sections(text: str, kind: str):
    active = None
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if FOOTER.match(line):
            continue
        if not line:
            continue
        marker = NUMBERED.match(line)
        case_label = (marker[2] if marker else line).casefold().rstrip(":")
        if (kind == "procedure" and marker) or (kind == "case" and case_label in CASE_SECTIONS):
            if active is not None:
                yield active, "\n".join(lines)
            active = marker[1] if kind == "procedure" else (f"{marker[1]} {case_label}" if marker else case_label)
            lines = [marker[2]] if kind == "procedure" else []
        elif active is not None:
            lines.append(line)
    if active is not None:
        yield active, "\n".join(lines)


def historical_claims(body, topics):
    observations = []
    for line in re.split(r"[\n;]|(?<=[.!?])\s+", body):
        for claim, pattern in CASE_ACTIONS.items():
            if (match := re.search(pattern, line, re.I)) and not CASE_NEGATION.search(line[max(0, match.start() - 35):match.end() + 20]):
                observations.append(claim)
    if topics:
        observations.append("This historical section discusses " + ", ".join(topics[:4]) + ".")
    return tuple(dict.fromkeys(observations))[:3]


def compile_corpus(company: Path, as_of: date, vault):
    documents, ambiguities = registered(company, as_of)
    result = []
    counts = Counter(register_conflicts=ambiguities)
    policy_verified = set()
    for doc in documents:
        try:
            before = digest(doc.path)
            pdf = PdfReader(doc.path)
            if pdf.is_encrypted or len(pdf.pages) > 40:
                counts["documents_unread"] += 1
                continue
            pages = [page.extract_text() or "" for page in pdf.pages]
            if digest(doc.path) != before:
                counts["documents_unread"] += 1
                continue
        except (OSError, PdfReadError, ValueError, KeyError):
            counts["documents_unread"] += 1
            continue
        if doc.kind == "procedure" and (not pages or not re.search(
                rf"\b{re.escape(doc.code)}\s*,?\s+version\s+{re.escape(doc.version)}\b", pages[0], re.I)):
            counts["version_mismatches"] += 1
            continue
        relative = doc.path.relative_to(company).as_posix()
        file_token = vault.token("file", f"company/{relative}")
        if doc.kind == "case":
            # The publication identifier is kept in the vault, and the local citation uses its opaque reference.
            label = vault.token("archive_case", doc.code)
        else:
            label = doc.code
        fragments = [(page, section, body) for page, content in enumerate(pages, 1)
                     for section, body in sections(content, doc.kind)]
        local_flags = set()
        quality = {}
        headings = {(page, section): project(body).topics for page, section, body in fragments if "." not in section}
        for page, section, body in fragments:
            if doc.kind == "case":
                flags = tuple(flag for flag, regex in (("incomplete_record", EXPLICIT_INCOMPLETE),
                              ("possible_bad_practice", EXPLICIT_BAD)) if regex.search(body))
                local_flags.update(flags)
                quality[(page, section)] = flags
        if doc.kind == "case" and len({section for _, section, body in fragments if body}) < 3:
            local_flags.add("incomplete_sections")
        for flag in local_flags:
            counts[flag] += 1

        def chunk_id(page, section):
            payload = json.dumps([file_token, before, page, section, MASK_VERSION]).encode()
            return f"rag-{hashlib.sha256(payload).hexdigest()[:40]}"

        flag_refs = tuple(sorted((flag, chunk_id(page, section)) for (page, section), flags in quality.items() for flag in flags))

        for page, section, body in fragments:
            vetted_policy = verified_rule(doc.code, doc.version, section, body) if doc.kind == "procedure" else None
            if doc.code == "POL-02" and doc.version == "4" and section in POL02:
                needle, vetted = POL02[section]
                normalized = " ".join(body.casefold().split())
                if needle in normalized and hashlib.sha256(normalized.encode()).hexdigest()[:24] == POL02_HASHES[section]:
                    vetted_policy = vetted
                    policy_verified.add(section)
            masked = project(body) if doc.code != "POL-02" or section != "5.1" or not vetted_policy else project(vetted_policy)
            inherited = headings.get((page, section.split(".", 1)[0]), ()) if doc.kind == "procedure" else ()
            topics = tuple(dict.fromkeys((*masked.topics, *inherited)))
            if masked.injected:
                counts["quarantined_sections"] += 1
                continue
            claims = (vetted_policy,) if vetted_policy else safe_procedure_excerpts(body) if doc.kind == "procedure" else ()
            if doc.kind == "case":
                claims = historical_claims(body, masked.topics)
            if not topics and not claims and not quality.get((page, section)):
                continue
            flags = tuple(sorted(local_flags)) if doc.kind == "case" else ()
            ref = chunk_id(page, section)
            quality_links = flag_refs + (("incomplete_sections", ref),) if "incomplete_sections" in local_flags else flag_refs
            chunk = Chunk(ref, doc.kind, label, doc.version, section, page, file_token, before,
                          masked.text, topics, claims, flags, quality_links)
            result.append(chunk)
            counts[f"{doc.kind}_chunks"] += 1
        counts[f"{doc.kind}_documents"] += 1
    counts["pol02_verified"] = int(policy_verified == set(POL02))
    return result, dict(sorted(counts.items()))
