# Freight Hold Assistant

An individual Capstone 2 prototype for Port Klang freight operations. It helps staff answer customer hold, shipment status and demurrage and detention (D&D) queries with evidence.

- Author: Johan Ibrahim Bin Ahmad Abdullah
- Scenario date: 20 November 2026, configurable. Reminder timing uses the real clock.

## What works

The app links permitted exports, tracker sheets, emails and locally OCR'd documents across import and export shipments. It produces evidence timelines, mismatch checks and Decimal D&D estimates when inputs support them. Operations reviews drafts and approves an exact reply revision. Supervisors manage review and audit. Administrators manage users, links and procedures. Staff can ask the read-only procedure and case assistant.

Code handles ownership, dates, arithmetic and approval. Local AI ranks masked text and selects supplied evidence. Staff review claims and decide what to send. Planned work includes production controls, stronger negation handling, broader validation and measured human review. [Design and improvement plan](docs/DESIGN.md)

## Run on Windows

In Command Prompt, install the dependencies, configure external paths and start the staff app using the [step-by-step guide](docs/WINDOWS_SETUP.md). It includes the supplied display and simulator, local OCR, isolated demo data, Admin bootstrap, SMTP and a dedicated real Telegram bot rehearsal. There are no default staff passwords.

## Architecture

```mermaid
flowchart LR
  A[Permitted exports and messages] --> B[Local extraction and ownership]
  B --> C[Mask and link]
  C --> D[Masked facts and local retrieval]
  D --> E[Local model and citation validation]
  E --> F[Staff review and approval]
  F --> G[Telegram outbox and SMTP reminders]
```

The [full data flow](docs/DESIGN.md) includes the restricted re-identification vault and review boundaries.

## Example

In the fictional rehearsal, `Why is DM000101 held?` can yield a draft pointing to pending permit approval from a fictional email. Staff see the timeline, supporting evidence and policy citation before approving. A question about the unsupported demo shipment routes to staff with a reason and no draft. [Demo and code walkthrough](docs/DEMO.md)

## Evidence, privacy and security

Retrieval uses local multilingual E5 plus a plain keyword baseline. Current procedures are effective-date checked. Archived cases are historical. Staff citations resolve to authorized source pages. Model inputs exclude raw documents and use masked questions or operational intents and validated candidates. [RAG and harness](docs/RAG.md) · [Privacy Design Note and DPIA](docs/PRIVACY.md) · [Roles, security and recovery](docs/STAFF_WORKFLOW.md)

## Evaluation, timings and cost

All 24 development and regression tests passed. The frozen holdout scored cause and evidence 3/4 each, D&D 6/6, citations 4/4 and draft decisions 3/4. Semantic retrieval hit 3/6 answerable prompts in the top three versus 1/6 for keyword search. Both abstained on the two unrelated prompts. The small seeded privacy scan found zero matches across the checked surfaces.

The live local run measured model and embedding tokens and latency. Provider usage fees were RM0 in the local configuration. Time saved was measured once on the prototype. A D&D charges ticket (S05, mock draft, student as reviewer) took 3.6 minutes for identification, evidence, calculation check and review, against a 15-minute estimated manual baseline: about 11.4 minutes (76%) saved in a single trial. The baseline is an estimate, and a paired multi-reviewer timing is still pending. All-in deployment costs are pending. A plain negation was missed and one supported export was handed over. Treat missing evidence, doubtful OCR, unclear ownership and unresolved delivery as review cases. [Results, costs and before/after timing plan](docs/EVALUATION.md) · [Masked run log](logs/masked-run.log)

## Demo video

https://github.com/user-attachments/assets/f0dfeafe-65e8-4aad-ac0b-bb6986731a33

The 2:02 recording uses the fictional demo shipments and the local Telegram simulator, with burned-in captions and no narration. Customer drafts are labelled mock drafts, and Operations approves each reply by hand. The staff assistant answer comes from the live local model. Unrelated simulator chats were hidden on screen for privacy. Inline playback was checked while signed out. The caption plan is in [demo-captions.srt](demo-captions.srt), and the script in [DEMO.md](docs/DEMO.md).

## Submission

[Requirements and audit](docs/REQUIREMENTS.md) · [Publishing and remaining checks](docs/PUBLISHING.md) · [Progress](docs/PROGRESS.md)

Project data was processed locally under the repository privacy rules. Original project code and documentation use [MIT](LICENSE). Supplied course materials and third-party models retain their respective terms.
