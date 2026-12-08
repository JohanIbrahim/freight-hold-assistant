"""Local configuration and external source locations."""

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigurationError(ValueError):
    """A configuration problem safe to report without showing setting values."""


@dataclass(frozen=True)
class Settings:
    exports_dir: Path | None
    company_files_dir: Path | None
    scenario_date: date
    review_reminder_minutes: int
    private_state_dir: Path | None
    retention_days: dict[str, int]
    tesseract: str
    pdf_renderer: str
    ocr_languages: str
    embedding_model_dir: Path
    rag_min_score: float
    ai_provider: str
    ai_model: str
    ai_base_url: str
    ai_timeout: int
    ai_attempts: int
    citation_port: int
    telegram_api_base: str
    smtp_host: str
    smtp_port: int
    smtp_from: str
    staff_port: int
    staff_public_url: str
    worker_interval: int


def load_settings(root: Path = PROJECT_ROOT) -> Settings:
    values = _read_env_file(root / ".env")
    values.update(os.environ)

    scenario_date_text = values.get("SCENARIO_DATE", "2026-11-20")
    try:
        scenario_date = date.fromisoformat(scenario_date_text)
    except ValueError:
        raise ConfigurationError("SCENARIO_DATE must be a valid YYYY-MM-DD date.") from None
    if scenario_date.isoformat() != scenario_date_text:
        raise ConfigurationError("SCENARIO_DATE must be a valid YYYY-MM-DD date.")

    try:
        minimum_score = float(values.get("RAG_MIN_SCORE", "0.78"))
    except ValueError:
        minimum_score = -1
    if not 0 <= minimum_score <= 1:
        raise ConfigurationError("RAG_MIN_SCORE must be between zero and one.")

    return Settings(
        exports_dir=_source_directory(root, values, "EXPORTS_DIR"),
        company_files_dir=_source_directory(root, values, "COMPANY_FILES_DIR"),
        scenario_date=scenario_date,
        review_reminder_minutes=_positive(values, "REVIEW_REMINDER_MINUTES", 120),
        private_state_dir=_source_directory(root, values, "PRIVATE_STATE_DIR"),
        retention_days={kind: _positive(values, f"{kind.upper()}_RETENTION_DAYS", default)
                        for kind, default in {"private": 30, "index": 30, "vault": 30, "log": 7}.items()},
        tesseract=values.get("TESSERACT_CMD", "tesseract"),
        pdf_renderer=values.get("PDF_RENDERER_CMD", "pdftoppm"),
        ocr_languages=values.get("OCR_LANGUAGES", "eng+msa"),
        embedding_model_dir=(root / values.get("EMBEDDING_MODEL_DIR", "instance/embedding-model")).resolve(),
        rag_min_score=minimum_score,
        ai_provider=values.get("AI_PROVIDER", "disabled").lower(),
        ai_model=values.get("AI_MODEL", ""),
        ai_base_url=values.get("AI_BASE_URL", "http://127.0.0.1:11434"),
        ai_timeout=_positive(values, "AI_TIMEOUT_SECONDS", 15, maximum=60),
        ai_attempts=_positive(values, "AI_ATTEMPTS", 2, maximum=3),
        citation_port=_positive(values, "CITATION_PORT", 8846, maximum=65_535),
        telegram_api_base=values.get("TELEGRAM_API_BASE", "http://127.0.0.1:8082"),
        smtp_host=values.get("SMTP_HOST", "127.0.0.1"),
        smtp_port=_positive(values, "SMTP_PORT", 1026, maximum=65_535),
        smtp_from=values.get("SMTP_FROM", "freight-desk@freight.local"),
        staff_port=_positive(values, "STAFF_PORT", 8845, maximum=65_535),
        staff_public_url=values.get("STAFF_PUBLIC_URL", ""),
        worker_interval=_positive(values, "WORKER_INTERVAL_SECONDS", 1, maximum=60),
    )


def _positive(values: dict[str, str], key: str, default: int, *, maximum=1_000_000) -> int:
    try:
        number = int(values.get(key, str(default)))
        if 0 < number <= maximum:
            return number
    except ValueError:
        pass
    raise ConfigurationError(f"{key} must be a positive integer no greater than {maximum}.")


def _read_env_file(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise ConfigurationError("Could not read the local .env as UTF-8.") from None

    values = {}
    for line_number, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key.isidentifier():
            raise ConfigurationError(f"Expected KEY=VALUE on .env line {line_number}.")
        value = value.strip()
        if value.startswith(('"', "'")):
            if len(value) < 2 or value[-1] != value[0]:
                raise ConfigurationError(f"Unclosed value on .env line {line_number}.")
            value = value[1:-1]
        values[key] = value
    return values


def _source_directory(root: Path, values: dict[str, str], key: str) -> Path | None:
    value = values.get(key, "")
    if not value:
        return None
    try:
        path = (root / value).resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise ConfigurationError(f"{key} must point to an existing directory.")
