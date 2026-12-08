"""Compare the local semantic ranker and lexical baseline on authored questions."""

import json
from collections import defaultdict

from cryptography.fernet import Fernet

from src.freight_hold_assistant.config import load_settings
from src.freight_hold_assistant.privacy import Vault
from src.freight_hold_assistant.rag_corpus import Chunk
from src.freight_hold_assistant.rag_mask import project
from src.freight_hold_assistant.retrieval import LocalE5, build_index, rank

QUESTIONS = (
    ("en", "Should I tell a sender who has an unlinked chat whether their shipment exists?", "POL-02"),
    ("en", "What do we do after missing the export cut-off?", "SOP-EXP-01"),
    ("en", "How is a valuation query checked against the price paid?", "SOP-IMP-02"),
    ("en", "Who arranges the physical inspection slot at the terminal?", "SOP-IMP-03"),
    ("en", "Should staff document the reason for a carrier rollover?", "SOP-EXP-03"),
    ("en", "When does free time start for import detention?", "TAR-01"),
    ("ms", "Bagaimana semak kelulusan permit import sebelum kapal sampai?", "SOP-IMP-04"),
    ("ms", "Dokumen tidak sepadan, invois dan bil muatan perlu pindaan?", "SOP-IMP-07"),
    ("ms", "Apakah tindakan untuk kuiri kastam K2 sebelum masuk terminal?", "SOP-EXP-02"),
    ("ms", "Siapa perlu tindakan jika kesesakan terminal dan tempahan gagal?", "SOP-IMP-08"),
    ("ms", "Apakah proses bayaran duti import yang belum dibayar?", "SOP-IMP-05"),
    ("ms", "Bila tempoh percuma untuk caj kontena import bermula?", "TAR-01"),
    ("en", "What are the chords for this guitar song?", None),
    ("ms", "Bagaimana membuat kek coklat?", None),
)


def main():
    settings = load_settings()
    if settings.company_files_dir is None:
        raise SystemExit("Set COMPANY_FILES_DIR for the local evaluation.")
    model = LocalE5(settings.embedding_model_dir)
    vault = Vault(Fernet.generate_key().decode())
    stored, metadata = build_index(settings.company_files_dir, settings.scenario_date, vault, model)
    entries = [json.loads(payload) for _, payload in stored]
    rows = [(Chunk(**entry["chunk"]), entry["vector"]) for entry in entries]
    evaluation = {}
    for method, encoder in (("semantic", model), ("keyword", None)):
        results = defaultdict(lambda: {"answerable": 0, "hit_at_1": 0, "hit_at_3": 0,
                                       "unanswerable": 0, "correct_abstention": 0})
        for language, question, expected in QUESTIONS:
            docs = [hit.chunk.document for hit in rank(rows, project(question), embedder=encoder,
                    minimum_score=settings.rag_min_score, kind="procedure", grounds=True, limit=3)]
            result = results[language]
            if expected is None:
                result["unanswerable"] += 1
                result["correct_abstention"] += int(not docs)
            else:
                result["answerable"] += 1
                result["hit_at_1"] += int(docs[:1] == [expected])
                result["hit_at_3"] += int(expected in docs)
        evaluation[method] = dict(results)
    print(json.dumps({"corpus": metadata["counts"], "evaluation": evaluation}, sort_keys=True))


if __name__ == "__main__":
    main()
