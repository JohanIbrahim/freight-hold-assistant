"""Bounded, grounded evidence selection and policy-controlled manual handover."""

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .citations import CitationResolver
from .config import PROJECT_ROOT
from .privacy import mask_message
from .rag_corpus import Chunk
from .rag_mask import INJECTION, Projection, project
from .retrieval import NO_MATCH, IndexUnavailable, candidates, ensure_tables, rank, verified_metadata
from .shipment import authorized_for_chat

PROMPT_VERSION = "rag_select_v2"
PROMPT_PATH = PROJECT_ROOT / "prompts" / f"{PROMPT_VERSION}.txt"
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["status", "ids"], "properties": {
    "status": {"enum": ["answer", "unsupported"]},
    "ids": {"type": "array", "maxItems": 4, "uniqueItems": True, "items": {"type": "string", "pattern": "^C[1-8]$"}},
}}


@dataclass(frozen=True)
class Candidate:
    text: str
    kind: str
    source: Chunk | None = None
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Response:
    content: str
    tokens_in: int | None = None
    tokens_out: int | None = None


class ProviderFailure(ValueError):
    def __init__(self, code, retryable=False):
        super().__init__(code)
        self.code, self.retryable = code, retryable


class Provider:
    def __init__(self, mode, model="", base="http://127.0.0.1:11434", timeout=15, api_key=""):
        self.mode, self.model, self.timeout = mode, model, timeout
        if mode not in {"disabled", "mock", "ollama", "openai_compatible"}:
            raise ValueError("Invalid local AI provider.")
        self.identity = hashlib.sha256(json.dumps([mode, model, base]).encode()).hexdigest()[:24]
        self.api_key = api_key
        if mode in {"ollama", "openai_compatible"}:
            endpoint = urlsplit(base)
            if (endpoint.scheme != "http" or endpoint.hostname is None or
                    not ipaddress.ip_address(endpoint.hostname).is_loopback or endpoint.username or endpoint.password or
                    endpoint.query or endpoint.fragment or endpoint.path not in {"", "/", "/v1", "/v1/"} or
                    not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", model)):
                raise ValueError("Use a loopback HTTP provider and a valid local model name.")
            self.host, self.port = endpoint.hostname, endpoint.port or 80

    def complete(self, prompt, data) -> Response:
        if self.mode == "disabled":
            raise ProviderFailure("model_unavailable")
        if self.mode == "mock":
            # Deliberate test double. Its output must pass the same validation as any provider.
            limit = 4 if data["mode"] == "customer" else 2
            ids = [item["id"] for item in data["candidates"][:limit]]
            return Response(json.dumps({"status": "answer" if ids else "unsupported", "ids": ids}))
        messages = [{"role": "system", "content": prompt}, {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]
        payload = {"model": self.model, "messages": messages, "stream": False}
        if self.mode == "ollama":
            route = "/api/chat"
            payload.update(format=SCHEMA, options={"temperature": 0, "num_predict": 180})
        else:
            route = "/v1/chat/completions"
            payload.update(response_format={"type": "json_schema", "json_schema": {"strict": True, "name": "selection", "schema": SCHEMA}},
                           temperature=0, max_tokens=180)
        deadline = time.monotonic() + self.timeout
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            headers = {"Content-Type": "application/json", "Connection": "close"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            connection.request("POST", route, json.dumps(payload).encode(), headers)
            sock = connection.sock
            result = connection.getresponse()
            if result.status != 200:
                raise ProviderFailure("model_unavailable", result.status in {408, 429, 500, 502, 503, 504})
            chunks = bytearray()
            while not result.isclosed():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderFailure("model_timeout", True)
                if sock:
                    sock.settimeout(remaining)
                block = result.read1(4096)
                if not block:
                    break
                chunks.extend(block)
                if len(chunks) > 32_768:
                    raise ProviderFailure("unsafe_model_output")
            api = json.loads(chunks)
            if self.mode == "ollama":
                if api.get("done_reason") == "length" or api.get("message", {}).get("tool_calls"):
                    raise ProviderFailure("unsafe_model_output")
                return Response(api["message"]["content"], safe_count(api.get("prompt_eval_count")), safe_count(api.get("eval_count")))
            completion = api["choices"][0]
            if completion.get("finish_reason") != "stop" or completion.get("message", {}).get("tool_calls"):
                raise ProviderFailure("unsafe_model_output")
            usage = api.get("usage") or {}
            return Response(completion["message"]["content"], safe_count(usage.get("prompt_tokens")), safe_count(usage.get("completion_tokens")))
        except (TimeoutError, socket.timeout) as error:
            raise ProviderFailure("model_timeout", True) from error
        except (OSError, http.client.HTTPException) as error:
            raise ProviderFailure("model_unavailable", True) from error
        except (UnicodeError, json.JSONDecodeError, TypeError, KeyError, IndexError, AttributeError) as error:
            raise ProviderFailure("unsafe_model_output") from error
        finally:
            connection.close()


def safe_count(value):
    return value if type(value) is int and 0 <= value <= 10_000_000 else None


def validate_selection(content, choices):
    def strict_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate response key.")
        return obj

    if not isinstance(content, str) or len(content) > 1000:
        raise ProviderFailure("unsafe_model_output")
    try:
        output = json.loads(content, object_pairs_hook=strict_object)
    except ValueError as error:
        raise ProviderFailure("invalid_structured_output") from error
    if not isinstance(output, dict) or output.keys() != {"status", "ids"} or not isinstance(output["ids"], list):
        raise ProviderFailure("invalid_structured_output")
    ids = output["ids"]
    if output["status"] == "unsupported" and not ids:
        return ()
    if output["status"] != "answer" or not 1 <= len(ids) <= 4 or any(not isinstance(item, str) for item in ids):
        raise ProviderFailure("invalid_structured_output")
    if len(set(ids)) != len(ids) or any(item not in choices for item in ids):
        raise ProviderFailure("invalid_citation")
    return tuple(ids)


MONEY_COMPLAINT = re.compile(r"\b(?:disput\w*|complain\w*|unfair|overcharg\w*|overbill\w*|refund|waiv\w*|wrong charge|incorrect charge|too (?:high|expensive|much)|pertikai\w*|aduan|tidak adil|terlebih caj|bayaran balik|terlalu mahal|caj salah)\b", re.I)
LEGAL_THREAT = re.compile(r"\b(?:sue|lawsuit|litigation|legal action|my lawyer|our lawyer|court action|saman|peguam|tindakan undang-undang|mahkamah)\b", re.I)
PERSONAL_REQUEST = re.compile(r"(?:send|give|show|share|need|request|want|what is|berikan|kongsi|hantar|minta).{0,90}(?:nric|passport|identity card|phone number|home address|personal data|signature|kad pengenalan|nombor telefon|alamat rumah|data peribadi)", re.I | re.S)


def handover_reason(message):
    if INJECTION.search(message):
        return "instruction_attempt"
    if LEGAL_THREAT.search(message):
        return "legal_threat"
    if PERSONAL_REQUEST.search(message):
        return "personal_data_request"
    if MONEY_COMPLAINT.search(message):
        return "money_complaint"
    return None


CAUSE_LABELS = {"classification": "a customs classification query", "valuation": "a customs valuation query",
                "permit": "pending permit approval", "duty": "an outstanding duty payment",
                "customs_exam": "a customs examination", "freight_unpaid": "outstanding freight payment",
                "shipper_document_error": "a discrepancy in the shipper's documents", "document_mismatch": "a document discrepancy",
                "delivery_order": "an unreleased delivery order", "congestion": "port or terminal congestion",
                "vessel_delay": "a vessel delay", "company_haulier": "a haulage issue", "haulier_issue": "a haulage issue",
                "missed_cutoff": "a missed cut-off", "vgm": "a missing or unresolved verified gross mass",
                "rolled": "a carrier roll-over", "empty_shortage": "an empty container shortage", "customs_query": "a customs query"}
EVENT_LABELS = {"discharge": "discharged", "empty_return": "the empty container was returned",
                "export_gate_in": "the container entered the terminal", "gate_in": "the container entered the terminal",
                "loaded": "loaded", "departure": "departed", "customs_release": "released by customs",
                "permit_approved": "permit approval was recorded", "declaration_approved": "declaration approval was recorded",
                "delivery_order_released": "the delivery order was released"}


def shipment_candidates(assessment, intents, evidence_ids) -> list[Candidate]:
    result = []
    if "hold" in intents:
        causes = assessment.get("causes", {})
        if causes.get("state") != "supported" or causes.get("primary") not in CAUSE_LABELS:
            return []
        primary = causes["primary"]
        sources = next((item["sources"] for item in causes["current"] if item["cause"] == primary), ())
        if sources and set(sources) <= evidence_ids:
            result.append(Candidate(f"The shipment evidence points to {CAUSE_LABELS[primary]}.", "shipment", evidence=tuple(sources)))
    if "status" in intents:
        for event in reversed(assessment.get("timeline", [])):
            if (event["state"] == "actual" and event["source"] in evidence_ids and event["code"] in EVENT_LABELS and
                    isinstance(event["date"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", event["date"])):
                result.append(Candidate(f"On {event['date']}, the records show {EVENT_LABELS[event['code']]}.",
                                        "shipment", evidence=(event["source"],)))
                break
        else:
            return []
    if "charges" in intents:
        containers = assessment.get("d_and_d", {}).get("containers", [])
        entries = containers[0]["charges"] if len(containers) == 1 else []
        valid = []
        for entry in entries:
            calculation = entry.get("calculation")
            refs = entry.get("sources", [])
            if (calculation and not entry.get("flags") and "provisional_open_clock" not in calculation.get("flags", []) and
                    refs and set(refs) <= evidence_ids and re.fullmatch(r"[0-9]{1,9}\.[0-9]{2}", str(calculation["amount"])) and
                    type(calculation["chargeable_days"]) is int and 0 <= calculation["chargeable_days"] <= 3660):
                label = {"import_combined": "combined demurrage and detention", "export_detention": "export detention",
                         "export_storage": "export storage"}.get(entry["kind"])
                if label:
                    valid.append(Candidate(f"The estimated {label} charge is RM{calculation['amount']} for {calculation['chargeable_days']} chargeable days.",
                                           "shipment", evidence=tuple(refs)))
        if not valid or len(valid) != len(entries):
            return []
        result.extend(valid)
    return result


def customer_selection_complete(selected, choices):
    return set(selected) == set(choices)


class Harness:
    def __init__(self, db, company, scenario, vault, provider, embedder, *, citation_port=8846,
                 minimum_score=0.78, attempts=2, log_days=7):
        self.db, self.company, self.scenario = db, company, scenario
        self.provider, self.embedder = provider, embedder
        self.resolver = CitationResolver(company, vault, citation_port)
        self.attempts, self.log_days, self.minimum_score = min(max(attempts, 1), 3), log_days, minimum_score
        ensure_tables(db)

    def trace(self, started, outcome, attempts=0, usage=(None, None), cached=False, count=0):
        now = datetime.now(timezone.utc)
        data = {"prompt_version": PROMPT_VERSION, "provider": self.provider.mode, "model_fingerprint": self.provider.identity,
                "outcome": outcome, "attempts": attempts, "duration_ms": round((time.monotonic() - started) * 1000),
                "input_tokens": usage[0], "output_tokens": usage[1], "cache_hit": cached, "candidates": count}
        self.db.execute("INSERT INTO run_log (summary, created_at, expires_at) VALUES (?, ?, ?)",
                        (json.dumps(data), now.isoformat(), (now + timedelta(days=self.log_days)).isoformat()))

    def manual(self, begin, reason, attempts=0, count=0, usage=(None, None), policy=None):
        self.trace(begin, reason, attempts, usage, count=count)
        result = {"status": "manual_handover", "reason": reason, "draft": None, "mock": self.provider.mode == "mock"}
        if reason in {"no_matching_evidence", "unsupported_model_decision"}:
            result["message"] = NO_MATCH
        if reason in {"sender_not_linked", "unclear_shipment_reference"}:
            result["routing_guidance"] = "Please contact your account handler."
        if policy:
            result["policy"] = policy
        return result

    def ask(self, question, *, kind="all"):
        begin = time.monotonic()
        masked = project(question)
        if masked.injected:
            return self.manual(begin, "instruction_attempt")
        if self.embedder is None:
            return self.manual(begin, "embedding_unavailable")
        try:
            snapshot, rows = candidates(self.db, self.company, self.scenario, self.embedder)
            kinds = ("procedure", "case") if kind == "all" else (kind,)
            matches = [hit for item in kinds for hit in rank(rows, masked, embedder=self.embedder, grounds=True,
                        kind=item, minimum_score=self.minimum_score, limit=4 if item == "procedure" else 2)]
            choices = [Candidate(claim, hit.chunk.kind, hit.chunk) for hit in matches for claim in hit.chunk.claims]
            return self.select(begin, masked.text, choices, snapshot["corpus"], mode="staff")
        except IndexUnavailable as error:
            return self.manual(begin, str(error))

    def draft(self, message, *, chat, job, contacts, assessment, evidence_ids):
        begin = time.monotonic()
        try:
            meta, rows = candidates(self.db, self.company, self.scenario)
            policy = {chunk.section: chunk for chunk, _ in rows if chunk.document == "POL-02" and chunk.version == "4"}
            if not meta["policy"]:
                return self.manual(begin, "communication_policy_unverified")
            policy_sections = ("1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "3.3", "3.4", "5.1")
            policy_links = {section: asdict(self.resolver.citation(self.db, policy[section], authorised=True))
                            for section in policy_sections if section in policy}
            if len(policy_links) != len(policy_sections):
                return self.manual(begin, "communication_policy_unverified")
            if reason := handover_reason(message):
                return self.manual(begin, reason, policy=policy_links["5.1"])
            if not job:
                return self.manual(begin, "unclear_shipment_reference", policy=policy_links["5.1"])
            if not authorized_for_chat(job, contacts, chat):
                return self.manual(begin, "sender_not_linked", policy=policy_links["1.2"])
            masked = mask_message(message)
            choices = shipment_candidates(assessment or {}, masked.intents, evidence_ids)
            if not choices:
                return self.manual(begin, "unsupported_shipment_evidence", policy=policy_links["3.3"])
            return self.select(begin, " ".join(masked.intents), choices, meta["corpus"], mode="customer",
                               approval=policy_links["2.1"])
        except IndexUnavailable:
            return self.manual(begin, "communication_policy_unverified")

    def select(self, begin, question, candidates, corpus, *, mode, approval=None):
        if not candidates:
            return self.manual(begin, "no_matching_evidence")
        choices = {f"C{index}": option for index, option in enumerate(candidates[:8], 1)}
        citations = {}
        valid_choices = {}
        for key, item in choices.items():
            try:
                if item.source:
                    citations[key] = asdict(self.resolver.citation(self.db, item.source, authorised=True))
                valid_choices[key] = item
            except IndexUnavailable:
                continue
        if not valid_choices:
            return self.manual(begin, "citation_source_unavailable")
        content = {"mode": mode, "question": question[:700], "candidates": [
            {"id": key, "kind": item.kind, "text": item.text} for key, item in valid_choices.items()]}
        prompt = PROMPT_PATH.read_text(encoding="utf-8")
        fingerprint = [PROMPT_VERSION, hashlib.sha256(prompt.encode()).hexdigest(), self.provider.identity, corpus,
                       str(self.scenario), content, [(item.source.id if item.source else item.evidence) for item in valid_choices.values()]]
        key = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        now = datetime.now(timezone.utc)
        stored = self.db.execute("SELECT selected FROM rag_cache WHERE id = ? AND expires_at > ?", (key, now.isoformat())).fetchone()
        tokens_in, tokens_out = None, None
        attempts = 0
        if stored:
            try:
                selected = validate_selection(stored[0], valid_choices)
            except ProviderFailure:
                return self.manual(begin, "invalid_cached_output")
        else:
            # Do not hold the store's write lock while calling a local provider.
            self.db.commit()
            for attempts in range(1, self.attempts + 1):
                try:
                    response = self.provider.complete(prompt, content)
                    tokens_in, tokens_out = response.tokens_in, response.tokens_out
                    selected = validate_selection(response.content, valid_choices)
                    if selected and mode == "customer" and not customer_selection_complete(selected, valid_choices):
                        return self.manual(begin, "unsupported_model_decision", attempts, len(valid_choices),
                                           (tokens_in, tokens_out))
                    break
                except ProviderFailure as error:
                    if not error.retryable or attempts == self.attempts:
                        return self.manual(begin, error.code, attempts, len(valid_choices), (tokens_in, tokens_out))
                    time.sleep(0.10 * attempts)
            if selected:
                try:
                    if verified_metadata(self.db, self.company, self.scenario)["corpus"] != corpus:
                        raise IndexUnavailable("index_changed")
                    for item_id in selected:
                        if source := valid_choices[item_id].source:
                            self.resolver.source(self.db, source, authorised=True)
                except IndexUnavailable as error:
                    return self.manual(begin, str(error), attempts, len(valid_choices), (tokens_in, tokens_out))
                self.db.execute("INSERT OR REPLACE INTO rag_cache VALUES (?, ?, ?, ?)", (key,
                                json.dumps({"status": "answer", "ids": selected}), (now + timedelta(hours=1)).isoformat(), now.isoformat()))
        if not selected:
            return self.manual(begin, "unsupported_model_decision", attempts, len(valid_choices), (tokens_in, tokens_out))
        claims = []
        for selected_id in selected:
            item = valid_choices[selected_id]
            claim = {"text": item.text, "kind": item.kind}
            if selected_id in citations:
                claim["citation"] = citations[selected_id]
                if item.source.kind == "case":
                    claim["historical_only"] = True
                    review = self.resolver.case_quality(self.db, item.source, authorised=True)
                    claim["quality_flags"] = sorted({entry["flag"] for entry in review})
                    claim["quality_review"] = review
            else:
                claim["evidence"] = item.evidence
            claims.append(claim)
        self.trace(begin, "grounded_selection", attempts, (tokens_in, tokens_out), bool(stored), len(valid_choices))
        result = {"status": "answered", "claims": claims, "mock": self.provider.mode == "mock"}
        if mode == "customer":
            result.update(status="draft_for_review", draft=" ".join(claim["text"] for claim in claims), approval_policy=approval)
        return result
