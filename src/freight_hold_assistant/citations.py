"""Staff-only citation links and exact-page viewing on loopback."""

import base64
import hashlib
import hmac
import io
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from .ingestion import permitted
from .private_store import open_store, purge
from .rag_corpus import Chunk, digest
from .retrieval import IndexUnavailable, verified_metadata

ROUTE = re.compile(r"/citation/(rag-[0-9a-f]{40})/page/([1-9][0-9]{0,2})")


@dataclass(frozen=True)
class Citation:
    document: str
    version: str
    section: str
    page: int
    kind: str
    link: str


class CitationResolver:
    """Resolve file mappings only after a trusted operator or authenticated staff request."""

    def __init__(self, company, vault, port):
        self.company, self.vault, self.port = company, vault, port
        self.verified = {}

    def source(self, db, chunk: Chunk, *, authorised: bool) -> Path:
        if not authorised:
            raise PermissionError("Staff citation access is required.")
        if chunk.kind not in {"case", "procedure"} or not re.fullmatch(r"rag-[0-9a-f]{40}", chunk.id) or not (1 <= chunk.page <= 250):
            raise IndexUnavailable("invalid_citation")
        if (chunk.kind == "procedure" and db.execute("SELECT 1 FROM sqlite_schema WHERE name='suspended_procedures'").fetchone()
                and db.execute("SELECT 1 FROM suspended_procedures WHERE code=?", (chunk.document,)).fetchone()):
            raise IndexUnavailable("procedure_suspended")
        relative = self.vault.lookup(db, chunk.file_token, authorised=True)
        expected = "company/procedures/" if chunk.kind == "procedure" else "company/closed_cases/"
        if not relative or not relative.startswith(expected):
            raise IndexUnavailable("citation_source_unavailable")
        path = permitted(self.company, relative.removeprefix("company/"))
        if not path or path.suffix.casefold() != ".pdf" or path.parent != self.company / expected.split("/")[1]:
            raise IndexUnavailable("citation_source_unavailable")
        stamp = path.stat()
        cached = self.verified.get(path)
        identity = (stamp.st_size, stamp.st_mtime_ns)
        if cached is None or cached[0] != identity:
            try:
                self.verified[path] = (identity, digest(path), len(PdfReader(path).pages))
            except (OSError, ValueError, PdfReadError) as error:
                raise IndexUnavailable("citation_source_unavailable") from error
        _, checksum, pages = self.verified[path]
        if checksum != chunk.file_hash or chunk.page > pages:
            raise IndexUnavailable("citation_source_changed")
        return path

    def citation(self, db, chunk: Chunk, *, authorised: bool) -> Citation:
        self.source(db, chunk, authorised=authorised)
        label = chunk.document if chunk.kind == "procedure" else f"Archive case {chunk.document[:12]}"
        link = f"http://127.0.0.1:{self.port}/citation/{chunk.id}/page/{chunk.page}#page=1"
        return Citation(label, chunk.version, chunk.section, chunk.page, chunk.kind, link)

    def case_quality(self, db, chunk: Chunk, *, authorised: bool):
        if not authorised:
            raise PermissionError("Staff citation access is required.")
        references = []
        for flag, ref in chunk.quality_refs:
            anchor = load_chunk(db, ref)
            if anchor and anchor.kind == "case" and anchor.document == chunk.document and anchor.file_hash == chunk.file_hash:
                references.append({"flag": flag, "citation": asdict(self.citation(db, anchor, authorised=True))})
        return references


def load_chunk(db, ref):
    row = db.execute("SELECT payload FROM search_index WHERE id = ? AND expires_at > ?",
                     (ref, datetime.now(timezone.utc).isoformat())).fetchone()
    return Chunk(**json.loads(row[0])["chunk"]) if row else None


def page_bytes(db, resolver, company, as_of, ref, page, *, authorised: bool) -> bytes:
    if not authorised:
        raise PermissionError("Staff citation access is required.")
    verified_metadata(db, company, as_of)
    chunk = load_chunk(db, ref)
    if not chunk:
        raise IndexUnavailable("citation_unavailable")
    if chunk.page != page:
        raise IndexUnavailable("invalid_citation_page")
    path = resolver.source(db, chunk, authorised=True)
    data = path.read_bytes()
    # Verify the bytes actually served rather than reopening a file after checking its hash.
    if hashlib.sha256(data).hexdigest() != chunk.file_hash:
        raise IndexUnavailable("citation_source_changed")
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(data)).pages[page - 1], excluded_keys=("/Annots", "/AA", "/Metadata", "/B"))
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def citation_server(directory, company, as_of, vault, port, access_token, retention):
    if not re.fullmatch(r"[A-Za-z0-9._~-]{24,128}", access_token):
        raise ValueError("A separate staff access token of at least 24 characters is required.")
    expected = "Basic " + base64.b64encode(f"staff:{access_token}".encode("ascii")).decode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return
            supplied = self.headers.get("Authorization", "").encode("utf-8")
            if not hmac.compare_digest(supplied, expected.encode("ascii")):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Local staff citations"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            route = ROUTE.fullmatch(self.path)
            if not route:
                self.send_error(404)
                return
            try:
                with open_store(directory) as db:
                    purge(db, retention)
                    vault.verify_store_key(db)
                    resolver = CitationResolver(company, vault, self.server.server_port)
                    data = page_bytes(db, resolver, company, as_of, route[1], int(route[2]), authorised=True)
            except (OSError, ValueError, PdfReadError):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'inline; filename="cited-page.pdf"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    class LocalServer(HTTPServer):
        def get_request(self):
            client, address = super().get_request()
            client.settimeout(5)
            return client, address

    return LocalServer(("127.0.0.1", port), Handler)
