"""TAR-01 v3 and POL-01 v2 for the supplied scenario only."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .parsing import decimal, header, identifier, parse_date

CENT = Decimal("0.01")
RESPONSIBILITY = {
    "classification": "consignee", "valuation": "consignee", "permit": "consignee",
    "duty": "consignee", "customs_exam": "consignee_waiver_may_be_requested",
    "freight_unpaid": "consignee_recoverable_from_shipper",
    "shipper_document_error": "consignee_recoverable_from_shipper",
    "congestion": "claim_from_carrier_or_terminal",
    "company_haulier": "company_with_supervisor_approval",
    "rolled": "claim_from_carrier", "empty_shortage": "claim_from_carrier",
}


@dataclass(frozen=True)
class Tier:
    days: int | None
    rate20: Decimal
    rate40: Decimal


@dataclass(frozen=True)
class Tariff:
    import_free: int
    export_free: int
    tiers: tuple[Tier, ...]
    reference_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class Hold:
    cause: str
    start: date | None
    end: date | None
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Allocation:
    cause: str | None
    party: str | None
    days: int
    amount: Decimal
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Charge:
    kind: str
    elapsed_days: int
    free_days: int
    chargeable_days: int
    amount: Decimal
    allocations: tuple[Allocation, ...]
    flags: tuple[str, ...]


def current_rules(register, as_of: date) -> bool:
    """Fail closed if the current effective versions differ from the implemented policy."""
    expected = {"TAR-01": "3", "POL-01": "2"}
    for code, version in expected.items():
        current = [row for _, row in register if row.get("doc_code", "").upper() == code
                   and row.get("status", "").casefold() == "current"]
        if len(current) != 1:
            return False
        row = current[0]
        effective = parse_date(row.get("effective_date"))
        if row.get("version") != version or not effective or effective > as_of:
            return False
    return True


def carrier_tariff(rows, carrier: str, start: date) -> Tariff | None:
    group = []
    for line, row in rows:
        effective = parse_date(row.get("valid_from"))
        codes = {identifier(row.get("carrier_code")), identifier(row.get("carrier"))}
        if identifier(carrier) in codes and effective and effective <= start:
            group.append((effective, line, row))
    if not group:
        return None
    latest = max(item[0] for item in group)
    applicable = [(line, row) for effective, line, row in group if effective == latest]
    try:
        free_days = {(int(row["import_combined_free_days"]), int(row["export_empty_detention_free_days"]))
                     for _, row in applicable}
        if len(free_days) != 1:
            return None
        import_free, export_free = free_days.pop()
        if min(import_free, export_free) < 0:
            return None
        tiers = []
        for _, row in applicable:
            days = None if header(row["tier_days"]) == "thereafter" else int(row["tier_days"])
            rate20, rate40 = (decimal(row[f"rate_{size}ft_rm_per_day"]) for size in (20, 40))
            if rate20 is None or rate40 is None or min(rate20, rate40) < 0 or (days is not None and days < 1):
                return None
            tiers.append(Tier(days, rate20, rate40))
        if tiers[-1].days is not None or any(tier.days is None for tier in tiers[:-1]):
            return None
        if len({tier.days for tier in tiers}) != len(tiers):
            return None
        return Tariff(import_free, export_free, tuple(tiers), tuple(line for line, _ in applicable))
    except (KeyError, ValueError, IndexError):
        return None


def calculate(kind: str, size: int, start: date, end: date, tariff: Tariff | None,
              holds: tuple[Hold, ...] = (), *, provisional: bool = False) -> Charge:
    """Count [start, end) in calendar days. An open clock has an explicit provisional end."""
    if size not in (20, 40) or end < start or (end - start).days > 3660:
        raise ValueError("Invalid size or charge period.")
    elapsed = (end - start).days
    match kind:
        case "export_storage":
            free = 4
            tiers = (Tier(None, Decimal(30), Decimal(60)),)
        case "import_combined" | "export_detention" if tariff is not None:
            free = tariff.import_free if kind == "import_combined" else tariff.export_free
            tiers = tariff.tiers
        case _:
            raise ValueError("Unknown charge type or missing tariff.")
    chargeable = max(0, elapsed - free)
    remaining = chargeable
    amount = Decimal(0)
    for tier in tiers:
        used = remaining if tier.days is None else min(remaining, tier.days)
        amount += used * (tier.rate20 if size == 20 else tier.rate40)
        remaining -= used
    if remaining:
        raise ValueError("Incomplete tariff tiers.")
    amount = amount.quantize(CENT, rounding=ROUND_HALF_UP)
    allocations, flags = allocate(start, end, chargeable, amount, holds)
    if provisional:
        flags.add("provisional_open_clock")
    return Charge(kind, elapsed, free, chargeable, amount, allocations, tuple(sorted(flags)))


def allocate(start: date, end: date, chargeable: int, amount: Decimal,
             holds: tuple[Hold, ...]) -> tuple[tuple[Allocation, ...], set[str]]:
    flags = set()
    days_by_cause: dict[str, set[date]] = {}
    references: dict[str, set[str]] = {}
    for hold in holds:
        if hold.start is None or hold.end is None or hold.end <= hold.start:
            flags.add("uncertain_hold_dates")
            continue
        first, stop = max(start, hold.start), min(end, hold.end)
        if first >= stop:
            continue
        covered = {first + timedelta(days=i) for i in range((stop - first).days)}
        days_by_cause.setdefault(hold.cause, set()).update(covered)
        references.setdefault(hold.cause, set()).update(hold.evidence)
    if not chargeable:
        return (), flags

    all_days = set().union(*days_by_cause.values())
    if sum(map(len, days_by_cause.values())) > len(all_days):
        flags.add("overlapping_causes")
    if len(all_days) > chargeable and len(days_by_cause) > 1:
        flags.add("competing_causes_exceed_chargeable_days")

    result = []
    allocated_days = 0
    allocated_amount = Decimal(0)
    excess = max(0, len(all_days) - chargeable)
    for cause, days in sorted(days_by_cause.items()):
        competing = set().union(*(other for name, other in days_by_cause.items() if name != cause))
        guaranteed = max(0, len(days - competing) - excess)
        if not guaranteed:
            continue
        # Round cumulative shares so allocations reconcile to the cent without allocating a negative residual.
        allocated_days += guaranteed
        rounded_total = (amount * allocated_days / chargeable).quantize(CENT, rounding=ROUND_HALF_UP)
        share = rounded_total - allocated_amount
        allocated_amount = rounded_total
        party = RESPONSIBILITY.get(cause)
        if party is None:
            flags.add("responsibility_not_specified")
        result.append(Allocation(cause, party, guaranteed, share, tuple(sorted(references[cause]))))
    if chargeable > allocated_days:
        flags.add("unallocated_cause_days")
        result.append(Allocation(None, None, chargeable - allocated_days, amount - allocated_amount, ()))
    return tuple(result), flags
