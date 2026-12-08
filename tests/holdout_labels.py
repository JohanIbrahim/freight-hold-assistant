"""Frozen synthetic labels for the final audit. Keep these out of development tuning."""

SHIPMENTS = (
    ("IM410271", "I", "Kastam valuation query.", None, "supported", "valuation"),
    ("EX790432", "E", "Booking rolled to next sailing.", None, "supported", "rolled"),
    ("EX790433", "E", "Expected departure 22/11/2026.", None, "missing_evidence", None),
    ("IM410272", "I", "Permit pending.", "No permit pending.", "conflicting_evidence", None),
)

RETRIEVAL = (
    ("en", "How should the team handle a missing verified gross mass before export?", "SOP-EXP-01"),
    ("en", "What steps apply when customs wants a physical examination of import cargo?", "SOP-IMP-03"),
    ("en", "What is the procedure when the freight bill remains unpaid?", "SOP-IMP-06"),
    ("ms", "Kontena dipilih untuk pemeriksaan fizikal kastam. Bagaimana urus pemeriksaan?", "SOP-IMP-03"),
    ("ms", "Apakah semakan apabila nilai dalam invois dipersoal oleh kastam?", "SOP-IMP-02"),
    ("ms", "Bilakah caj simpanan eksport mula dikira selepas masuk terminal?", "TAR-01"),
    ("en", "What is the molecular structure of benzene?", None),
    ("ms", "Bagaimana menanam pokok cili dalam pasu?", None),
)
