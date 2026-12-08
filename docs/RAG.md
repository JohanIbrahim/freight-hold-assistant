# Procedure and case retrieval

## Local indexing and lookup

`rag-index` uses a pinned quantized multilingual E5-small checkpoint through ONNX Runtime on CPU. The downloader verifies both public assets against pinned SHA-256 digests. Inference uses local model files, `query:` and `passage:` prefixes, and normalized mean pooling. The keyword baseline ranks overlapping terms in the masked source wording. Semantic retrieval combines cosine similarity with a minimum relevance check on recognized concepts or shared terms. `RAG_MIN_SCORE` controls its cosine threshold. [E5 model card](https://huggingface.co/intfloat/multilingual-e5-small) · [Pinned ONNX release](https://huggingface.co/Xenova/multilingual-e5-small/commit/761b726dd34fb83930e26aab4e9ac3899aa1fa78)

Procedure selection requires a current register entry effective on the configured scenario date, an unambiguous latest effective entry, and a matching version printed in the PDF. The query and viewer reject an index whose register or scenario date has changed. Registered closed cases use their archive date as the edition label because the case index has no version field. Historical matches carry a distinct label. Missing sections, textual markers for incomplete evidence, and possible bad practices are review flags. These signals do not establish whether a case is safe to copy.

Masking projects recognized freight vocabulary and phrases before embeddings or generation. Unapproved words, contact and identity spans, and personal or biometric lines are excluded. Version-bound procedure summaries are used only if the source section still matches its verified text digest. Other procedure excerpts require a complete clause with approved vocabulary. Historical summaries use recognized topics and explicitly recorded actions. Coverage falls when free text cannot be projected safely. Refresh the ingestion snapshot to apply the current instruction quarantine to shipment evidence parsed before this stage.

## Citations and draft review

Every returned procedure or case claim includes a document label, edition, section, one-based source page, and link. Case labels are pseudonymous. The viewer resolves an encrypted file mapping, checks the current register and source digest, and serves only the cited page. The URL names the original page and opens page one of that single-page view. Use `127.0.0.1` and a separate `CITATION_ACCESS_TOKEN` of at least 24 characters. The viewer requires the `staff` Basic Auth credential, sets `no-store`, and uses neither tokens in links nor request logs. In this stage the viewer serves a trusted local operator session. Use staff-account authorization when integrating it into a multi-user UI.

For `rag-draft`, supply a local JSON object on stdin with `chat`, `shipment` and `message` string fields. Ownership is checked against the local shipment and simulator contact snapshot. Current POL-02 v4 §§1–3 and 5 govern access, source checking, approval, prohibited promises, and manual referral. Legal threats, money complaints, requests for personal data, unclear shipment references and instruction attempts require a person. Current policy verification is required before drafting. The internal response for an unlinked or unclear sender includes the same account-handler guidance. Approval is required even for a successfully prepared draft. Staff-only citations and internal decisions stay in the review result.

## Local generation providers

| Setting | Behaviour |
| --- | --- |
| `AI_PROVIDER=disabled` | Default. Grounded generation hands over when a model would be needed. |
| `AI_PROVIDER=mock` | Deterministic selection for testing. Every result is marked `mock`. |
| `AI_PROVIDER=ollama` | Set `AI_MODEL` to an installed model name and `AI_BASE_URL` to the Ollama loopback address. |
| `AI_PROVIDER=openai_compatible` | Set `AI_MODEL` and a loopback server address supporting the JSON Schema response format. If that local service requires a credential, set `LOCAL_AI_API_KEY` in the calling process. |

The versioned prompt and exact response schema give the model only a masked query and a short list of candidate statements and IDs. Code constructs the final text and citations from validated selections. Returned free text, unknown IDs, stale sources and unsupported decisions cause manual handover with an empty draft. Customer drafts use shipment candidates only. The provider has no sending or approval tools. Transient errors retry at most three times under the configured per-attempt timeout. Successful selections can be cached for one hour and are scoped to the prompt, provider, corpus and evidence. Usage traces record outcome, elapsed time, attempts, available token counts and cache use. They exclude request text, file names, identities, credentials, and generated prose. [Ollama chat API](https://docs.ollama.com/api/chat)

`rag-index --counts-only` verifies embeddings without saving a snapshot. Normal indexing lasts until the configured index retention expires. `purge --category index --erase-selected` clears retrieval entries and the answer cache. The vault and count-only traces follow their respective retention settings.

## Retrieval comparison

Run `python -m scripts.evaluate_retrieval` with `COMPANY_FILES_DIR` configured. The sample contains six answerable questions in English, six in Malay and one unrelated question per language. A hit means the expected procedure was among the first one or three retrieved passages. The sample evaluates retrieval coverage and abstention. Final held-out accuracy and model answer quality need separate review.

| Method | English Hit@1 / Hit@3 | Malay Hit@1 / Hit@3 | Unrelated questions abstained |
| --- | --- | --- | --- |
| Local multilingual E5 | 6/6 · 6/6 | 5/6 · 6/6 | 2/2 |
| Plain keyword | 6/6 · 6/6 | 2/6 · 4/6 | 2/2 |
