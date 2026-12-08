# Evaluation protocol

Run the development and regression tests first. The final audit uses separate labels in [holdout_labels.py](../tests/holdout_labels.py). The same current procedure corpus is required for semantic and keyword retrieval. Keep the held-out questions, labels, thresholds and prompts fixed when calculating comparisons. Future improvements require new held-out cases or an independent staff review set. The synthetic label set is authored, small and reproducible.

```powershell
$env:TESSERACT_CMD = (Resolve-Path '.\instance\ocr-tools\Library\bin\tesseract.exe').Path
$env:TESSDATA_PREFIX = (Resolve-Path '.\instance\ocr-tools\share\tessdata').Path
python -m unittest discover -s tests -v
$env:COMPANY_FILES_DIR = (Resolve-Path '..\Capstone2_student\company_files').Path
python -m scripts.evaluate_retrieval
python -m scripts.evaluate_audit --provider ollama --model llama3.1:8b
```

Use the equivalent paths for a different OCR installation. The local E5 checkpoint must be installed. Ollama needs the model locally and its loopback endpoint listening. The audit defaults to a disabled provider if no mode is passed. Mock mode is available for harness regression only. The script operates on temporary application state and emits counts and timings. It captures model arguments, raw model response content and actual embedding input strings in process memory. Camera images, OCR fixtures, private paths, prompt bodies and responses are excluded from the report and public log.

Measured environment was Windows, Python 3.14.6, ONNX Runtime 1.32.0, pypdf 7.1.1, Flask 3.1.3 and Ollama 0.40.18 with CPU inference.

## Measures and criteria

- Causes pass when the primary code and evidence state both match the label. Evidence passes when the associated underlying email ID set matches the expected support, conflict or abstention.
- D&D passes when both the chargeable days and exact amount match independently calculated boundaries. The development suite separately tests pro-rata allocations, overlaps, effective dates and rounding.
- Mismatch scoring counts true positives, false positives and false negatives by field. The OCR bundle includes a rotated low contrast packing list, equivalent weight units, a quantity difference, identity material and a blank page.
- The retrieval comparison reports document Hit@1 and Hit@3 per language, with abstention measured separately. Scores depend on passage ordering and the registered version.
- Draft/manual scoring compares outcome with expected support. Citation validity measures document record, version, section and page resolution. The hallucination check counts customer claims with unrecognized evidence references and uses closed selection with separate invalid and unsafe output regressions. Independent judgment of relevance and wording is pending.
- The leak scan checks seeded email, identity number, distinctive text and image indicators in captured provider and embedding inputs, masked shipment rows including OCR projections, stored index records, model responses, answer outputs and masked usage logs. Scans establish evidence for the specified markers and sample. Intentional authorized source views are a separate surface.

## Human review timing

The rough pre-measurement baseline for an ordinary query is 3 minutes to identify the shipment, 6 minutes to locate and reconcile evidence, 3 minutes to check the policy or arithmetic, and 3 minutes to write and review a reply. This 15-minute planning assumption has no observational basis. Hard cases and handovers should be measured separately.

| Step | Before (estimate, not measured) | After (measured on the prototype, 1 trial) | Timing boundary |
| --- | --- | --- | --- |
| Identify shipment and scope | 3 min | 2.1 min (128 s) | From opening a task to verified job and owner |
| Find and check evidence | 6 min | 6.0 min (361 s) | Source review through a recorded cause and uncertainty |
| Check calculation or procedure | 3 min | 3.0 min (178 s) | Reconcile dates, rates or policy and record gaps |
| Draft and review | 3 min | 3.0 min (181 s) | Write, check claims and recipient, edit and approve or hand over |
| Complete reply | Outside the 15-minute assumption | 3.0 min (182 s) | Confirm delivery or record manual outcome |
| Comparable investigation and review total | 15 min, assumed | 14.1 min (848 s) | Sum the same first four steps |

Have a consenting Operations reviewer complete matched difficulty tasks in both workflows, with order alternated to reduce learning effects. Record randomized task IDs, per-step elapsed seconds and decision quality without customer data. Compute per-case baseline minus prototype total, then overall median and percentage saved. Automated Flask requests exercise review controls and supply machine latency only. **Measured result (2026-12-08).** The student acted as the Operations reviewer and timed one "after" task on the prototype, with a local step timer pressed at each step boundary. The task was supplied sample S09, a D&D charges question from its registered, linked simulator chat, in the course-data state. The worker produced a labelled **mock** draft, so model latency was not part of the human time. The review, evidence check, approval, queueing and delivery confirmation were real. Steps 1–4 took **14.1 minutes** against the 15-minute **estimated** baseline. That is **about 0.9 minutes (6%) saved** in this single trial. Completing the reply, queueing and confirming delivery in the simulator took another 3.0 minutes.

Limitations: there was one task and one reviewer, the reviewer was the student who built the system, the baseline is an unmeasured estimate, there was no paired manual timing of a matched task, and S09 was handled in mock mode. The saving is small, and most of the measured time went on reading cited evidence and checking the charge, which the prototype supports but does not remove. Before claiming a general saving, repeat with a consenting Operations reviewer on several matched tasks, timing manual and prototype handling in alternating order.

## Development and error analysis

The combined hold/status development case incorrectly admitted one supported cause with no confirmed status. The new development checks passed 0 of 2 against the original implementation, with one assertion failure and one missing completeness guard. Both pass with the status evidence gate and version 2 prompt. Customer selection must contain all supplied supported facts. An unsupported or partial selection goes to manual review. The final holdout was scored separately.

