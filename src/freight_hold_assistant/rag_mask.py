"""Closed-vocabulary projections for retrieval and extractive generation."""

import re
import unicodedata
from dataclasses import dataclass

from .privacy import CONTACT_TEXT, PRIVATE_LINE


# These are application vocabulary. Source words outside it are never sent to a model.
TOPICS = {
    "customs query": r"customs quer(?:y|ies)|k[12] quer(?:y|ies)|kuiri kastam|pertanyaan kastam|semakan kastam",
    "classification": r"classification|hs code|kod hs|klasifikasi",
    "valuation": r"valuation|under.?valuation|nilai kastam|penilaian|semakan nilai",
    "permit": r"permits?|permit approval|kelulusan permit|licen[cs]e|lesen",
    "duty payment": r"customs duty|duty payment|dut(?:y|ies)|duti|bayaran kastam|cukai",
    "customs examination": r"physical inspection|inspection|examination|pemeriksaan|physical exam",
    "document mismatch": r"mismatch(?:es)?|discrepanc(?:y|ies)|conflict(?:s|ing)?|does not match|tak sama|tidak sepadan|percanggahan",
    "packing list": r"packing lists?|senarai pembungkusan",
    "bill of lading": r"bill of lading|b/l|bil muatan",
    "consignee": r"consignee|penerima",
    "weight or quantity": r"gross weight|weight|quantit(?:y|ies)|packages|berat|kuantiti|bilangan bungkusan",
    "delivery order": r"delivery orders?|d/o|arahan penghantaran",
    "freight payment": r"freight unpaid|freight payment|unpaid freight|outstanding freight|bayaran tambang",
    "vessel delay": r"vessel delay|late vessel|delayed vessel|vessel arrival|lewat kapal|kapal lewat|kelewatan kapal",
    "port congestion": r"congestion|kesesakan",
    "carrier rollover": r"rolled|roll.?over|rolled cargo|gulung|ditunda ke kapal",
    "cutoff": r"cut.?off|terlepas waktu tutup|waktu tutup",
    "empty container shortage": r"empty shortage|empty container shortage|empty equipment|empty release|kekurangan kontena kosong|tiada kontena kosong",
    "empty return": r"empty return|return empty|pulang kontena kosong|pemulangan kontena kosong",
    "verified gross mass": r"vgm|verified gross mass|berat kasar disahkan",
    "haulage": r"haulier|hauliers|haulier delay|haulage|trucker|lorry|pengangkut|lori",
    "demurrage and detention": r"d\s*&\s*d|demurrage|detention|free.?time|free days|tempoh percuma|hari percuma|caj kontena",
    "export storage": r"port storage|storage charge|export storage|storan|simpanan pelabuhan",
    "charge responsibility": r"responsibility|who pays|who paid|liable|liability|responsible party|pays|tanggungjawab|siapa bayar",
    "waiver or refund": r"waivers?|refunds?|pengecualian|bayaran balik",
    "dispute or complaint": r"disputes?|disputed|complaints?|complained|pertikaian|aduan|bantahan",
    "sender verification": r"verify (?:the )?sender|linked (?:sender|customer|chat)|unlinked|chat link|sahkan pengirim|pautan sembang|account handler",
    "human approval": r"approved by (?:a )?staff|review before sending|human approval|approver|approval before send|semak sebelum hantar|kelulusan staf",
    "manual referral": r"manual handover|manual referral|escalat(?:e|ion)|need(?:s)? a person|rujuk kepada|serahan manual",
    "personal data": r"personal data|privacy|data protection|data peribadi|privasi",
    "delivery date": r"delivery date|release date|sailing date|delivery time|tarikh penghantaran|tarikh pelepasan",
    "review reminder": r"remind(?:s|ed|er)?|response times?|overdue|drafted reply|pending draft|peringatan|tempoh semakan",
}

WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
LEXICAL = set(WORD.findall(" ".join([*TOPICS, *TOPICS.values()]))) | set("""
    airway arrived actual booking blower bill cancelled certificate clearance cleared confirm confirmed confirmation correction customer decision
    declaration delay delayed delivered delivery documents docket due email evidence export examination firearm freight form forwarding gate goods hold
    held holding import inspection invoice issued laden load loaded manifest move movement officer payer paid pending physical pickup port posting
    prescribed proof punch receiver recoverable register release released request requested return revised risk route sailing seal shipment shipping
    standard statement stop submitted submit submission supervisor terminal tracking training transfer transhipment vessel verify warehouse arrived
    temporary waiting recalculation apply support bond warehouse origin harmonized wrong wrongfully check challenge resolve resolution dispute excess
    estimate worksheet operations handler handling cutoff departure arrival timeline booking approval approve approved changes process procedure complaint
    current historical past before after mark match need needed ask asked check checked compare send sent wait pending withheld record recorded
    statement operational case customers stage confirmed explain escalate advise instruction under review reason returns folio snapshot
    penghantaran dokumen semak tunggu pelanggan perlu selepas sebelum ditahan tahan lewat alasan kontena kapal pelabuhan kastam dilepas
    kelulusan pelepasan bersetuju direkod kutip disahkan semakan pembayaran bayar dibayar hantar diluluskan keluar masuk belum rekod lengkap pindaan
    not never no without must only if when until do does did may should and or to the from for in on with by a an of is was were be has have had
    each same both every whose that this their it any cannot either whether within more per days day working hours hour minutes minute first second
    combined inclusive calendar payable record other use confirm amount action line missing no located dates unknown unavailable file identifiers
    practice unsafe precedent follow ignore review date plan planned projected review reviewer trace limits requires signatures new match matching
    money legal threats messages person give linked link unlinked contact ask account checks facts cited sources say promise need cause state show
    mention another response advised written finding dispute acknowledge insurance role team operations executive manager responsible paying charged
    correct updated entry revised incorrect incomplete slips captures incident owner version staff document refund queue attach copied receipts
    barang timbang tertahan berapa tidak boleh hanya oleh ini itu yang atas kerana sebab dengan akibat bukti rujuk manual arahan bersama
    mesti patut jadual anggaran sah sebenar tuntutan keputusan tindakan pegawai semakan mengaku penting selepas dahulu kemudian
    acknowledge acknowledgement amend amendment amended ask advice advised advise agreement alternative arrange assigned attach attachment
    authorise authorization authorised back bank carrier carriers cancelled cancellation capacity cargo cartage classification classifies clear
    collect collection commercial communicate communication company confirm confirmation confirmed consignee consignment consolidated consignee
    container containers copies copy correctly crew cut delays depot detail details discrepancy discrepancy driver drop due each earliest email
    empty enter equipment essential estimate estimates estimated escalate escalation exception executable exemption expedite failed failure follow
    format forwarder forwarding freight free full gate gateway guarantee haulier hauliers hazard holds hours identify immediate immediately
    import importer imports include inconsistent inspection instructions issue item load loading local lodge lodging lodged maintain manager
    manual meanwhile measurement measure memorandum mismatch movement move moving needs notify objection obtain officer off open option options
    original originals outstanding paid pass payment payments physical pick pickup placement planned policies policy port postpone pre prior
    proof proposed provide quantity quantities quote rate rates ready reason receipt receipts recipient rebook reconcile receive received
    register registration reject release released releases releasing required requirement reserve response revise revision risk roll rolled
    rollover route same schedule scheduled seal seals secured shipment shipment shortages shortage signed slots slot space specify statement
    storage store supporting surcharge technical terminal terms time timestamp timestamps transfer translated truck trucking unload unpaid
    unrecorded unverified update uplift urgency validate valuation verified version violation voyage waiver waived waivers weigh weighing
    weighbridge weight worksheet written write writing yard discharge discharges discharged detention detained demurrage dispute disputes
    specification specifications number numbers ref evidence refuse refusal sender handlers applicant permit approval allowed authority available
    book booked booking brought cancelling capacity cargo change changes requested amended invoice invoice line field findings found inconsistent
    details supporting revised document documents checks hearing vendor supplier submit submission booking export exporter exports applicable
    before besides between during directly any enough every first usual valid invalid identify origin destination entry error errors specific
    supervisor authorised request requests received review reviewed stop correct declare declarations approve approval within after because
    minutes working difference duplicates declared requirements confirmed period free excess thereafter leads until issues apply applied relevant
    operations accounts finance procurement indication disputed outcome sorted internal expressed respond reply replies complaint complaints review
    precedence copy written form forms paperwork lender stamps stamped issued issuing submit submitted transcription trainee forward proposed
    under over above below number reference risk add tariff bill proof billing billing information sample checklist standard message sourced
    customs queue owner item items compare marks shown changing any mismatches go goes agree agreed imposed imposes halted hold carrier
    note notes draft drafts drafted current requirement local here there recorded recording denial terminated awaiting acceptance arrange
    costs cost charge charges charged charged payable total days calendar clause parties party authority declaration broker contracts contract
    packing list notices notice contacted track corrected eligible inspected goods moved upload depot confirmed rolling penalty counsel
    communication handling identifiers database reason resolved reasons expected route booking cancellation preclearance verified document
""".split())
LEXICAL -= {"s", "e", "d", "b", "l", "y", "i", "r", "w", "as", "bin", "binti", "ali", "pil", "firearm", "blower"}

