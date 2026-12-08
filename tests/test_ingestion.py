import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import Fernet
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont

from src.freight_hold_assistant.demurrage import Hold, Tariff, Tier, calculate, carrier_tariff, current_rules
from src.freight_hold_assistant.documents import OCR, Page, document_kind, fields, read_pages, split_bundle
from src.freight_hold_assistant.ingestion import Ingestion, doc_measure
from src.freight_hold_assistant.parsing import decimal, delimited, identifier, parse_date, party_name
from src.freight_hold_assistant.privacy import Vault, mask_message
from src.freight_hold_assistant.private_store import open_store, persist, purge
from src.freight_hold_assistant.shipment import authorized_for_chat, causes, mismatches, summarize


def day(number):
    return date(2026, 11, number)


class TariffTests(unittest.TestCase):
    tariff = Tariff(5, 4, (Tier(5, Decimal(90), Decimal(160)), Tier(None, Decimal(150), Decimal(260))))

    def test_free_boundary_tiers_size_and_storage(self):
        self.assertEqual(calculate("import_combined", 20, day(1), day(6), self.tariff).amount, Decimal(0))
        self.assertEqual(calculate("import_combined", 20, day(1), day(7), self.tariff).amount, Decimal(90))
        self.assertEqual(calculate("import_combined", 20, day(1), day(11), self.tariff).amount, Decimal(450))
        self.assertEqual(calculate("import_combined", 20, day(1), day(12), self.tariff).amount, Decimal(600))
        self.assertEqual(calculate("export_detention", 40, day(1), day(11), self.tariff).amount, Decimal(1060))
        self.assertEqual(calculate("export_storage", 40, day(1), day(6), None).amount, Decimal(60))
        self.assertEqual(calculate("export_storage", 20, day(1), day(5), None).amount, Decimal(0))
        with self.assertRaises(ValueError):
            calculate("export_storage", 20, day(6), day(5), None)

    def test_policy_prorates_total_across_tiers_and_reconciles_rounding(self):
        holds = (Hold("permit", day(1), day(3)), Hold("congestion", day(6), day(7)))
        charge = calculate("import_combined", 20, day(1), day(12), self.tariff, holds)
        allocations = {item.cause: item for item in charge.allocations}
        self.assertEqual(allocations["permit"].amount, Decimal(200))
        self.assertEqual(allocations["permit"].party, "consignee")
        self.assertEqual(allocations["congestion"].amount, Decimal(100))
        self.assertEqual(allocations[None].amount, Decimal(300))
        fractional = Tariff(0, 0, (Tier(2, Decimal(".01"), Decimal(".01")), Tier(None, Decimal(".02"), Decimal(".02"))))
        charge = calculate("import_combined", 20, day(1), day(4), fractional, holds[:1])
        self.assertEqual(sum(item.amount for item in charge.allocations), Decimal(".04"))

    def test_overlaps_uncertain_day_evidence_and_chargeable_cap(self):
        holds = (Hold("permit", day(3), day(9)), Hold("congestion", day(7), day(10)),
                 Hold("permit", day(4), day(6)), Hold("duty", day(2), None))
        charge = calculate("import_combined", 20, day(1), day(12), self.tariff, holds, provisional=True)
        self.assertIn("overlapping_causes", charge.flags)
        self.assertIn("uncertain_hold_dates", charge.flags)
        self.assertIn("competing_causes_exceed_chargeable_days", charge.flags)
        self.assertIn("provisional_open_clock", charge.flags)
        self.assertEqual(sum(item.days for item in charge.allocations), 6)
        self.assertEqual(sum(item.amount for item in charge.allocations), charge.amount)
        only = calculate("import_combined", 20, day(1), day(9), self.tariff, holds[:1])
        self.assertEqual([(item.days, item.cause) for item in only.allocations], [(3, "permit")])

    def test_reference_effective_date_and_current_policy_versions(self):
        common = {"carrier_code": "TEST", "carrier": "Test Line", "import_combined_free_days": "5",
                  "export_empty_detention_free_days": "4", "rate_20ft_rm_per_day": "90", "rate_40ft_rm_per_day": "160"}
        rows = [(i, {**common, "tier_days": tier, "valid_from": effective}) for i, tier, effective in
                ((2, "5", "01/01/2026"), (3, "thereafter", "01/01/2026"), (4, "thereafter", "2027-01-01"))]
        self.assertEqual(carrier_tariff(rows, "Test Line", day(12)).reference_rows, (2, 3))
        self.assertIsNone(carrier_tariff(rows, "another line", day(12)))
        register = [(2, {"doc_code": "TAR-01", "version": "3", "status": "Current", "effective_date": "01/01/2026"}),
                    (3, {"doc_code": "POL-01", "version": "2", "status": "Current", "effective_date": "01/03/2026"})]
        self.assertTrue(current_rules(register, day(12)))
        self.assertFalse(current_rules(register + register[:1], day(12)))


