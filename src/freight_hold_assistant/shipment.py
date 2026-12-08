"""Evidence synthesis and customer ownership checks over the local snapshot."""

import re
from collections import defaultdict
from dataclasses import asdict
from datetime import timedelta
from itertools import combinations

from .demurrage import RESPONSIBILITY, Hold, calculate, carrier_tariff
from .parsing import identifier, parse_date
from .privacy import CAUSE_PATTERNS

CAUSE_PARTY = {
    "classification": "customs", "valuation": "customs", "customs_query": "customs", "customs_exam": "customs",
    "permit": "permit_authority_or_applicant", "duty": "duty_payer", "freight_unpaid": "freight_payer",
    "shipper_document_error": "shipper", "congestion": "carrier_or_terminal", "vessel_delay": "carrier",
    "company_haulier": "company_haulier", "haulier_issue": "haulier", "rolled": "carrier",
    "empty_shortage": "carrier",
}
RESOLUTION = {"classification": "customs_release", "valuation": "customs_release", "customs_query": "customs_release",
              "customs_exam": "customs_release", "permit": "permit_approved", "duty": "duty_paid",
              "delivery_order": "delivery_order_released"}
DOC_TYPES = {"bill_of_lading", "invoice", "packing_list", "declaration"}


def resolve_job(db, vault, reference, *, owner=None):
    """Require a unique match first, then verify ownership in the same query."""
    ref = identifier(reference)
    if not re.fullmatch(r"[A-Z0-9]{6,45}", ref):
        return None
    job, bl, container = (vault.opaque(kind, ref) for kind in ("job", "bl", "container"))
    sql = """WITH matches AS (SELECT DISTINCT job FROM evidence WHERE job IS NOT NULL
        AND julianday(expires_at)>julianday('now') AND
        ((kind='job' AND (job=? OR json_extract(payload,'$.bl')=?)) OR
         (kind='container' AND json_extract(payload,'$.container')=?) OR
         (kind='tracker' AND (json_extract(payload,'$.bl')=? OR EXISTS (
             SELECT 1 FROM json_each(payload,'$.containers') WHERE value=?)))))
        SELECT job FROM matches WHERE (SELECT count(*) FROM matches)=1"""
    args = [job, bl, container, bl, container]
    if owner is not None:
        sql += """ AND (SELECT count(*) FROM evidence WHERE kind='job' AND job=matches.job
              AND julianday(expires_at)>julianday('now'))=1 AND EXISTS (SELECT 1 FROM evidence
              WHERE kind='job' AND job=matches.job AND julianday(expires_at)>julianday('now')
              AND json_extract(payload,'$.party')=? AND json_extract(payload,'$.owner_state')='verified')"""
        args.append(owner)
    match = db.execute(sql, args).fetchone()
    return match[0] if match else None


def authorized_for_chat(job, contact_rows, chat):
    """A link imported from the supplied simulator contact register requires unique ownership."""
    if not chat or job.get("owner_state") != "verified" or not job.get("party"):
        return False
    parties = {row.get("party") for row in contact_rows if row.get("chat") == chat}
    return parties == {job["party"]}


def event(code, date, state, row, containers=(), until=None, reported_on=None):
    return {"code": code, "date": date, "state": state, "source": row["id"],
            "containers": list(containers), "until": until, "reported_on": reported_on}


def build_timeline(rows, scenario_date):
    timeline = []
    direction = next(row["direction"] for row in rows if row["kind"] == "job")
    for row in rows:
        kind = row["kind"]
        containers = row.get("containers", ())
        if kind in {"job", "tracker"}:
            if row.get("planned"):
                timeline.append(event("estimated_movement", row["planned"], "planned", row, containers))
            if row.get("cut_off"):
                timeline.append(event("cut_off", row["cut_off"], "planned", row, containers))
        if kind == "container":
            for field, code in (("disch", "discharge"), ("gate_out", "gate_out"),
                                ("gate_in", "gate_in"), ("empty_rtn", "empty_return")):
                if day := row["dates"].get(field):
                    if field == "gate_out" and direction == "export":
                        code = "export_empty_gate_out"
                    timeline.append(event(code, day, "actual", row, (row["container"],)))
        if kind in {"customs", "permits"}:
            if row.get("applied"):
                code = "declaration_submitted" if kind == "customs" else "permit_applied"
                timeline.append(event(code, row["applied"], "actual", row))
            if row.get("approved") and row.get("code") in {"APR", "REL"}:
                code = "declaration_approved" if kind == "customs" else "permit_approved"
                timeline.append(event(code, row["approved"], "actual", row))
            if kind == "permits" and row.get("code") == "PND":
                # Application date is provenance for the pending status, not proof of the hold start.
                timeline.append(event("permit_status_pending", row.get("applied"), "actual", row))
        if kind == "posted_charge" and row.get("posted") and row.get("code") in {"DEM", "DET", "STO", "CRD"}:
            timeline.append(event("charge_posted", row["posted"], "actual", row))
        for fact in row.get("facts", ()):
            timeline.append(event(fact["code"], fact["date"], fact["state"], row, containers,
                                  fact.get("until"), fact.get("reported_on")))
    as_of = scenario_date.isoformat()
    for item in timeline:
        if item["reported_on"] and item["reported_on"] > as_of:
            item["state"] = "after_scenario"
        elif item["date"] and item["date"] > as_of and item["state"] != "planned":
            item["state"] = "after_scenario"
    return sorted(timeline, key=lambda item: (item["date"] or item["reported_on"] or "9999-12-31",
                                              item["code"], item["source"]))


