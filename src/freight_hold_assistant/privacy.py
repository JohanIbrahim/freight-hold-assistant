"""Purpose-specific masking and local encrypted mappings."""

import base64
import hashlib
import hmac
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from cryptography.fernet import Fernet

from .parsing import DATE_IN_TEXT, parse_date

CAUSE_PATTERNS = {
    "classification": r"classification (?:query|hold)|hs (?:code|classification) (?:query|mismatch|dispute)|semak(?:an)? kod hs|kod hs (?:salah|tak sama|tidak sama)",
    "valuation": r"valuation (?:query|hold)|(?:customs|kastam).{0,30}(?:valuation|nilai)|query.{0,15}valuation|semak(?:an)? nilai",
    "permit": r"permit.{0,24}(?:pending|await|not (?:approved|issued)|expired|belum|tunggu)|waiting for.{0,15}permit|tunggu.{0,15}permit|pending.{0,18}permit",
    "duty": r"duty.{0,25}(?:unpaid|pending|not (?:paid|received))|(?:await|pending|tunggu).{0,25}(?:duty|duti)|duti.{0,20}belum (?:bayar|dibayar)",
    "customs_exam": r"customs (?:exam(?:ination)?|inspection)|(?:inspection|examination) by customs|pemeriksaan (?:kastam|fizikal)|periksa fizikal",
    "freight_unpaid": r"freight.{0,30}(?:unpaid|not paid|not received|outstanding)|(?:unpaid|outstanding).{0,24}freight|tambang.{0,18}belum (?:bayar|dibayar)",
    "shipper_document_error": r"shipper(?:'s)?\s+(?:document error|incorrect documents)|kesilapan dokumen (?:shipper|penghantar)",
    "document_mismatch": r"(?:document|consignee|weight|quantity|invoice|packing list|b/l).{0,24}(?:mismatch|discrepancy|does not match|tak sama|tidak sepadan)|(?:mismatch|difference|percanggahan).{0,30}(?:document|consignee|weight|quantity|b/l|packing|invoice|dokumen|berat|nama|kuantiti)",
    "delivery_order": r"(?:delivery order|\bd/o\b).{0,30}(?:not released|pending|withheld|belum|blocked)|awaiting.{0,20}delivery order",
    "congestion": r"(?:port|terminal|yard|gate) congestion|kesesakan (?:pelabuhan|terminal|pintu)",
    "vessel_delay": r"(?:vessel|kapal).{0,30}(?:delay(?:ed)?|late|lewat)|late arrival of.{0,20}vessel|vessel delay",
    "company_haulier": r"(?:company[- ]booked|our) (?:haulier|trucker).{0,20}(?:late|missed|delayed|problem|no[- ]show)|haulier (?:kami|syarikat).{0,20}(?:lewat|tak datang)",
    "haulier_issue": r"(?:haulier|trucker|lorry).{0,25}(?:delay|breakdown|no[- ]show|lewat|rosak|missed)",
    "missed_cutoff": r"miss(?:ed)? (?:the )?cut[- ]?off|cut[- ]?off (?:was )?missed|terlepas.{0,15}cut[- ]?off|lepas waktu tutup",
    "vgm": r"vgm.{0,24}(?:missing|pending|not received|late|incorrect|belum)|(?:missing|late) vgm",
    "rolled": r"(?:cargo|booking|container|shipment|box)\b.{0,75}\b(?:rolled|rollover|roll[- ]over)\b|(?:rolled|rollover|roll[- ]over) (?:to|due|cargo)|(?:kargo|kontena).{0,18}(?:ditunda|di[- ]roll)",
    "empty_shortage": r"(?:empty (?:container|equipment|box)).{0,25}(?:shortage|not available|unavailable)|(?:shortage|no).{0,20}empty (?:containers?|equipment|boxes)|(?:tiada|kekurangan) kontena kosong",
    "customs_query": r"customs query|k[12] query|kuiri kastam|pertanyaan kastam",
}
EVENT_PATTERNS = {
    "discharge": r"discharge(?:d| date)?|dipunggah|punggah",
    "import_gate_out": r"gate[- ]out|keluar terminal",
    "empty_return": r"empty return(?:ed)?|empty (?:container )?(?:was )?returned|pulang(?:kan)? kontena kosong",
    "empty_pickup": r"empty (?:container )?(?:pick[- ]?up|picked up)|(?:picked up|collect(?:ed)?) (?:the )?empty|ambil kontena kosong",
    "export_gate_in": r"gate[- ]in|masuk terminal",
    "loaded": r"loaded on(?: board)?|loaded aboard|(?:actual )?load date|dimuat ke kapal",
    "departure": r"departed|sailed|departure|berlepas",
    "customs_release": r"customs releas(?:e|ed)|released by customs|kastam (?:lepas|lulus)",
    "permit_approved": r"permit (?:was )?(?:approved|issued)|permit (?:telah )?lulus",
    "duty_paid": r"duty (?:was )?paid|duti (?:telah )?dibayar",
    "delivery_order_released": r"(?:delivery order|d/o) (?:was )?(?:released|issued)",
}
PLANNED = re.compile(r"\b(?:expected|estimate[ds]?|scheduled|planned|revised|tentative|due|ETA|ETD|cut[- ]?off|cadang|dijangka|anggaran|esok|will|to be)\b", re.I)
ID_DOCUMENT = re.compile(r"(?:^|\n)\s*(?:identity card|kad pengenalan|mykad|passport|salinan kad pengenalan)(?:\b|\s|:)", re.I)
PRIVATE_LINE = re.compile(r"\b(?:date of birth|d\.?o\.?b\.?|birth ?date|tarikh lahir|nric|mykad|passport|kad pengenalan|signature|signed by|tandatangan)\b", re.I)
CONTACT_TEXT = re.compile(r"\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b|\b\d{6}[- ]\d{2}[- ]\d{4}\b|(?:\+60|\b0)\d{1,2}[- ]\d{3,4}[- ]?\d{4}\b|https?://\S+", re.I)
NEGATED = re.compile(r"\b(?:no(?!\s*\.)|not|never|bukan|tiada|resolved|cleared|lifted|cancelled)\b", re.I)
REBUTTAL = re.compile(r"\b(?:not due to|not caused by|no evidence of|bukan kerana|bukan sebab)\s*$", re.I)
TENTATIVE_CAUSE = re.compile(r"\b(?:might|may|possible|potential|risk of|mungkin|berkemungkinan)\b", re.I)


