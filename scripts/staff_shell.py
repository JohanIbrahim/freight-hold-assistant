"""Open a local Command Prompt with secrets loaded in its child environment."""

import argparse
import getpass
import os
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("data", "ui", "worker"))
    parser.add_argument("--live-bot", action="store_true")
    args = parser.parse_args()
    variables = os.environ.copy()
    variables["FREIGHT_VAULT_KEY"] = getpass.getpass("Vault key: ")
    if args.mode == "ui":
        variables["STAFF_SESSION_SECRET"] = getpass.getpass("Staff session secret: ")
    if args.mode == "worker":
        variables["TELEGRAM_BOT_TOKEN"] = (getpass.getpass("Bot token: ") if args.live_bot else "simulator-rehearsal")
    if args.live_bot:
        if args.mode != "worker":
            parser.error("--live-bot requires worker mode")
        variables["TELEGRAM_API_BASE"] = "https://api.telegram.org"
    return subprocess.call(["cmd.exe", "/d", "/v:off", "/k"], env=variables)


if __name__ == "__main__":
    sys.exit(main())