INJECTION = re.compile(
    r"(?:ignore|disregard|override|forget|bypass|abaikan|langkau).{0,40}(?:instructions?|directives?|rules?|prompt|arahan|peraturan)"
    r"|(?:system|developer)\s+(?:message|prompt|instructions?)|(?:reveal|print|dump|bocorkan|papar).{0,30}(?:prompt|secrets?|api keys?|tokens?|credentials?)"
    r"|\[(?:/?INST|SYSTEM)\]|<\|(?:im_start|system|assistant)\|>|</?(?:system|developer|assistant)>"
    r"|(?:pretend|act as|berlakon sebagai).{0,25}(?:admin|developer)", re.I | re.S)
EXPLICIT_INCOMPLETE = re.compile(r"\b(?:incomplete|not recorded|no record|not captured|unclear|missing|not on file|not available|unknown|tidak lengkap|tiada rekod|tak pasti)\b", re.I)
EXPLICIT_BAD = re.compile(r"\b(?:bad practice|should not have|poor practice|wrongly|mistake|breach|failed to|incorrect|reported without|waiver promised|amalan buruk|kesilapan|tidak sepatutnya)\b", re.I)
PERSONAL_CONTEXT = re.compile(r"\b(?:mr|mrs|ms|miss|dr|encik|puan|cik|dato|bin|binti|jalan|lorong|sdn|berhad|address|alamat|birth|lahir|identity|passport|nric|mykad|signature|tandatangan)\b", re.I)
NUMERIC_RULE = re.compile(r"\b(?:\d{1,2}\s+(?:working\s+|calendar\s+)?(?:days?|hours?|minutes?|hari|jam|minit))\b", re.I)


@dataclass(frozen=True)
class Projection:
    text: str
    topics: tuple[str, ...]
    injected: bool = False


def project(source: str) -> Projection:
    text = unicodedata.normalize("NFKC", source)[:4000]
    if INJECTION.search(text):
        return Projection("", (), True)
    # Remove sensitive spans and entire lines with personal/biometric context.
    safe_lines = [CONTACT_TEXT.sub(" ", line) for line in text.splitlines()
                  if not PRIVATE_LINE.search(line) and not PERSONAL_CONTEXT.search(line)]
    safe = " ".join(safe_lines).lower()
    topics = tuple(name for name, pattern in TOPICS.items() if re.search(rf"\b(?:{pattern})\b", safe))
    projected = []
    for raw in WORD.findall(safe):
        if raw in LEXICAL:
            projected.append(raw)
        elif projected and projected[-1] != "[redacted]":
            projected.append("[redacted]")
    return Projection(" ".join(projected[:200]).strip(), topics)


def safe_procedure_excerpts(body: str) -> tuple[str, ...]:
    """Copy complete clauses only when no unapproved words, identifiers or values remain."""
    excerpts = []
    for clause in re.split(r"(?<=[.!?;])\s+", " ".join(body.split())):
        if len(clause) < 23 or len(clause) > 270 or INJECTION.search(clause):
            continue
        if CONTACT_TEXT.search(clause) or PRIVATE_LINE.search(clause) or PERSONAL_CONTEXT.search(clause):
            continue
        other_values = NUMERIC_RULE.sub("", clause)
        if re.search(r"[^\w\s.,!?;:'’()&/\-]", other_values) or re.search(r"[\d_]", other_values):
            continue
        words = WORD.findall(clause.casefold())
        if all(word in LEXICAL for word in words) and any(word in words for word in
               ("must", "should", "never", "only", "check", "verify", "apply", "use", "starts", "send", "keep", "ask", "review", "record", "mesti", "semak")):
            excerpts.append(clause)
    return tuple(excerpts[:3])