@dataclass(frozen=True)
class Fact:
    code: str
    day: date | None
    state: str
    until: date | None = None


def facts(text: str) -> tuple[Fact, ...]:
    """Project untrusted text to known codes. Free text is discarded even if it matches nothing."""
    found = set()
    for raw in re.split(r"[\n;]|(?<=[.!?])\s+", text[:400_000]):
        if PRIVATE_LINE.search(raw):
            continue
        line = re.sub(r"\s+", " ", CONTACT_TEXT.sub(" [removed] ", raw)).strip()
        if not line or re.search(r"ignore .{0,24}instructions|system prompt|reveal .{0,20}secret", line, re.I):
            continue
        dates = [parsed for m in DATE_IN_TEXT.finditer(line) if (parsed := parse_date(m.group()))]
        day = dates[0] if len(dates) == 1 else None
        planned = bool(PLANNED.search(line))
        for code, pattern in CAUSE_PATTERNS.items():
            if match := re.search(rf"\b(?:{pattern})\b", line, re.I):
                before, after = line[max(0, match.start() - 28):match.start()], line[match.end():match.end() + 26]
                if REBUTTAL.search(before):
                    found.add(Fact(code, day, "contradicted"))
                    continue
                if NEGATED.search(before) or NEGATED.search(after) or line.endswith("?"):
                    continue
                if code == "customs_query" and any(f.code in {"valuation", "classification"} for f in found):
                    continue
                interval = len(dates) == 2 and re.search(r"\b(?:from|since|dari|sejak)\b.{3,65}\b(?:to|until|hingga|sampai)\b", line, re.I)
                found.add(Fact(code, dates[0] if interval else day, "planned" if TENTATIVE_CAUSE.search(before) else "reported",
                               dates[1] if interval else None))
        for code, pattern in EVENT_PATTERNS.items():
            if match := re.search(rf"\b(?:{pattern})\b", line, re.I):
                if NEGATED.search(line[max(0, match.start() - 20):match.start()]) or line.endswith("?"):
                    continue
                # Labels alone and vague references are not completed movements.
                if day is not None:
                    confirmed = bool(re.search(r"actual|\bon\b|\bwas\b|\btelah\b|\bpada\b|(?:returned|discharged|loaded|departed|picked up|issued|approved|released)\b", line, re.I)
                                     or re.search(r"\bdate\s*:", line, re.I))
                    state = "planned" if planned else "actual" if confirmed else "unconfirmed"
                    found.add(Fact(code, day, state))
    return tuple(sorted(found, key=lambda f: (f.day or date.max, f.code, f.state, f.until or date.max)))


