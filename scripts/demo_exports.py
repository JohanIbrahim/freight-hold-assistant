"""Create a new directory of fictional shipment exports for an isolated rehearsal."""

import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    files = {
        "LEGACY_JOB_LIST.txt": "".join(
            f"{job:11}{direction} {'Harbor Demo Co':22}{bill:21} {'Demo vessel':18}23.11.2026 OPN\n"
            for job, direction, bill in (("DM000101", "I", "DEMOBL100001"), ("DM000102", "E", "DEMOBL100002"))
        ),
        "SE16_PTYMST.txt": "PARTYID\tNAME\nDEMO001\tHarbor Demo Co\n",
        "emails/permit.eml": (
            "From: training@example.invalid\nSubject: DM000101\nDate: Thu, 19 Nov 2026 09:00:00 +0800\n"
            "\nPermit pending.\n"
        ),
    }
    root.mkdir()
    (root / "emails").mkdir()
    for name, content in files.items():
        (root / name).write_text(content, encoding="utf-8")
    print("Created two fictional training shipments and one evidence message.")


if __name__ == "__main__":
    main()
