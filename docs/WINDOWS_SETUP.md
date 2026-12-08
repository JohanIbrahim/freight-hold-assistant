# Windows Command Prompt setup

Run these commands in **Command Prompt**, from the repository root, with the supplied `Capstone2_student` folder beside it. Use 64-bit Python 3.11 or later, Git and Docker Desktop in Linux-container mode for the supplied teaching services. Install Tesseract with `eng` and `msa` data and Poppler with `pdftoppm.exe` for local OCR. Ollama is optional for actual local generation, and required for the live model rehearsal below. Keep permitted data and generated state outside the published checkout. Docker and model downloads need network access. [Tesseract installation](https://tesseract-ocr.github.io/tessdoc/Installation.html) · [Ollama for Windows](https://docs.ollama.com/windows)

## Supplied services

Open Docker Desktop and wait for its engine. Open a separate Command Prompt at the repository root. Start the supplied display and simulator services using the course launcher. Use only the display, simulator, mailbox and permitted files.

```bat
cd /d "%CD%\..\Capstone2_student"
call system_start.bat
```

The display is at [127.0.0.1:8081](http://127.0.0.1:8081), the simulator and test mailbox at [127.0.0.1:8082](http://127.0.0.1:8082), and the test SMTP receiver at `127.0.0.1:1026`. From the same legacy folder, stop services with `docker compose down`. If using an already imported course image, `docker compose up -d` is the alternate launch command. Keep the course folder unchanged. The assistant does not use its database, containers or image contents as sources.

## Install and configure the app

Open a new Command Prompt at the repository root.

```bat
py -3 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -m pip check
copy /-Y .env.example .env
if not exist "%LOCALAPPDATA%\FreightHold\work-state" mkdir "%LOCALAPPDATA%\FreightHold\work-state"
python scripts\fetch_embedding_model.py
where tesseract
tesseract --list-langs
where pdftoppm
```

If `conda` reports "Unable to create process" because the user folder name has a space, run it as `"%USERPROFILE%\anaconda3\python.exe" -m conda`. If the OCR tools are outside PATH, point `TESSERACT_CMD` and `PDF_RENDERER_CMD` at their executables. To use the optional Conda installation, run the following once, from the repository root. The installed data path can vary by distribution. Verify that both languages are available before ingesting.

```bat
conda create --yes --prefix "%CD%\instance\ocr-tools" --override-channels -c conda-forge tesseract poppler
set "TESSERACT_CMD=%CD%\instance\ocr-tools\Library\bin\tesseract.exe"
set "PDF_RENDERER_CMD=%CD%\instance\ocr-tools\Library\bin\pdftoppm.exe"
set "TESSDATA_PREFIX=%CD%\instance\ocr-tools\share\tessdata"
"%TESSERACT_CMD%" --list-langs
```

Set your paths. The supplied exports include the fixed-width job listing, container and reference tables, tracker, email files and documents. Company files include the current procedure register, policy PDFs and historical case index.

```bat
set "EXPORTS_DIR=%CD%\..\Capstone2_student\exports"
set "COMPANY_FILES_DIR=%CD%\..\Capstone2_student\company_files"
set "PRIVATE_STATE_DIR=%LOCALAPPDATA%\FreightHold\work-state"
set "SCENARIO_DATE=2026-11-20"
python -m src.freight_hold_assistant check
```

Set these paths in `.env` if you want them across terminals. Keep the state directory local and restricted to your user. Generate each secret once where nobody can see the display, then save it to your local credential manager. The command prompt helper reads secrets without echo and passes them through the child process environment. Close that child with `exit`.

```bat
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python -c "from secrets import token_urlsafe; print(token_urlsafe(48))"
python scripts\staff_shell.py data
```

In the child prompt, use the same vault key for all processes for this workspace. Use an address you control for the Admin account. For a local rehearsal, use the example and invent matching staff accounts. Passwords are chosen interactively.

```bat
python -m src.freight_hold_assistant ingest --counts-only
python -m src.freight_hold_assistant ingest
python -m src.freight_hold_assistant rag-index
python -m src.freight_hold_assistant staff-bootstrap --username freight-admin --email admin@example.invalid
exit
```

## Simulator workflow

Use two Command Prompt windows at the repository root, each with the same source and state settings. With Ollama running, pull the public model once using `ollama pull llama3.1:8b`. Use the longer timeout for a slower CPU. In a simulator rehearsal, `AI_PROVIDER=mock` gives a visibly labelled deterministic draft. It still requires staff approval. The default provider `disabled` routes requests to staff.

```bat
.venv\Scripts\activate.bat
set "AI_PROVIDER=ollama"
set "AI_MODEL=llama3.1:8b"
set "AI_TIMEOUT_SECONDS=45"
python scripts\staff_shell.py ui
python -m src.freight_hold_assistant staff-serve
```

In the worker window, repeat the activation, paths and model settings. The API base is the host root. The app appends the Bot API path. Container-host deployments use `host.docker.internal` for both teaching endpoints.

```bat
set "TELEGRAM_API_BASE=http://127.0.0.1:8082"
set "SMTP_HOST=127.0.0.1"
set "SMTP_PORT=1026"
python scripts\staff_shell.py worker
python -m src.freight_hold_assistant ticket-worker
```

At [127.0.0.1:8845](http://127.0.0.1:8845), sign in as Admin, then create Operations and Supervisor accounts with distinct fictional mailbox addresses for simulator capture. Link a verified simulator chat ID to a customer in Admin → Chat links. Sign in as Operations to inspect evidence, approve that revision and queue the reply. The local SMTP mailbox shows reminder receipts. In a dedicated rehearsal worker, set `REVIEW_REMINDER_MINUTES=1` **before** opening the worker child prompt. Restore 120 for normal runs.

## Isolated synthetic rehearsal and real Telegram bot

Create fresh exports and an isolated state directory from the repository root. Run this once with an unused folder or substitute a new demo directory. Keep `COMPANY_FILES_DIR` pointed at the permitted policy files, which the local app uses to verify rules and citations. The outward messages and shipment evidence in this environment are fictional. Keep raw policy/case pages and chat IDs out of the recording.

```bat
if not exist "%LOCALAPPDATA%\FreightHold\demo" mkdir "%LOCALAPPDATA%\FreightHold\demo"
python scripts\demo_exports.py "%LOCALAPPDATA%\FreightHold\demo\exports"
if not exist "%LOCALAPPDATA%\FreightHold\demo\state" mkdir "%LOCALAPPDATA%\FreightHold\demo\state"
set "EXPORTS_DIR=%LOCALAPPDATA%\FreightHold\demo\exports"
set "PRIVATE_STATE_DIR=%LOCALAPPDATA%\FreightHold\demo\state"
set "COMPANY_FILES_DIR=%CD%\..\Capstone2_student\company_files"
```

Repeat ingestion, index, bootstrap and UI startup for this state with a separate vault key and demo accounts. Apply the same isolated paths to the worker. Create a dedicated bot via `/newbot` in the official @BotFather chat and save its token securely. Use your own Telegram account to start a private DM with the bot. With the worker stopped, enter the token via the helper and then use the matching phrase command. Send only the exact 22-character phrase as its own message. Copy the resulting chat ID to Admin → Chat links and select **DEMO001**, the party ID of Harbor Demo Co. Set the demo `EXPORTS_DIR` and `PRIVATE_STATE_DIR` in this worker window too. Otherwise the vault-key check rejects the course state. In hidden prompts, paste with a right-click. Keep the token, pairing phrase, Telegram account details and chat ID off camera. Then start polling from the same secret-enabled prompt.

```bat
set "AI_PROVIDER=ollama"
set "AI_MODEL=llama3.1:8b"
set "AI_TIMEOUT_SECONDS=45"
python scripts\staff_shell.py worker --live-bot
python -m scripts.demo_chat_id
python -m src.freight_hold_assistant ticket-worker
```

Send `Why is DM000101 held?` from that DM. Review and approve as Operations, queue the approved reply, then verify it appears in the DM. Pairing messages appear as unrelated manual tickets. Leave them unanswered. A chat opens at most 8 tickets per minute, so wait a minute after the worker first starts before sending the question. Mock drafts are never delivered to real Telegram. Use the Ollama settings above, or have Operations write and approve a staff revision. For the hard case send `Why is DM000102 held?` and check for a manual reason with no draft. Use only made-up messages and operational test details. Keep the rehearsal isolated and revoke the bot token if exposed. The live bot setup remains a manual verification step. [Telegram bot setup](https://core.telegram.org/bots) · [Bot API polling](https://core.telegram.org/bots/api#getupdates)
