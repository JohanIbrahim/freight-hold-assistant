"""Reviewed summaries bound to exact sections of the supplied procedure editions."""

import hashlib

# Keep the summaries free of names and operational identifiers. A substantive change to a section
# invalidates its reviewed summary even when the register entry was not updated.
RULES = {
    ("GDE-01", "1", "3.1"): ("78359ed0f78f6cf4dcc5d339", "For exports, gather the booking confirmation, commercial invoice, packing list, export declaration and verified gross mass."),
    ("SOP-EXP-01", "3", "3.2"): ("ebd27e82fb2319587f85ee56", "After a missed cut-off, ask the carrier that day for the next vessel and revised cut-off."),
    ("SOP-EXP-01", "3", "4.3"): ("cb82fdad6a1011c1131f5a57", "Do not estimate the verified gross mass for the exporter."),
    ("SOP-EXP-02", "3", "3.2"): ("f792f9a3c11c4599fe7c571a", "Before replying to a K2 query, verify the declared value and classification against the invoice."),
    ("SOP-EXP-02", "3", "3.3"): ("5cb8cc4210cdb5cc94ebfccb", "Keep the gate-in booking on hold until K2 approval."),
    ("SOP-EXP-02", "3", "4.3"): ("1e1fa06766d7f5a46a3e42b3", "Controlled goods may enter the terminal only once licensed."),
    ("SOP-EXP-03", "3", "3.1"): ("6d7522571be9e8a2854a17cf", "Ask the carrier for written confirmation of the roll-over and its reason."),
    ("SOP-EXP-03", "3", "4.1"): ("52341e0c594cb1d8ad4ea41a", "For an empty container shortage, ask the carrier that day for an alternative depot or a release date."),
    ("SOP-IMP-01", "3", "3.1"): ("0525c41ceff00dc09d9000e6", "Open the classification query that working day and record the officer's question verbatim."),
    ("SOP-IMP-01", "3", "3.3"): ("f926a0cb18764f56090c2101", "Send the written classification response within three working days after the query."),
    ("SOP-IMP-01", "3", "3.5"): ("c77c1e480d53bfc2ce212c66", "Follow up on the classification query each working day until release."),
    ("SOP-IMP-02", "3", "3.1"): ("bb45366419fc8b731319667f", "Request proof of the price paid within one working day for a valuation query."),
    ("SOP-IMP-02", "3", "3.2"): ("364943e1af0ab34cf5a02891", "Compare the amount and currency on the invoice, bank slip and contract."),
    ("SOP-IMP-02", "3", "3.4"): ("b8ea284beac7d1469b2290a7", "Send the valuation response within five working days."),
    ("SOP-IMP-03", "3", "3.1"): ("3fc282f0fbe6b05d1130ab38", "Arrange the examination slot with the terminal that day."),
    ("SOP-IMP-03", "3", "3.4"): ("604e5dc3f58020732fa3bc29", "Capture the seal numbers on both sides of the physical examination."),
    ("SOP-IMP-04", "3", "3.1"): ("9095018ada60df5414d10e37", "Verify the HS code against the permit reference before the vessel arrives."),
    ("SOP-IMP-04", "3", "3.2"): ("375f2307e3afb235e8076bcf", "Notify the customer in writing that day that release requires approval."),
    ("SOP-IMP-04", "3", "3.4"): ("332549d0b5fa0856af4ec431", "Use the correct company's permit when submitting the import declaration."),
    ("SOP-IMP-05", "3", "3.1"): ("489edebccdae2e0d821b5760", "Inform the customer of the duty and tax on the day they are assessed."),
    ("SOP-IMP-05", "3", "3.2"): ("9bd067bbfd67b09607389cb9", "Advance duty on behalf of a customer only with signed credit approval."),
    ("SOP-IMP-06", "3", "3.1"): ("ced02e593946d1fa7ac42d19", "Ask the carrier that day why it is holding the delivery order and what amount is outstanding."),
    ("SOP-IMP-06", "3", "3.3"): ("2b821381737736d3cf763445", "Check whether the carrier requires a telex release or the original bill of lading."),
    ("SOP-IMP-06", "3", "3.4"): ("8b67036b8cc3150edc61b1d3", "Collect the delivery order within four working hours after the carrier confirms payment."),
    ("SOP-IMP-07", "3", "3.1"): ("e3ac6807a258cff89a382b86", "Log each discrepancy against its document and field."),
    ("SOP-IMP-07", "3", "3.2"): ("7cf526de6d9f2d867bfc174c", "Ask the shipper for a corrected bill of lading or invoice that day."),
    ("SOP-IMP-07", "3", "3.4"): ("fd3c9a6e9c55efb084e81fb4", "Amend or refile the declaration after receiving the corrected document."),
    ("SOP-IMP-08", "3", "3.1"): ("16fbe38bb3ec869946921a62", "Update the estimated arrival from the carrier's notice and inform the customer that day."),
    ("SOP-IMP-08", "3", "4.1"): ("bb74c0062f1e342edde8ec14", "Log the terminal notice and the date and time of each failed gate booking."),
    ("SOP-IMP-09", "3", "3.1"): ("fa4555a5caa650e538c58aa5", "Confirm in writing both the reason and the earliest possible delivery date."),
    ("SOP-IMP-09", "3", "4.1"): ("b44c04b4d8f2368147bcfc6f", "Request another approved haulier that day."),
    ("TAR-01", "3", "1.2"): ("c65009f0b04a6c90eb5510e7", "Import demurrage and detention share a free period beginning on the discharge date."),
    ("TAR-01", "3", "1.3"): ("262c55fbcb458ecad6b0a02f", "For export detention, the clock begins at empty container pickup."),
    ("TAR-01", "3", "3.1"): ("d193196a04d396525584a802", "Apply tariff tiers sequentially to each container."),
    ("TAR-01", "3", "4.1"): ("29606e89e3c5df5a6be08da0", "After four free days, storage costs RM30 per day for a 20-foot rolled export box or RM60 for a 40-foot box."),
}


def verified_rule(code, version, section, body):
    stored = RULES.get((code, version, section))
    if stored and hashlib.sha256(" ".join(body.casefold().split()).encode()).hexdigest()[:24] == stored[0]:
        return stored[1]
    return None
