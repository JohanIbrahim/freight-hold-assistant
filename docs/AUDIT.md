# Requirements and rubric audit

Audit date 2026-12-08. Status refers to the local prototype and the evidence listed. Public submission and live demonstration have separate dependencies.

| Requirement | Local evidence and gaps |
| --- | --- |
| A1 | Individual freight workflow, role and component responsibilities in [DESIGN.md](DESIGN.md). Student walkthrough pending. |
| A2 | Export-only loaders and linking assumptions in [INGESTION.md](INGESTION.md). Development exercises reports, CSV, Excel, email and PDF. Counts were verified locally in Stage 2. |
| A3 | Machine timings and a paired manual measurement protocol in [EVALUATION.md](EVALUATION.md). Human baseline and review measurements pending. |
| B1 | Deterministic evidence, causes, parties, timeline and local lookup by identifiers. Evaluation includes import, export, unsupported and conflicting evidence. Broader staff-labelled accuracy and full coverage of part-container scenarios pending. |
| B2 | Calendar-day and tier arithmetic, Decimal charges, pro-rata allocation, uncertainties and posted-charge ambiguity. Development and evaluation check distinct dates and rates. |
| C1 | Local rotated-scan OCR, confidence flags, bundle boundaries and re-identification controls. Unknown continuations are labelled for review. |
| C2 | Consignee, quantity and weight from recognized document types, with scope and unit checks. Live field extraction still requires staff review. |
| D1 | Source data map, mask boundaries and DPIA in [PRIVACY.md](PRIVACY.md). Organizational sign-off pending. |
| D2 | Seeded checks on actual encoder inputs, provider prompts and results, masked evidence, indexes and usage traces. Test evidence is limited to the seeded patterns and tested paths. |
| D3 | Act and Commissioner sources, residual risks, local deletion, breach response and transfer assessment outline in [PRIVACY.md](PRIVACY.md). Production Telegram transfer assessment remains with the controller. |
| E1 | Protected role screens and evidence routes, explicit approval, edit and assignment rules. Tested direct Admin approval and unrelated staff access denials. |
| E2 | Instruction filtering, restricted paths, local-only provider configuration, no default passwords, opaque token storage and outbound audit. OS ACLs and production monitoring are deployment responsibilities. |
| F1 | Durable cursor, duplicate and outbox handling, rate limits, timeouts, caching and bounded retry. Concurrent load measured locally. Distributed and production-volume claims pending. |
| G1 | Versioned prompts, local providers, deterministic verification and masked traces. Model tool use is intentionally unavailable. |
| H1 | Separate development and held-out labels, reproducible audit, measured comparisons and limitations in [EVALUATION.md](EVALUATION.md). Independent reviewer labelling is pending. |
| I1 | Actual local model and embedding usage and marginal API fee calculation in [EVALUATION.md](EVALUATION.md). Production cost reconciliation needs machine energy and infrastructure measurements. |
| J1 | Concise README and linked design, privacy, security, evaluation and operator notes. Prompts and masked run log included. Final author name and publication review pending. |
| J2 | MIT licence, placeholder configuration, ignore rules, submission text and publication checklist included. A fresh dependency install and disposable local Git scan passed. Public URL, final identity, signed-out access and verification from the published clone remain pending. |
| J3 | Synthetic Telegram and SMTP workflow tests passed. Recording plan, captions and viva practice included. Final MP4, embedded link, playback check, live BotFather run and student walkthrough pending. |
| K1 | Current effective editions, historical-case isolation, validated exact-page links, source flags, no-match and multilingual evaluation. |
| L1 | Simulated Telegram intake and verified chat ownership, rechecked before disclosure. Real BotFather integration has yet to be demonstrated. |
| L2 | Shipment evidence and current POL-02 gate customer drafts. Historical cases are available to staff in the separate assistant. Manual fallback has a reason and no draft, and all replies need approval. |
| L3 | Live count interface, threshold with strict elapsed-time boundary, one persistent reminder to reviewer and supervisor. Loopback SMTP and restarts tested. |
| L4 | Read-only procedure, case and role-filtered ticket assistant, with staff-only links. |

Rubric penalties were audited against the prototype controls. The work used permitted file exports and its own application database. Direct-route approval and cross-customer checks are covered by workflow tests. Unsupported answers and invented citations have negative tests, with observed rates in the evaluation. Public repository contents, credentials, video and signed-out access still need checks on the actual submission.