@dataclass(frozen=True)
class MaskedText:
    """Minimized payload composed from known codes and opaque references only."""

    facts: tuple[Fact, ...]
    intents: tuple[str, ...] = ()

    def payload(self) -> dict:
        allowed = set(CAUSE_PATTERNS) | set(EVENT_PATTERNS)
        return {"intents": [item for item in self.intents if item in {"charges", "hold", "status"}],
                "facts": [{"event": item.code, "date": item.day.isoformat() if item.day else None,
                           "state": item.state} for item in self.facts if item.code in allowed and
                          item.state in {"reported", "actual", "planned", "unconfirmed", "contradicted"}]}


def mask_message(text: str) -> MaskedText:
    patterns = {"charges": r"\b(?:d\s*&\s*d|demurrage|detention|caj|charged|storage charges?)\b",
                "hold": r"\b(?:held|hold|delay|ditahan|lewat|sangkut|not shipped)\b",
                "status": r"\b(?:status|update|progress|perkembangan|bila|when|released|cleared|sailing|shipped|arrived|dilepaskan)\b"}
    projected = tuple(Fact(item.code, None, item.state) for item in facts(text))
    return MaskedText(projected, tuple(name for name, pattern in patterns.items() if re.search(pattern, text, re.I)))


class Vault:
    """HMAC tokens are joinable locally. Recovering a value requires the local vault key."""

    def __init__(self, key: str):
        self._encryption = Fernet(key.encode("ascii"))
        raw = base64.urlsafe_b64decode(key)
        self._hmac = hmac.digest(raw, b"freight-hold-assistant token v1", "sha256")
        self.entries: dict[str, tuple[str, bytes]] = {}

    def token(self, kind: str, canonical: str, original: str | None = None) -> str:
        if not canonical:
            return ""
        token = self.opaque(kind, canonical)
        if token not in self.entries:
            self.entries[token] = (kind, self._encryption.encrypt((original or canonical).encode()))
        return token

    def opaque(self, kind: str, canonical: str) -> str:
        """Create a join token without collecting a re-identification mapping."""
        return hmac.new(self._hmac, f"{kind}\0{canonical}".encode(), hashlib.sha256).hexdigest() if canonical else ""

    def seal(self, value: str) -> bytes:
        return self._encryption.encrypt(value.encode())

    def unseal(self, value: bytes) -> str:
        return self._encryption.decrypt(value).decode()

    def lookup(self, db: sqlite3.Connection, token: str, *, authorised: bool, now: datetime | None = None) -> str | None:
        if authorised is not True:
            raise PermissionError("Local re-identification requires authorization.")
        instant = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        row = db.execute("SELECT ciphertext FROM vault WHERE token = ? AND expires_at > ?", (token, instant)).fetchone()
        return self._encryption.decrypt(row[0]).decode() if row else None

    def flush(self, db: sqlite3.Connection, now: datetime, days: int) -> None:
        expires = (now + timedelta(days=days)).isoformat()
        db.executemany("""INSERT INTO vault (token, kind, ciphertext, created_at, expires_at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(token) DO UPDATE SET created_at = excluded.created_at, expires_at = excluded.expires_at,
            ciphertext = excluded.ciphertext""",
                       ((token, kind, value, now.isoformat(), expires) for token, (kind, value) in self.entries.items()))

    def verify_store_key(self, db: sqlite3.Connection, *, create: bool = False) -> None:
        fingerprint = hmac.digest(self._hmac, b"freight-hold-assistant vault check", "sha256")
        row = db.execute("SELECT key_check FROM store_metadata").fetchone()
        if row is None and create:
            db.execute("INSERT INTO store_metadata VALUES (?)", (fingerprint,))
        elif row is None or not hmac.compare_digest(fingerprint, row[0]):
            raise ValueError("The vault key does not match the application store.")
