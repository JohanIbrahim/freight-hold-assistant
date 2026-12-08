# Prepare a public GitHub release

These steps are for the student when ready. The working folder was prepared locally. Public visibility, signed-out playback, identity and the submission link require separate verification.

## Local review

1. Confirm the student name in the README author line. Prepare the hand-in file `<your_name>_capstone2.txt` outside the repository, with `Name:` and `Capstone 2 repository:` lines. Review every staged source, note, prompt, caption and the masked run log. Only original code, notes, prompts, clearly fictional fixtures and the reviewed aggregate log are in scope for MIT.
2. Keep source exports, supplied company files, the old system image, screenshots of protected information, tokens, databases, OCR artifacts and private model traces outside the repository. Keep the video outside Git. GitHub's video attachment supplies the playback link. Scan its frames and audio manually.
3. From Command Prompt in the intended repository, initialize Git once, then stage and inspect.

```bat
git init -b main
git add .
git status --short
git diff --cached --name-only
python scripts\check_release.py
git diff --cached --check
```

The checker inspects the index and Git commits reachable from refs and reflogs. It flags disallowed paths, binaries, several high-confidence credential patterns, and secret assignments in the sample environment file. It intentionally allows only expected text files. It does not prove the absence of private names, numbers, custom secrets or copied private text. Review the diff and `git log --all --stat` manually. Skip the init command in an existing checkout. Use your GitHub noreply address if you want your commit email kept private. [GitHub author email guide](https://docs.github.com/en/account-and-profile/how-tos/email-preferences/setting-your-commit-email-address)

4. Commit when the staged contents are reviewed. Scan again with history required.

```bat
git commit -m "Prepare Capstone 2 submission"
python scripts\check_release.py --require-history
```

## Publish when authorized

1. Create an empty **public** `freight-hold-assistant` repository in your GitHub account. Use your actual repository URL below.
2. Push the reviewed branch. Follow the [demo instructions](DEMO.md) to upload the MP4 attachment and put the bare video link in README. Review the new staged diff and history before pushing the README update.

```bat
git remote add origin https://github.com/YOUR-USERNAME/freight-hold-assistant.git
git push -u origin main
```

3. Open the repository while signed out. Confirm MIT, rendered diagram and links, and inline playback under three minutes with readable subtitles. Verify the submission text points to that public repository. Clone into an empty second location and follow [Windows setup](WINDOWS_SETUP.md) with the permitted source paths and new credentials.
4. If a key was exposed, revoke it with the provider and rotate it locally. If private material was exposed, restrict access, notify the incident owner, remove affected public uploads and replace the contaminated public history before resubmitting. A deletion commit alone leaves the previous blob reachable. [GitHub sensitive-data removal](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)

## Manual evidence still to collect

| Item | Completion evidence |
| --- | --- |
| Real bot verification | Dedicated BotFather bot and your private chat with fictional records, receipt of an explicitly approved reply and a verified manual handover |
| Paired human timing | Timestamped before/after step durations including review, edits, decision and send confirmation |
| Video recording and playback | Reviewed MP4 under 10 MB, running time at most three minutes, inline captions and signed-out playback |
| Public repository | Signed-out page check, clean clone, secret and data review of the actual published branch and history |
| Final identity and link | Actual student name and public repository URL in README and the submission text |