def causes(timeline, scenario_date=None):
    evidence = defaultdict(list)
    historical = defaultdict(list)
    disputed = defaultdict(list)
    for item in timeline:
        code = item["code"]
        if code in CAUSE_PATTERNS and item["state"] == "contradicted":
            disputed[code].append(item["source"])
        if code not in CAUSE_PATTERNS or item["state"] != "reported":
            continue
        when = item["date"] or item["reported_on"]
        resolved = when and any(other["code"] == RESOLUTION.get(code) and other["state"] == "actual"
                                and other["date"] and other["date"] >= when
                                and (not item["containers"] or not other["containers"]
                                     or set(item["containers"]) & set(other["containers"])) for other in timeline)
        observed_end = item["until"] and scenario_date and item["until"] <= scenario_date.isoformat()
        (historical if resolved or observed_end else evidence)[code].append(item["source"])

    def rated(groups):
        return [{"cause": code, "operational_party": CAUSE_PARTY.get(code), "policy_payer": RESPONSIBILITY.get(code),
                 "sources": sorted(set(sources))} for code, sources in sorted(groups.items())]

    # A generic customs query is subsumed when corroborating detail names the query type.
    if "customs_query" in evidence and {"classification", "valuation"} & evidence.keys():
        del evidence["customs_query"]
    conflicts = {code: evidence[code] + disputed[code] for code in evidence.keys() & disputed.keys()}
    state = ("conflicting_evidence" if conflicts else "missing_evidence" if not evidence
             else "supported" if len(evidence) == 1 else "multiple_supported_causes")
    return {"state": state, "primary": next(iter(evidence)) if state == "supported" else None,
            "current": rated(evidence), "historical": rated(historical), "conflicts": rated(conflicts)}


def mismatches(rows):
    result = []
    comparable = set()
    single_container = len({row["container"] for row in rows if row["kind"] == "container"}) == 1
    for left, right in combinations([row for row in rows if row.get("document_type") in DOC_TYPES and not row.get("flags")], 2):
        if left["document_type"] == right["document_type"]:
            continue
        # Compare only known common scopes. A per-container and job-wide measure may differ legitimately.
        if not single_container and set(left.get("containers", ())) != set(right.get("containers", ())):
            continue
        for field in ("consignee", "weight", "quantity"):
            a, b = left.get(field), right.get(field)
            if not a or not b:
                continue
            if field != "consignee" and a.partition(":")[2] != b.partition(":")[2]:
                result.append({"field": field, "state": "incompatible_units", "sources": [left["id"], right["id"]]})
                continue
            comparable.add(field)
            if a != b:
                result.append({"field": field, "state": "mismatch", "sources": [left["id"], right["id"]]})
    return {"issues": result, "insufficient_comparison": sorted({"consignee", "weight", "quantity"} - comparable)}


