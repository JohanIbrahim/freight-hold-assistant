"""Offline semantic retrieval and a plain keyword baseline over masked chunks."""

import base64
import hashlib
import json
import math
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from .rag_corpus import Chunk, compile_corpus, digest, register_fingerprint
from .rag_mask import Projection, WORD, project

NO_MATCH = "no matching procedure or case"
STOP = set("a an and or of to the from for in on with by as at is are was were be been has have had what why how who when where do does may not no we you it this that any there boleh yang dan atau di ia ada ini itu untuk ke dari pada bagaimana kenapa apakah siapa bila mengapa redacted".split())


class IndexUnavailable(ValueError):
    pass


class LocalE5:
    """Local mean pooling over the quantized multilingual E5 encoder."""

    def __init__(self, directory: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model = directory / "model_quantized.onnx"
        vocabulary = directory / "tokenizer.json"
        self.fingerprint = hashlib.sha256((digest(model) + digest(vocabulary) + "e5-mean-192-v1").encode()).hexdigest()
        self.tokenizer = Tokenizer.from_file(str(vocabulary))
        self.tokenizer.enable_truncation(max_length=192)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])

    def encode(self, texts: list[str], *, query: bool = False) -> np.ndarray:
        prefix = "query: " if query else "passage: "
        tokens = self.tokenizer.encode_batch([prefix + text for text in texts])
        batch = {"input_ids": np.asarray([token.ids for token in tokens], dtype=np.int64),
                 "attention_mask": np.asarray([token.attention_mask for token in tokens], dtype=np.int64),
                 "token_type_ids": np.asarray([token.type_ids for token in tokens], dtype=np.int64)}
        states = self.session.run(None, {item.name: batch[item.name] for item in self.session.get_inputs()})[0]
        mask = batch["attention_mask"][:, :, None]
        vectors = (states * mask).sum(axis=1) / mask.sum(axis=1)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.isfinite(vectors).all() or np.any(norms == 0):
            raise IndexUnavailable("embedding_failed")
        return (vectors / norms).astype("<f4")


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


def build_index(company, as_of, vault, embedder):
    before = register_fingerprint(company, as_of)
    chunks, counts = compile_corpus(company, as_of, vault)
    if before != register_fingerprint(company, as_of):
        raise IndexUnavailable("register_changed")
    entries = []
    for start in range(0, len(chunks), 12):
        batch = chunks[start:start + 12]
        vectors = embedder.encode([part.passage() for part in batch])
        for part, vector in zip(batch, vectors, strict=True):
            entries.append((part.id, json.dumps({"chunk": asdict(part), "vector": base64.b64encode(vector.tobytes()).decode("ascii")})))
    metadata = {"register": before, "embedding": embedder.fingerprint, "policy": bool(counts["pol02_verified"]),
                "counts": counts, "size": len(entries), "corpus": hashlib.sha256("".join(key for key, _ in entries).encode()).hexdigest()}
    return entries, metadata


def ensure_tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS rag_metadata (metadata TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS rag_cache (id TEXT PRIMARY KEY, selected TEXT NOT NULL,
                expires_at TEXT NOT NULL, created_at TEXT NOT NULL)""")


def save_index(db, entries, metadata, vault, retention):
    ensure_tables(db)
    now = datetime.now(timezone.utc)
    until = (now + timedelta(days=retention["index"])).isoformat()
    vault.verify_store_key(db, create=True)
    db.execute("DELETE FROM search_index WHERE id LIKE 'rag-%'")
    db.execute("DELETE FROM rag_metadata")
    db.execute("DELETE FROM rag_cache")
    db.executemany("INSERT INTO search_index VALUES (?, ?, ?, ?)", ((key, payload, now.isoformat(), until) for key, payload in entries))
    db.execute("INSERT INTO rag_metadata VALUES (?)", (json.dumps(metadata),))
    vault.flush(db, now, retention["vault"])


def verified_metadata(db, company, as_of, embedder=None):
    ensure_tables(db)
    row = db.execute("SELECT metadata FROM rag_metadata").fetchone()
    if not row:
        raise IndexUnavailable("index_unavailable")
    metadata = json.loads(row[0])
    try:
        current = register_fingerprint(company, as_of)
    except (OSError, ValueError) as error:
        raise IndexUnavailable("register_unavailable") from error
    if metadata["register"] != current:
        raise IndexUnavailable("register_changed")
    if embedder and metadata["embedding"] != embedder.fingerprint:
        raise IndexUnavailable("embedding_changed")
    return metadata


def candidates(db, company, as_of, embedder=None):
    metadata = verified_metadata(db, company, as_of, embedder)
    rows = db.execute("SELECT payload FROM search_index WHERE id LIKE 'rag-%' AND expires_at > ?",
                      (datetime.now(timezone.utc).isoformat(),)).fetchall()
    if not rows or len(rows) != metadata["size"]:
        raise IndexUnavailable("index_missing_or_expired")
    decoded = [json.loads(row[0]) for row in rows]
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='suspended_procedures'").fetchone():
        suspended = {row[0] for row in db.execute("SELECT code FROM suspended_procedures")}
        decoded = [entry for entry in decoded if entry["chunk"]["document"] not in suspended]
    return metadata, [(Chunk(**entry["chunk"]), entry["vector"]) for entry in decoded]


def terms(text: str) -> set[str]:
    return set(WORD.findall(text.casefold())) - STOP


def rank(rows, question: Projection, *, embedder=None, minimum_score=0.78, limit=4, kind="all", grounds=False):
    """Rank an already masked question. An absent embedder selects plain lexical search."""
    if question.injected:
        return []
    query_terms = terms(question.text)
    if not query_terms or (not question.topics and len(query_terms) < 2):
        return []
    selected = [(chunk, vector) for chunk, vector in rows if (kind == "all" or chunk.kind == kind)
                and (not grounds or chunk.claims)]
    if not selected:
        return []
    lexical = [terms(chunk.lexical) for chunk, _ in selected]
    frequencies = Counter(term for words in lexical for term in query_terms & words)
    if embedder:
        query_vector = embedder.encode([question.text], query=True)[0]
        matrix = np.stack([np.frombuffer(base64.b64decode(vector, validate=True), dtype="<f4") for _, vector in selected])
        cosine = matrix @ query_vector
    hits = []
    for index, ((chunk, _), words) in enumerate(zip(selected, lexical, strict=True)):
        overlap = query_terms & words
        shared = set(question.topics) & set(chunk.topics)
        if embedder:
            score = float(cosine[index])
            if not math.isfinite(score) or score < minimum_score or not (shared or len(overlap) >= 2):
                continue
        else:
            if not overlap:
                continue
            score = sum(1 + math.log((len(selected) + 1) / (frequencies[word] + 1)) for word in overlap)
            score /= max(1, len(words)) ** 0.5
        hits.append(Hit(chunk, score))
    best = sorted(hits, key=lambda hit: (-hit.score, hit.chunk.document, hit.chunk.page, hit.chunk.section))
    return best[:limit]


def search(db, company, as_of, question: str, *, embedder=None, minimum_score=0.78, limit=4, kind="all", grounds=False):
    metadata, rows = candidates(db, company, as_of, embedder)
    return metadata, rank(rows, project(question), embedder=embedder, minimum_score=minimum_score,
                          limit=limit, kind=kind, grounds=grounds)
