# Project rules

- Use permitted exports, documents and company files only. Never access the legacy database, including inside Docker, or unpack its image. Our own application database is allowed.
- Use 2026-11-20 as the default scenario date. Keep it configurable and separate from reminder time, which uses the real clock.
- Treat supplied data as private, including during coding. Inspect it through local scripts that return only schemas, counts and masked samples. Never expose raw records, personal data or images to Codex or cloud models. Mask before every model call and index operation. Keep re-identification local and authorised.
- Never invent evidence, rules, citations, test results or completed demos.
- Work incrementally. Read only relevant files, avoid data dumps and unrelated rewrites, and run targeted checks. Update `docs/PROGRESS.md` after each stage. Reply with at most eight bullets covering what changed, what was tested, blockers and what is next.