def charge_estimates(job, rows, timeline, scenario_date, tariff_rows, carrier_names, policy_ready):
    containers = defaultdict(list)
    for row in rows:
        if row["kind"] == "container":
            containers[row["container"]].append(row)
    posted = [{"code": row["code"], "amount": row["amount"], "currency": row["currency"], "source": row["id"],
               "scope": "job", "container_attribution": "ambiguous" if len(containers) > 1 else "unconfirmed"}
              for row in rows if row["kind"] == "posted_charge" and row["code"] in {"DEM", "DET", "STO", "CRD"}]
    if not policy_ready:
        return {"posted": posted, "containers": [], "flags": ["policy_version_unverified"]}

    results = []
    for token, container_rows in sorted(containers.items()):
        sizes = {row["size"] for row in container_rows if row["size"]}
        size = next(iter(sizes)) if len(sizes) == 1 else None
        is_scoped = lambda item: token in item["containers"] and len(item["containers"]) == 1
        relevant = [item for item in timeline if is_scoped(item) or (len(containers) == 1 and not item["containers"])]
        carriers = {row["carrier"] for row in rows if row.get("carrier") and
                    (token in row.get("containers", ()) or not row.get("containers"))}
        carrier = carrier_names.get(next(iter(carriers))) if len(carriers) == 1 else None
        flags = set()
        if len(containers) > 1 and any(item["code"] in CAUSE_PATTERNS and item["state"] == "reported"
                                       and len(item["containers"]) != 1 for item in timeline):
            flags.add("job_cause_not_attributed_to_container")
        if len(carriers) > 1:
            flags.add("conflicting_carrier_evidence")
        if not size:
            flags.add("conflicting_container_sizes" if sizes else "missing_container_size")

        def movement(*codes):
            candidates = {(item["date"], item["source"]) for item in relevant if item["state"] == "actual"
                          and item["date"] and item["code"] in codes}
            days = {day for day, _ in candidates}
            if len(days) > 1:
                flags.add(f"conflicting_{codes[0]}_dates")
            return (parse_date(next(iter(days))) if len(days) == 1 else None,
                    sorted({source for _, source in candidates}), len(days) > 1)

        holds = tuple(Hold(item["code"], parse_date(item["date"]), parse_date(item["until"]), (item["source"],))
                      for item in relevant if item["code"] in CAUSE_PATTERNS and item["state"] == "reported")
        cases = [("import_combined", movement("discharge"), movement("empty_return"))] if job["direction"] == "import" else [
            ("export_detention", movement("empty_pickup", "export_empty_gate_out"), movement("export_gate_in", "gate_in"))]
        if job["direction"] == "export" and any(item["code"] == "rolled" and item["state"] == "reported" for item in relevant):
            cases.append(("export_storage", movement("export_gate_in", "gate_in"), movement("loaded")))
        entries = []
        for kind, (start, start_sources, _), (stop, stop_sources, end_conflict) in cases:
            local_flags = set()
            if start is None:
                local_flags.add("missing_or_conflicting_start")
            provisional = stop is None and not end_conflict and job.get("status") in {"HLD", "QRY", "OPN", "BKD"}
            if provisional:
                stop = scenario_date + timedelta(days=1)
            if stop is None:
                local_flags.add("missing_or_conflicting_end")
            tariff = carrier_tariff(tariff_rows, carrier, start) if carrier and start and kind != "export_storage" else None
            if tariff is None and kind != "export_storage":
                local_flags.add("missing_or_conflicting_tariff")
            result = None
            if not local_flags and size:
                try:
                    clock_holds = tuple(hold for hold in holds if hold.cause in {"rolled", "congestion"}) if kind == "export_storage" else holds
                    result = asdict(calculate(kind, size, start, stop, tariff, clock_holds, provisional=provisional))
                except ValueError:
                    local_flags.add("invalid_charge_period")
            entries.append({"kind": kind, "calculation": result, "flags": sorted(local_flags),
                            "sources": sorted(set(start_sources + stop_sources)),
                            "tariff_rows": list(tariff.reference_rows) if tariff else []})
        results.append({"container": token, "charges": entries, "flags": sorted(flags)})
    return {"posted": posted, "containers": results, "flags": [] if containers else ["missing_container_evidence"]}


def summarize(records, scenario_date, tariff_rows, carrier_names, policy_ready):
    grouped = defaultdict(list)
    for row in records:
        if row["job"] and not row.get("untrusted_instruction"):
            grouped[row["job"]].append(row)
    for job, rows in grouped.items():
        headers = [row for row in rows if row["kind"] == "job"]
        if len(headers) != 1:
            continue
        timeline = build_timeline(rows, scenario_date)
        yield {"id": f"assessment-{job}", "kind": "assessment", "job": job, "timeline": timeline,
               "causes": causes(timeline, scenario_date), "mismatches": mismatches(rows),
               "d_and_d": charge_estimates(headers[0], rows, timeline, scenario_date, tariff_rows,
                                            carrier_names, policy_ready)}
