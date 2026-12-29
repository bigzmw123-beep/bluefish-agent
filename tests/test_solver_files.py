import csv
import json
import tempfile
import unittest
import zipfile
from importlib.util import find_spec
from pathlib import Path

from bluefish_agent.solver.files import read_file, table_stats, tools, write_file, write_table
from bluefish_agent.solver.registry import Registry, ToolContext


class FileToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ctx = ToolContext({}, self.root / "outputs")
        self.ctx.outputs.mkdir()

    def attach(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8-sig")
        self.ctx.inputs[name] = path
        return path

    @unittest.skipUnless(find_spec("jsonschema"), "solver extra")
    def test_registered_schema_does_not_allow_model_to_choose_paths(self):
        catalog = Registry(tools())
        with self.assertRaises(ValueError):
            catalog.validate("read_file", {"name": "test.csv", "directory": str(self.root)})
        for name in ("../test.json", r"..\outside.json", "C:other.txt", "result.json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                write_file(self.ctx, name, "{}")
            with self.assertRaises(ValueError):
                read_file(self.ctx, name)

    def test_csv_preview_and_group_statistics_apply_to_different_ranges(self):
        self.attach(
            "记录.csv",
            "组别,金额\n甲,0.1\n甲,0.2\n乙,-3\n乙,1e1\n甲,NaN\n甲,Infinity\n乙,\n丙,未知\n",
        )
        preview = read_file(self.ctx, "记录.csv", offset=1, limit=2)
        self.assertEqual(preview["rows"], [["甲", "0.2"], ["乙", "-3"]])
        self.assertEqual(preview["next_offset"], 3)
        stats = table_stats(self.ctx, "记录.csv", "金额", "组别")
        self.assertEqual(stats["row_count"], 8)
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["invalid_rows"], 4)
        self.assertEqual(
            (stats["sum"], stats["mean"], stats["min"], stats["max"]), (7.3, 1.825, -3, 10)
        )
        groups = {item["group"]: item for item in stats["groups"]}
        self.assertEqual(groups["甲"]["sum"], 0.3)
        self.assertEqual(groups["乙"]["sum"], 7)
        self.assertIsNone(groups["丙"]["mean"])
        self.assertIsNone(groups["丙"]["min"])

    def test_malformed_input_never_reports_partial_aggregate(self):
        for text in ("", "x,x\n1,2", "x,y\n4", "y\n5", "x\n1e100000000", 'x\n"unclosed'):
            self.attach("bad.csv", text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                table_stats(self.ctx, "bad.csv", "x")

    def test_csv_round_trip_quotes_formulas_and_rejects_width_change(self):
        write_table(
            self.ctx,
            "report.csv",
            ["备注", "数额"],
            [["=1+1", -2], [" @A", "-3.5"], ["name,\nvalue", 4]],
        )
        with (self.ctx.outputs / "report.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[1], ["'=1+1", "-2"])
        self.assertEqual(rows[2], ["' @A", "-3.5"])
        self.assertEqual(rows[3][0], "name,\nvalue")
        with self.assertRaises(ValueError):
            write_table(self.ctx, "report.csv", ["x"], [[1, 2]])
        self.assertEqual(table_stats(self.ctx, "report.csv", "数额")["sum"], -1.5)

    def test_read_cannot_shadow_input_with_generated_output(self):
        source = self.attach("test.md", "original")
        with self.assertRaises(ValueError):
            write_file(self.ctx, "TEST.md", "forged")
        self.assertEqual(read_file(self.ctx, "test.md")["text"], "original")
        self.assertEqual(source.read_text("utf-8-sig"), "original")
        (self.root / "unrelated.txt").write_text("unrelated")
        with self.assertRaises(ValueError):
            read_file(self.ctx, "unrelated.txt")

    def test_text_paging_and_json_revision(self):
        write_file(self.ctx, "文档.md", "第一行\n第二行")
        part = read_file(self.ctx, "文档.md", limit=4)
        self.assertEqual(
            read_file(self.ctx, "文档.md", offset=part["next_offset"])["text"], "第二行"
        )
        write_file(self.ctx, "data.json", '{"score":1}')
        with self.assertRaises(ValueError):
            write_file(self.ctx, "data.json", '{"score":NaN}')
        self.assertEqual(json.loads(read_file(self.ctx, "data.json")["text"])["score"], 1)
        write_file(self.ctx, "data.json", '{"score":12}')
        self.assertEqual(json.loads(read_file(self.ctx, "data.json")["text"])["score"], 12)

    @unittest.skipUnless(find_spec("openpyxl"), "solver extra")
    def test_real_workbook_read_write_nondefault_sheet_and_formula_rejection(self):
        from openpyxl import load_workbook

        write_table(self.ctx, "demo.xlsx", ["组别", "数量"], [["甲", 3], ["乙", 4], ["=2+3", 0]])
        wb = load_workbook(self.ctx.outputs / "demo.xlsx")
        self.assertEqual(wb.active["A4"].data_type, "s")
        sheet = wb.create_sheet("补充")
        sheet.append(["数量"])
        sheet.append(["=SUM(1,2)"])
        wb.save(self.root / "source.xlsx")
        wb.close()
        self.ctx.inputs["source.xlsx"] = self.root / "source.xlsx"
        self.assertEqual(table_stats(self.ctx, "source.xlsx", "数量")["sum"], 7)
        self.assertEqual(
            table_stats(self.ctx, "source.xlsx", "数量", "组别")["groups"][2]["group"], "=2+3"
        )
        self.assertEqual(read_file(self.ctx, "source.xlsx", sheet="补充")["rows"], [["=SUM(1,2)"]])
        with self.assertRaises(ValueError):
            table_stats(self.ctx, "source.xlsx", "数量", sheet="补充")

    @unittest.skipUnless(find_spec("openpyxl"), "solver extra")
    def test_workbook_incorrect_dimensions_must_not_truncate_totals(self):
        write_table(self.ctx, "rows.xlsx", ["组别", "数量"], [["甲", 3], ["乙", None], ["丙", 7]])
        copy = self.root / "stale.xlsx"
        with (
            zipfile.ZipFile(self.ctx.outputs / "rows.xlsx") as src,
            zipfile.ZipFile(copy, "w") as dest,
        ):
            for file in src.namelist():
                data = src.read(file)
                if file == "xl/worksheets/sheet1.xml":
                    data = data.replace(b'dimension ref="A1:B4"', b'dimension ref="A1:A1"')
                dest.writestr(file, data)
        self.ctx.inputs[copy.name] = copy
        stats = table_stats(self.ctx, copy.name, "数量")
        self.assertEqual((stats["sum"], stats["row_count"], stats["invalid_rows"]), (10, 3, 1))
        self.attach("broken.xlsx", "not a workbook")
        with self.assertRaises(ValueError):
            read_file(self.ctx, "broken.xlsx")

    @unittest.skipUnless(find_spec("docx"), "solver extra")
    def test_real_word_heading_body_and_table(self):
        from docx import Document

        write_file(self.ctx, "文档.docx", "# 会议纪要\n正文")
        doc = Document(self.ctx.outputs / "文档.docx")
        self.assertEqual(doc.paragraphs[0].style.name, "Heading 1")
        table = doc.add_table(1, 2)
        table.cell(0, 0).text = "合计"
        table.cell(0, 1).text = "30"
        doc.save(self.root / "input.docx")
        self.ctx.inputs["input.docx"] = self.root / "input.docx"
        self.assertEqual(read_file(self.ctx, "input.docx")["text"], "会议纪要\n正文\n合计\t30")

    @unittest.skipUnless(find_spec("pypdf"), "solver extra")
    def test_pdf_text_extraction_and_encrypted_rejection(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        target = self.root / "source.pdf"
        writer = PdfWriter()
        page = writer.add_blank_page(400, 400)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 350 Td (Document fixture 123) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.write(target)
        self.ctx.inputs["source.pdf"] = target
        self.assertIn("Document fixture 123", read_file(self.ctx, "source.pdf")["text"])
        writer.encrypt("demo")
        writer.write(target)
        with self.assertRaises(ValueError):
            read_file(self.ctx, "source.pdf")
