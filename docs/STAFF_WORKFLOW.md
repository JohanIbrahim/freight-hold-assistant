# Staff workflow

## Run the local workspace

Use a private state directory outside synced folders and the same vault key for the UI, worker, ingestion and index. Run shipment ingestion and build the procedure index before processing customer requests. The current POL-02 edition must be verified for assisted drafting. The default disabled provider hands verified requests to staff for manual replies. Select mock mode only for a simulator demonstration. Its drafts are labelled and still need explicit staff approval.

Run these commands from the project directory. Use a real staff email for the administrator.

~~~powershell
$env:FREIGHT_VAULT_KEY = Read-Host 'Vault key' -MaskInput
python -m src.freight_hold_assistant staff-bootstrap --username freight-admin --email admin@example.invalid
$env:STAFF_SESSION_SECRET = Read-Host 'Random session secret of at least 32 characters' -MaskInput
python -m src.freight_hold_assistant staff-serve
~~~

In a separate terminal, load the same vault key and configure the worker token. Use a synthetic token with the teaching simulator and a separately configured token for a live bot.

~~~powershell
$env:FREIGHT_VAULT_KEY = Read-Host 'Vault key' -MaskInput
$env:TELEGRAM_BOT_TOKEN = Read-Host 'Telegram bot or simulator token' -MaskInput
python -m src.freight_hold_assistant ticket-worker
~~~

The UI listens on loopback at port 8845. Keep its local server on loopback, or use an HTTPS reverse proxy for controlled access and set STAFF_PUBLIC_URL to the staff-facing address. Set the session secret separately from the vault key and keep it across server restarts. Use the ticket-worker command with --once for one queue iteration. Running a worker without a bot token still processes SMTP reminders and index refresh requests.

| Setting | Local default |
| --- | --- |
| TELEGRAM_API_BASE | http://127.0.0.1:8082 |
| SMTP_HOST and SMTP_PORT | 127.0.0.1 and 1026 |
| STAFF_PORT | 8845 |
| STAFF_PUBLIC_URL | http://127.0.0.1:8845 |
| REVIEW_REMINDER_MINUTES | 120, measured against the live clock |

For a worker in Docker that connects to the host's teaching tools, set TELEGRAM_API_BASE to http://host.docker.internal:8082 and SMTP_HOST to host.docker.internal. If the host endpoints are bound to host loopback only, run the worker on the host or make those endpoints reachable from the container within your authorised environment. To use a live bot, set TELEGRAM_API_BASE to https://api.telegram.org and use private chats. Use a dedicated bot with polling enabled. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Roles and approval

| Role | Access and actions |
| --- | --- |
| Operations | Assigned tickets and current authorised shipment evidence. Prepare a generic reply, write or edit an owned-shipment reply, reject it, approve the current revision, and queue an approved reply. |
| Supervisor | All tickets, overdue reviews, evidence within ticket ownership, audit history, revision history, reassignment to active Operations staff, and approval. |
| Admin | Staff accounts, role changes, password resets, verified links and revocation, and current procedure management. Admin can suspend or restore a current edition and request a register refresh. |

The source register remains authoritative. When an approved procedure update is available in the permitted source directory, request a refresh in the Admin screen. Suspended editions are excluded from retrieval and PDF viewing. Suspending or losing current POL-02 verification prevents assisted customer drafts. Staff sessions require active accounts, passwords chosen by staff, and CSRF protection on changes. Evidence access is checked again on each view. [Flask security considerations](https://flask.palletsprojects.com/en/stable/web-security/)

Intake verifies an Admin-managed chat link and a unique shipment owned by that customer. Unlinked and wrong-customer requests enter manual handover without shipment evidence. Operations can save the standard account-handler reply, approve that exact revision, and then queue it. An owned ticket can receive a staff-written reply when the evidence supports it. Review wording and recipients before approving. An edit creates a new revision, clears approval, and cancels a pending send. Reassignment and approval are auditable. A worker verifies the current link, approver and approved revision just before delivery.

## Reminders, recovery and records

The queue shows live pending and overdue counts. After a draft has waited **more than** the configured interval, it queues one reminder for the assigned Operations reviewer and the first active Supervisor account, in creation order. This requires both accounts to have staff emails. The email contains a generic review notice and the protected ticket link. The reminder record persists across worker restarts and reply edits.

The worker commits the Telegram update cursor together with deduplicated tickets. Interrupted assessments can be reclaimed. A Telegram rate-limit response explicitly refusing the request may be retried, as may a temporary SMTP rejection before acceptance. A transport timeout after possible delivery, a gateway failure with no confirmed outcome, or a worker interruption during delivery is marked uncertain. Use the supervisor audit to reconcile uncertain delivery against the authorised Telegram or mailbox view. Uncertain operations stay quarantined.

Message and reply text are encrypted at rest. The worker redacts expired ticket content using PRIVATE_RETENTION_DAYS and expires staff audit rows with LOG_RETENTION_DAYS. Explicit private-data erase clears private ticket contents and cancels pending deliveries. Verified chat links persist until Admin revokes them. Deduplication and delivery status metadata are retained separately.

The assistant reads current procedure and historical case citations and role-scoped ticket status. Staff-only evidence links stay inside the workspace. Ticket queries have no edit, approve or send operations.
