"""Fetch and verify public E5 assets. This script never opens project data."""

import hashlib
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile

DESTINATION = Path(__file__).resolve().parents[1] / "instance" / "embedding-model"
BASE = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/"
ASSETS = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "onnx/model_quantized.onnx": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
}


def main() -> None:
    DESTINATION.mkdir(parents=True, exist_ok=True)
    for source, checksum in ASSETS.items():
        destination = DESTINATION / Path(source).name
        if destination.is_file():
            with destination.open("rb") as existing:
                if hashlib.file_digest(existing, "sha256").hexdigest() == checksum:
                    continue
        with NamedTemporaryFile(dir=DESTINATION, delete=False) as temporary:
            partial = Path(temporary.name)
        try:
            with urllib.request.urlopen(BASE + source, timeout=45) as response, partial.open("wb") as stream:
                digest = hashlib.sha256()
                total = 0
                while block := response.read(1024 * 1024):
                    total += len(block)
                    if total > 150 * 1024 * 1024:
                        raise ValueError("Unexpected public model asset size.")
                    digest.update(block)
                    stream.write(block)
            if digest.hexdigest() != checksum:
                raise ValueError("Public model asset checksum differs from the pinned release.")
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)
    print("Pinned multilingual embedding assets verified.")


if __name__ == "__main__":
    main()