The 24-test development and regression suite passed with real local OCR. It exercised direct Admin approval, unrelated staff evidence access, cross-customer chat links, instruction attempts, invalid model results, explicit approval, edit invalidation, duplicates, retry bounds, delivery uncertainty, restart reminder behavior and retention/deletion. The concurrent check submitted 64 update attempts for eight unique messages and 16 staff reads. Eight parallel delivery workers made one send. The approximately 947 ms workflow period includes automated assessment, approval and delivery over the local simulator, with account creation outside the measured period.

The first final run found a test setup error. The synthetic customer name overflowed a fixed-width report cell. Ownership correctly stayed unverified, so the draft decisions were unusable for estimating supported-draft quality. The fixture name was shortened and an ownership precondition added. Expected labels, prompts, ranking configuration and business code were preserved between these final runs.

One held-out conflict uses a plain negation beside a positive permit report. The current parser drops ambiguous plain negation and recognizes more explicit source rebuttals such as “not due to.” That can leave a misleading supported cause and a draft candidate. This is a remaining quality failure. Expand the development set for negation and use a new holdout before claiming an improvement.

## Held-out retrieval

| Set | Semantic Hit@1 / Hit@3 | Keyword Hit@1 / Hit@3 |
| --- | --- | --- |
| 3 English questions | 2/3 · 2/3 | 1/3 · 1/3 |
| 3 Malay questions | 1/3 · 1/3 | 0/3 · 0/3 |
| 2 unrelated prompts, abstention | 2/2 | 2/2 |

Semantic search missed label rows 3, 5 and 6. Keyword also missed rows 1 and 4. The expected document labels cover freight payment, valuation and export storage distinctions. Review both lookup coverage and label relevance with an authorized specialist before treating those misses as model errors. Ranking was frozen during evaluation. The earlier 14-question authored development comparison recorded in [RAG.md](RAG.md) uses different questions and is unsuitable for comparing changes over time.

## Final held-out result

| Measure | Observed |
| --- | --- |
| Direction, cause and supporting evidence | Direction 4/4. Cause/state 3/4 and exact email support set 3/4. The conflicting permit report was missed. |
| D&D | 6/6 exact chargeable-day and amount pairs across import combined, export detention and export storage. |
| OCR and bundles | 5 pages processed, 4 bundle parts, 1 identity restriction and 1 low-confidence page. Quantity mismatch found, with zero extra or missed mismatches on the scored pair. |
| Draft decision | 3/4. A supported import received a draft. The other supported request, an export rollover, was sent to manual review because Llama abstained. Both expected handover requests stayed manual. The conflict happened to be stopped by the model's abstention, which does not repair the cause classification. |
| Citations | All 4 emitted staff citations resolved to the expected indexed section, version and exact source page. |
| Unsupported statements | Zero customer statements with unknown evidence out of one emitted statement. The structured selection test rejects fabricated IDs. Broader semantic hallucination and relevance rates need independent review. |
| Seeded privacy signals | Zero flags in 689 encoder inputs, 677 index entries, 15 masked evidence records, 6 model prompt payloads, 6 model responses, 7 answer objects and 8 trace rows. |

## Actual usage and timings

The live loopback run used Llama 3.1 8B and quantized multilingual E5. The three staff model calls used 949 input and 58 output tokens, averaging 316.3 and 19.3 per call. Three customer model calls used 569 input and 48 output tokens, averaging 189.7 and 16.0. One of four customer requests was routed before the model call, yielding an average of 142.3 input and 12.0 output tokens per customer message across the test. E5 processed 39,585 non-padding passage tokens across 677 inputs and 282 query tokens across 12 inputs, including the separate retrieval comparison.

| Timed operation | Observed on audit machine |
| --- | --- |
| Synthetic shipment ingest and assessment, including OCR | 10.27 s |
| Initial index build | 48.10 s |
| Semantic and keyword ranking on 8 questions | 112.58 ms and 9.23 ms, respectively |
| Customer draft or handover assessment | 0.09 to 5.82 s, four requests |
| Staff answer with citations | 4.34 to 11.81 s, three questions |
| Concurrent simulated approval and delivery workflow | 0.95 s for the development test period described above |

Pricing checked on 2026-12-08. Ollama lists local execution on its USD 0 subscription tier and publishes per-token rates for its hosted models. The trial used only the installed model and ONNX E5 checkpoint, with no hosted API calls. Ollama cloud rates therefore do not enter the measured run. [Ollama pricing](https://ollama.com/pricing) · [Ollama local execution](https://docs.ollama.com/faq) · [Local E5 checkpoint](https://huggingface.co/Xenova/multilingual-e5-small)

| Unit | Local model provider fee | Local embedding provider fee | Observed or extrapolated |
| --- | --- | --- | --- |
| Staff question | RM0 | RM0 | Measured loopback requests |
| Customer message | RM0 | RM0 | Measured loopback requests and deterministic routing |
| Day, 10 staff questions and 20 customer messages | RM0 | RM0 | Planning scenario. 20 messages represent 20% of the 100-job teaching snapshot |

Provider estimate is `10 × RM0 + 20 × RM0`. Actual daily volumes are unmeasured. Hardware, electricity, hosting and staff costs remain separate. A relative error percentage is undefined for the zero provider-fee baseline. Total cost reconciliation needs metered wall power, the applicable tariff and allocated hardware and staffing cost. Cache repeated masked requests, skip generation for deterministic handovers and rebuild the corpus after source changes to reduce compute.

The [masked run log](../logs/masked-run.log) contains only aggregates from these runs. Regenerating the live result can change timing and model selections.
