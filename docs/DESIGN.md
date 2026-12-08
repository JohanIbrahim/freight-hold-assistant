# Workflow and architecture

Customers ask about import and export shipments. Operations staff reconcile reports, pages and messages, validate a draft and decide what to send. Supervisors manage oversight and review. Admins manage access, chat links and procedures. The [role matrix](STAFF_WORKFLOW.md) lists the enforced permissions.

```mermaid
flowchart LR
  S[Permitted exports and company files]
  C[Telegram customer text]
  T[Telegram reply or SMTP reminder]
  subgraph Local[Local workspace and privacy boundary]
  A[Local parser and OCR]
  Q[Durable intake and ownership check]
  A --> M[Mask and link]
  Q --> M
  M --> V[Encrypted mapping vault]
  M --> E[Masked facts and provenance]
  M --> R[Local semantic and keyword index]
  E --> P[Timeline mismatch and Decimal D&D]
  R --> H[Candidate rules and history]
  P --> H
  H --> L[Local model selects supplied fact IDs]
  L --> X[Validate selections citations and policy]
  X --> U[Staff review or handover]
  U --> O[Approved revision and outbox]
  end
  S --> A
  C --> Q
  O --> T
```

Code owns joins, ownership, date and tariff arithmetic, validation and authorization. Embeddings rank masked text across English and Malay. The model selects among supplied facts. People decide whether the facts support a reply, handle exceptions, and approve exact reply revisions. Archived cases may guide a staff investigation without supporting a new shipment claim.

| Priority | Improvement | People, effort and cost driver |
| --- | --- | --- |
| 1 | Review disputed and unseen cases with staff and measure actual time | Operations and supervisor time to label cases and check source pages |
| 2 | Formalize customer-link verification, account offboarding and incident response | Admin and privacy owner time to set policy and review access |
| 3 | Move to a controlled HTTPS deployment with monitoring and production load checks | Infrastructure and security staff, compute, TLS, backup and monitoring |
| 4 | Improve OCR and terminology using a new development sample | Reviewer and engineer time to adjudicate errors and rerun evaluation |

Trust limits include unclear ownership, unsupported movement dates, poor OCR, missing or conflicting evidence, unverified procedures, unconfirmed send outcomes and local model failure. A citation identifies an evidence location. Staff still check what the page supports.
