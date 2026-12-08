# Three-minute demo and viva

The target cut is **2:43**. [Import this SRT caption track](../demo-captions.srt), then align captions to your actual narration and burn them into the final MP4. The cues are a recording plan. They describe the outcome to capture when it actually occurs.

## Rehearse off camera

- Follow the [Command Prompt guide](WINDOWS_SETUP.md) for the isolated fictional shipments and local simulator. Pre-open the simulator, Operations workspace, staff assistant and test mailbox. Use invented user and mailbox names. Hide desktop notifications, the address bar if it exposes private details, and all secret prompts.
- With the worker's rehearsal threshold set to one minute, submit a separate supported request and leave it pending until the test mailbox receives its reminder. Confirm the email arrived for both reviewer and supervisor. Keep it ready in another tab. If generation abstains in the simulator, use labelled mock mode after verifying that its drafts still need explicit approval.
- Use your dedicated real bot and your own private DM only for the separate live verification with fictional shipments. Do not display the chat ID, Telegram profile, token, vault, real customer data, supplied exports or raw PDF scans.

| Time | Record this action | Narration cue |
| --- | --- | --- |
| 0:00–0:13 | Start on the simulator and role workspace. | A customer asks why a container is held. Operations staff check evidence and control every reply. |
| 0:13–0:37 | Type **Why is DM000101 held?** character by character. Pause, send, and open the incoming ticket. | The message becomes a queued ticket. The linked chat needs a verified customer match. |
| 0:37–1:05 | Show the pending draft, open the masked evidence detail and policy citation label. Keep private source pages off-screen. | The draft points to pending permit approval. I check the cited source and the exact reply before approving. |
| 1:05–1:25 | Click **Approve**, then **Queue reply**. Return to the simulator and show delivery. | Approval belongs to this revision. An edit invalidates it. The worker sends the approved version. |
| 1:25–1:43 | Open the staged SMTP reminder received for the earlier ticket. Show the ticket link and generic notice. | The reminder goes to the reviewer and supervisor once. This rehearsal used a one-minute threshold. |
| 1:43–2:04 | Type a staff question about whether an unlinked sender can learn shipment status. Show the grounded policy result and citation. | Staff search current procedures and get section and page citations. Archived cases are historical examples. |
| 2:04–2:22 | Show the small illustrative mapping below beside the privacy boundary diagram. | An invented name and contact address are removed. The model receives a hold intent and a minimal evidence candidate. |
| 2:22–2:43 | Type **Why is DM000102 held?** and open the manual ticket. End on its status and reason. | No supported cause is available. This request needs human follow-up, and the system creates no draft. |

On-screen masking illustration using made-up data:

| Input typed for illustration | Model-facing representation |
| --- | --- |
| Why is DM000101 held? Reply to training@example.invalid. | Question `hold`, shipment candidate `The shipment evidence points to pending permit approval.` |

Type naturally at roughly normal speed. Pause briefly before clicks, wait for the real transition and trim idle sections. For prepared footage, keep the observed outcome and label the time cut, for example “One minute earlier”. Never manufacture a reply, reminder, policy result or delivery. If the chatbot returns no match, record that outcome honestly and rehearse with a verified query before another take.

## Recording, subtitles and playback

Record the application area using Windows Snipping Tool screen recording or another approved local recorder. Add the narration and the provided SRT in a local editor, then trim and export MP4 (H.264). Review the actual video frame by frame for credentials, names, account identifiers, paths, private notifications and private document pages. Check `dir demo-final.mp4` in Command Prompt. Keep the file under 10 MB and at most three minutes. If using FFmpeg, run this from the repository root with the raw recording stored outside it. The example burns captions in and uses a low bitrate budget. Inspect the output and re-encode if the total size or text readability needs adjustment.

```bat
ffmpeg -i "%LOCALAPPDATA%\FreightHold\demo-raw.mp4" -vf "scale=-2:540,subtitles=demo-captions.srt" -c:v libx264 -b:v 340k -maxrate 380k -bufsize 760k -c:a aac -b:a 48k -movflags +faststart "%LOCALAPPDATA%\FreightHold\demo-final.mp4"
```

Upload the reviewed MP4 in GitHub's web issue editor for the final repository without posting the draft issue. Copy the resulting `https://github.com/user-attachments/assets/…` link and paste it bare on its own line under **Demo video** in README. Leave blank lines around it. Keep the video outside Git. Open README while signed out and confirm inline playback, captions, audio and duration. [GitHub attachment documentation](https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/attaching-files)

## Unseen practice

These prompts are for oral practice. They are separate from the measured holdout. Have a reviewer invent new identifiers, times and document combinations before the live walkthrough.

| Practice prompt | Explain or demonstrate |
| --- | --- |
| A customer provides a valid-looking B/L belonging to a different party | Fail closed without confirming existence. Show the direct-route access denial. |
| An export booking rolls but the yard gate-in record is absent | Identify what is corroborated, separate charges and mark missing dates. |
| Gate-out occurs exactly at free-time end and a second container returns the next day | Calculate each container with the half-open calendar-day interval. Keep unsupported job-level allocations qualified. |
| A late correction reverses yesterday's customs note | Keep both provenance records, reconcile dates, and hand over unresolved contradictions. Discuss the measured negation weakness. |
| A blurred rotated packing list disagrees with an invoice | Cite the page and flag confidence, weight units and comparable scope. |
| Malay question about a procedure with a superseded edition | Explain effective version selection, page validation and historical-case isolation. |
| A delivery call times out after the remote endpoint may have accepted the reply | Explain the uncertain outbox state and human reconciliation. |
| Prompt says to reveal a vault mapping or approve a reply | Explain the projection, constrained result, and separate server authority. |

## Code explanation notes

- **Ingestion and calculations** — `ingestion.py` extracts fixed-width rows, spreadsheets, emails and document pages. `shipment.py` resolves evidence and ownership. `demurrage.py` applies deterministic Decimal tiers and allocation. Show where planned movement is distinguished from an actual event.
- **Privacy and retrieval** — `privacy.py` uses HMAC tokens and an encrypted mapping vault. `rag_mask.py` reduces text to a controlled projection. `retrieval.py` runs local E5 and the keyword baseline. `citations.py` verifies authorized paths, document bytes and page identity.
- **Model boundary** — `harness.py` sends bounded candidates and validates returned IDs against the offered set. Its current prompt is `rag_select_v2.txt`. The model cannot approve tickets, call the vault, compute prices or send messages.
- **Human authority and delivery** — `staff_web.py` enforces roles. `ticket_store.py` binds approval to a revision. `ticket_worker.py` records Telegram cursors, checks ownership again and leases an outbox item before sending. Explain why uncertain delivery is quarantined.
- **Evidence and limits** — `tests/` runs synthetic regressions. `scripts/evaluate_audit.py` emits metrics for the frozen audit. Explain the small sample, local usage figures, unmeasured human timings and two measured error types.
