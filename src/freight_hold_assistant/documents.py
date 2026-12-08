"""Extract PDF pages locally and separate bundles at recognized document headings."""

import csv
import io
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps
from pypdf import PdfReader

from .parsing import decimal, decode_text
from .privacy import ID_DOCUMENT

logging.getLogger("pypdf").setLevel(logging.CRITICAL)

HEADINGS = {
    "bill_of_lading": r"(?:ocean )?bill of lading|bil muatan",
    "invoice": r"commercial invoice|invois komersial",
    "packing_list": r"packing list|senarai pembungkusan",
    "declaration": r"(?:customs declaration|borang kastam)(?:[\s(–—-]+K[12]\)?)?|(?:import|export) declaration",
    "delivery_order": r"delivery order|arahan penghantaran",
    "permit": r"(?:import |export )?permit(?: approval)?|permit notification",
    "notice": r"(?:arrival|hold|examination|customs|roll[- ]?over|storage) notice",
}
FIELDS = {
    "job": r"job(?:\s+(?:no\.?|ref(?:erence)?|number))?|no\.? kerja|rujukan kerja",
    "bl": r"b\s*/\s*l(?:\s*(?:no\.?|number))?|bill of lading (?:no\.?|number)|booking(?:\s*(?:no\.?|reference))?|booking/b/?l",
    "container": r"container(?:\s*(?:no\.?|number|id))?|cntr(?:\s+no\.?)?|no\.? kontena|kontena",
    "carrier": r"carrier|shipping line|syarikat perkapalan",
    "invoice": r"invoice\s*(?:no\.?|number|ref(?:erence)?\.?)|invois\s*(?:no\.?|nombor)",
    "consignee": r"consignee|penerima|buyer|bill to|importer|pengimport",
    "shipper": r"shipper|seller|exporter|penghantar|pengeksport",
    "weight": r"(?:total )?(?:gross weight|gross wt|berat kasar)(?:\s*\(kg\))?",
    "quantity": r"(?:total )?(?:quantity|qty|(?:no\.? of )?packages|package count|kuantiti|bilangan bungkusan)",
}
FIELD_PATTERNS = {key: re.compile(rf"^\s*(?:{pattern})(?:\s*[:=]\s*|\s{{2,}})(.*)$", re.I) for key, pattern in FIELDS.items()}
BARE_PATTERNS = {key: re.compile(rf"^\s*(?:{pattern})\s*:?\s*$", re.I) for key, pattern in FIELDS.items()}


@dataclass(frozen=True)
class Page:
    number: int
    text: str
    method: str
    confidence: int | None
    kind: str | None
    flags: tuple[str, ...] = ()


def document_kind(text: str) -> str | None:
    if ID_DOCUMENT.search(text) or re.search(r"\b(?:mykad|kad pengenalan malaysia|passport number|passport no\.)\b", text, re.I):
        return "identity_restricted"
    for line in text.strip().splitlines()[:6]:
        for kind, pattern in HEADINGS.items():
            if re.fullmatch(rf"\s*(?:{pattern})\s*[:.-]?\s*", line, re.I):
                return kind
        if re.match(r"^\s*(?:customs declaration|borang kastam)\b", line, re.I):
            return "declaration"
    return None