class IngestionTests(unittest.TestCase):
    def test_legacy_formats_and_line_provenance(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.txt"
            path.write_bytes("PAGE 1\nJOB;AMOUNT;TEXT\nAB000001;1.234,50-;café\nSubtotal;1;\n"
                             "JOB;AMOUNT;TEXT\nAB000002;2,50;record\n".encode("cp1252"))
            rows = list(delimited(path, ";", "job"))
            self.assertEqual([line for line, _ in rows], [3, 6])
            self.assertEqual(rows[0][1]["text"], "café")
            self.assertEqual(decimal(rows[0][1]["amount"], decimal_comma=True), Decimal("-1234.50"))
        self.assertEqual(identifier("ABCD - 123 4567"), "ABCD1234567")
        for text in ("2026-11-20", "20.11.26", "20/11/2026", "20 Nov 2026"):
            self.assertEqual(parse_date(text), day(20))
        self.assertEqual(parse_date("8 Okt 2026"), date(2026, 10, 8))
        self.assertIsNone(parse_date("31/02/2026"))

    def test_ingestion_masks_and_links_with_multisheet_provenance(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            supplied = root / "supplied"
            exports, company, private = supplied / "exports", supplied / "company", root / "private"
            for directory in (supplied, exports, company, private, exports / "emails"):
                directory.mkdir()
            party = "Example Unique Trading Sdn Bhd"
            lines = [(exports / "LEGACY_JOB_LIST.txt", f"{'AB000001':11}I {party[:21]:22}{'QXYZ12345678':21}{'Demo Vessel':18}20.11.2026 OPN\n"),
                     (exports / "SE16_PTYMST.txt", f"PARTYID\tNAME\tNRIC\tEMAIL\nP1\t{party}\t900101-01-0000\talpha@example.invalid\n"),
                     (exports / "LEGACY_CONTAINER_LIST.csv", "JOB;CNTR NO;SZ;TY;SEAL;DISCH;GATE OUT;GATE IN;EMPTY RTN\nAB000001;QXYZ-1234567;20;GP;;10.11.2026;19.11.2026;;20.11.2026\n"),
                     (exports / "emails" / "alpha@example.invalid.eml", "From: alpha@example.invalid\nSubject: AB000001\nDate: Fri, 20 Nov 2026 10:00:00 +0800\n\nKastam valuation query. Expected departure 21/11/2026.\n")]
            for path, data in lines:
                path.write_text(data, encoding="utf-8")
            workbook = Workbook()
            workbook.active.append(["Free text banner"])
            active = workbook.create_sheet("Sensitive sheet name")
            active.append(["Job", "Customer", "B/L No", "Container", "ETA", "Remarks"])
            active.append(["AB000001", party, "QXYZ12345678", "QXYZ 1234567", datetime(2026, 11, 20),
                           "Tunggu permit. Email alpha@example.invalid"])
            workbook.save(exports / "Ops_Tracker.xlsx")
            workbook.close()
            key = Fernet.generate_key().decode()
            vault = Vault(key)
            app = Ingestion(exports, company, vault, day(20), OCR("absent-test-ocr"))
            rows, counts = app.run()
            self.assertEqual(counts["ownership_verified"], 1)
            job = next(row for row in rows if row["kind"] == "job")
            tracker = next(row for row in rows if row["kind"] == "tracker")
            self.assertEqual(tracker["job"], job["job"])
            self.assertEqual(tracker["provenance"]["row"], 2)
            chat = vault.token("chat", "secret-chat")
            self.assertTrue(authorized_for_chat(job, [{"chat": chat, "party": job["party"]}], chat))
            self.assertFalse(authorized_for_chat(job, [{"chat": chat, "party": job["party"]}, {"chat": chat}], chat))
            assessment = next(summarize(rows, day(20), (), {}, False))
            self.assertTrue(any(item["state"] == "planned" for item in assessment["timeline"]))
            self.assertTrue(any(item["code"] == "valuation" for item in assessment["timeline"]))
            sample = mask_message("Kenapa ditahan? Contact alpha@example.invalid, 900101-01-0000")
            self.assertEqual(sample.intents, ("hold",))
            self.assertNotIn("1980-01-01", json.dumps(mask_message("Permit pending, DOB 01/01/1980").payload()))
            logs = json.dumps([*rows, assessment, sample.payload()])
            days = {"private": 30, "log": 7, "vault": 30, "index": 5}
            instant = datetime(2026, 12, 8, tzinfo=timezone.utc)
            with open_store(private, create=True) as database:
                persist(database, [*rows, assessment], vault, counts, days, now=instant)
                database.execute("INSERT INTO search_index VALUES (?, ?, ?, ?)",
                                 (tracker["id"], json.dumps(sample.payload()), instant.isoformat(),
                                  (instant + timedelta(days=days["index"])).isoformat()))
                with self.assertRaises(PermissionError):
                    vault.lookup(database, tracker["provenance"]["sheet"], authorised=False, now=instant)
                self.assertEqual(vault.lookup(database, tracker["provenance"]["sheet"], authorised=True, now=instant),
                                 "Sensitive sheet name")
                with self.assertRaises(ValueError):
                    Vault(Fernet.generate_key().decode()).verify_store_key(database)
            contents = (private / "freight-private.sqlite3").read_bytes()
            for forbidden in (party, "900101-01-0000", "AB000001", "QXYZ12345678", "alpha@example.invalid", "Sensitive sheet name"):
                self.assertNotIn(forbidden, logs)
                self.assertNotIn(forbidden.encode(), contents)
            with open_store(private) as database:
                applied = purge(database, {**days, "private": 1}, now=instant + timedelta(days=1))
                self.assertGreater(applied["private"], 0)
                self.assertEqual(applied["index"], 1)
                self.assertEqual(applied["log"], 0)
                self.assertGreater(purge(database, days, categories=("vault",), erase=True)["vault"], 0)
                self.assertTrue((exports / "Ops_Tracker.xlsx").is_file())
            settings = {**os.environ, "EXPORTS_DIR": str(exports), "COMPANY_FILES_DIR": str(company),
                        "PRIVATE_STATE_DIR": str(private), "FREIGHT_VAULT_KEY": key}
            cmd = [sys.executable, "-m", "src.freight_hold_assistant"]
            ingestion = subprocess.run([*cmd, "ingest"], env=settings, capture_output=True, text=True)
            self.assertEqual(ingestion.returncode, 0, ingestion.stderr)
            result = subprocess.run([*cmd, "shipment"], env=settings, input="QXYZ-1234567\n", text=True,
                                    capture_output=True, check=True)
            payload = json.loads(result.stdout)
            self.assertTrue(any(item["source"] == "tracker" for item in payload["evidence"]))
            self.assertNotIn("QXYZ1234567", result.stdout)

    def test_document_scope_cosmetics_and_evidence_conflict(self):
        self.assertEqual(party_name("EXAMPLE Sdn. Bhd."), party_name("Example Sdn Bhd"))
        self.assertEqual(doc_measure("1.5 tonnes", weight=True), doc_measure("1,500.0 KG", weight=True))
        base = {"kind": "shipment_pdf", "consignee": "owner", "quantity": "10:carton", "weight": "1500:kg"}
        rows = [{**base, "id": "source-a", "document_type": "bill_of_lading"},
                {**base, "id": "source-b", "document_type": "packing_list", "quantity": "12:carton"}]
        self.assertEqual([x["field"] for x in mismatches(rows)["issues"]], ["quantity"])
        positive = {"code": "valuation", "state": "reported", "source": "source-a", "date": None,
                    "reported_on": None, "until": None, "containers": []}
        self.assertEqual(causes([positive, {**positive, "state": "contradicted", "source": "source-b"}])["state"],
                         "conflicting_evidence")
        self.assertEqual(document_kind("Identity Card\n123456-12-1234"), "identity_restricted")
        self.assertEqual(fields("Packing List\nB/L\nQXYZ12345678\nTotal: 12 cartons   Gross 1,500.0 kg")["weight"], "1,500.0 kg")
        invoice = "Commercial Invoice\nDescription\nQty\nUnit USD\nAmount USD\nItem A\n20\n1.00\n20.00\nTotal: 20.00"
        self.assertEqual(fields(invoice)["quantity"], "20")
        pages = [Page(1, "", "text", None, "invoice"), Page(2, "", "text", None, None),
                 Page(3, "", "text", None, "packing_list")]
        self.assertEqual([part for part, _ in split_bundle(pages)], [1, 1, 2])


class LocalOCRTests(unittest.TestCase):
    def test_rotated_synthetic_scan_and_low_confidence(self):
        ocr = OCR(os.environ.get("TESSERACT_CMD", "tesseract"), os.environ.get("PDF_RENDERER_CMD", "pdftoppm"),
                  os.environ.get("OCR_LANGUAGES", "eng+msa"))
        if not ocr.ready:
            self.skipTest("Install local Tesseract and Poppler for OCR verification.")
        self.assertIsNotNone(shutil.which(ocr.renderer))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.pdf"
            image = Image.new("L", (1000, 700), 237)
            font = ImageFont.load_default(size=40)
            canvas = ImageDraw.Draw(image)
            canvas.multiline_text((50, 60), "Packing List\nB/L: QXYZ12345678\nGross weight: 500 kg\nQuantity: 12 cartons",
                                  fill=98, font=font, spacing=25)
            image.rotate(90, expand=True, fillcolor=237).save(path, save_all=True,
                                                            append_images=[Image.new("L", image.size, 255)])
            rotated, blank = list(read_pages(path, ocr))
            self.assertEqual(rotated.kind, "packing_list")
            self.assertEqual(rotated.method, "ocr")
            self.assertEqual(fields(rotated.text)["quantity"], "12 cartons")
            self.assertIn("low_confidence", blank.flags)


if __name__ == "__main__":
    unittest.main()