def fields(text: str) -> dict[str, str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    result = {}
    for index, line in enumerate(lines):
        for key, pattern in FIELD_PATTERNS.items():
            match = pattern.fullmatch(line)
            if match and match.group(1):
                result.setdefault(key, match.group(1).strip())
                break
            if BARE_PATTERNS[key].fullmatch(line) and index + 1 < len(lines):
                value = lines[index + 1]
                if not any(pattern.fullmatch(value) for pattern in BARE_PATTERNS.values()):
                    result.setdefault(key, value)
                break
    for line in lines:
        if match := re.match(r"^(.{2,75}?)\s*[-–]\s*non-negotiable copy\b", line, re.I):
            result.setdefault("carrier", match.group(1))
        if re.match(r"^(?:total|jumlah)\s*:", line, re.I):
            if match := re.search(r"\b(?:gross|berat kasar)\s+([\d.,]+\s*(?:kg|tonnes?|mt))\b", line, re.I):
                result.setdefault("weight", match.group(1))
            if match := re.search(r"^.{0,12}:\s*([\d.,]+\s*(?:packages?|pallets?|cartons?|ctns?|pieces?|pcs|boxes|bags|bungkusan))\b", line, re.I):
                result.setdefault("quantity", match.group(1))
    if document_kind(text) == "invoice" and not re.match(r"^\s*\d", result.get("quantity", "")):
        quantity = invoice_quantity(lines)
        if quantity is not None:
            result["quantity"] = quantity
    return result


def invoice_quantity(lines: list[str]) -> str | None:
    """Sum the known Description, Qty, Unit Price, Amount layout when all rows parse."""
    for index in range(len(lines) - 3):
        if not (lines[index].casefold() == "description" and lines[index + 1].casefold() in {"qty", "quantity"}
                and re.match(r"^unit\b", lines[index + 2], re.I) and re.match(r"^amount\b", lines[index + 3], re.I)):
            continue
        items = []
        for line in lines[index + 4:]:
            if re.match(r"^total\b", line, re.I):
                break
            items.append(line)
        if not items or len(items) % 4:
            return None
        quantity = 0
        for row in range(0, len(items), 4):
            description, units, price, amount = items[row:row + 4]
            parsed = decimal(units)
            if not (re.search(r"[A-Za-z]", description) and parsed is not None and parsed >= 0
                    and parsed == parsed.to_integral_value() and decimal(price) is not None and decimal(amount) is not None):
                return None
            quantity += int(parsed)
        return str(quantity)
    return None


class OCR:
    def __init__(self, tesseract: str = "tesseract", renderer: str = "pdftoppm", languages: str = "eng+msa"):
        self.tesseract = shutil.which(tesseract)
        self.renderer = shutil.which(renderer)
        self.languages = languages

    @property
    def ready(self) -> bool:
        return bool(self.tesseract and self.renderer)

    def read(self, path: Path, page: int) -> tuple[str, int]:
        rendered = subprocess.run([self.renderer, "-f", str(page), "-l", str(page), "-singlefile",
                                   "-scale-to", "2600", "-gray", str(path)],
                                  check=True, capture_output=True, timeout=20)
        with Image.open(io.BytesIO(rendered.stdout)) as image:
            normal = ImageOps.autocontrast(image.convert("L"), cutoff=1)
        best = ("", 0, -1)
        for angle in (0, 90, 180, 270):
            rotated = normal.rotate(angle, expand=True, fillcolor=255)
            text, confidence, score = self._recognize(rotated, "6")
            if score > best[2]:
                best = (text, confidence, score)
            if confidence >= 80 and document_kind(text):
                return text, confidence
        if best[1] < 70:
            threshold = normal.point(lambda pixel: 0 if pixel < 160 else 255)
            for angle in (0, 90, 180, 270):
                text, confidence, score = self._recognize(threshold.rotate(angle, expand=True, fillcolor=255), "11")
                if score > best[2]:
                    best = (text, confidence, score)
        return best[0], best[1]

    def _recognize(self, image: Image.Image, mode: str) -> tuple[str, int, int]:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        result = subprocess.run([self.tesseract, "stdin", "stdout", "-l", self.languages, "--psm", mode, "tsv"],
                                input=buffer.getvalue(), check=True, capture_output=True, timeout=25,
                                env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        lines: dict[tuple[str, ...], list[str]] = {}
        weighted_confidence = 0.0
        chars = 0
        for row in csv.DictReader(io.StringIO(decode_text(result.stdout)), delimiter="\t", quoting=csv.QUOTE_NONE):
            word = (row.get("text") or "").strip()
            if not word or row.get("level") != "5":
                continue
            confidence = float(row["conf"])
            coordinates = tuple(row[key] for key in ("page_num", "block_num", "par_num", "line_num"))
            lines.setdefault(coordinates, []).append(word)
            weighted_confidence += confidence * len(word)
            chars += len(word)
        text = "\n".join(" ".join(words) for words in lines.values())
        confidence = int(weighted_confidence / chars) if chars else 0
        return text, confidence, confidence + min(chars // 8, 65) + (40 if document_kind(text) else 0)


def read_pages(path: Path, ocr: OCR, *, classify: bool = True):
    pdf = PdfReader(path)
    if pdf.is_encrypted or len(pdf.pages) > 250:
        raise ValueError("Unsupported PDF.")
    for page_no, page in enumerate(pdf.pages, 1):
        text = page.extract_text() or ""
        method, confidence = "text", None
        flags = []
        if len(text.strip()) < 25:
            if not ocr.ready:
                yield Page(page_no, "", "unread", None, None, ("ocr_unavailable", "low_confidence"))
                continue
            try:
                text, confidence = ocr.read(path, page_no)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                yield Page(page_no, "", "unread", None, None, ("ocr_failed", "low_confidence"))
                continue
            method = "ocr"
            if confidence < 73 or len(text.strip()) < 25:
                flags.append("low_confidence")
        kind = document_kind(text) if classify else None
        if kind == "identity_restricted":
            yield Page(page_no, "", method, confidence, kind, (*flags, "restricted_identity_document"))
        else:
            yield Page(page_no, text, method, confidence, kind, tuple(flags))


def split_bundle(pages):
    """Recognized title pages start a document. Unknown pages stay explicitly unclassified."""
    document = 0
    for page in pages:
        if not document or page.kind is not None or "low_confidence" in page.flags:
            document += 1
        yield document, page
