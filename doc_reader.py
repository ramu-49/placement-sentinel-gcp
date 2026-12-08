import csv
import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

import docx
import pandas as pd
import pdfplumber
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook

MAX_PDF_PAGES = 300
MIN_IMAGE_BYTES = 30000
MAX_OCR_BYTES = 15 * 1024 * 1024
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
UNSUPPORTED_TYPES = (".doc", ".ppt", ".pptx", ".zip", ".rar", ".7z", ".odt", ".ods", ".rtf")
BLOCK_TAGS = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"}
OCR_PROMPT = (
    "Transcribe all text in this document exactly as written. "
    "Keep every table row on its own line with cells separated by ' | '. "
    "Copy every name, registration number and ID character by character. "
    "Do not summarise, translate, correct or omit anything. "
    "Output only the transcription."
)


@dataclass
class Document:
    filename: str
    kind: str
    lines: list = field(default_factory=list)
    complete: bool = True
    via_ocr: bool = False
    issues: list = field(default_factory=list)

    @property
    def text(self):
        return "\n".join(self.lines)


def clean_cell(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split())


def row_to_line(cells):
    parts = [clean_cell(c) for c in cells]
    return " | ".join(p for p in parts if p)


def text_to_lines(text):
    lines = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if line:
            lines.append(line)
    return lines


SIGNATURE_START = re.compile(
    r"^\s*(warm |best |kind |with |thanks and |thanks & )?regards\b|^\s*yours (sincerely|faithfully)\b|^\s*disclaimer\s*:",
    re.I,
)
QUOTED_REPLY_START = re.compile(r"^\s*(on .{5,120} wrote:|-{3,}\s*original message\s*-{3,}|from:\s.+sent:\s)", re.I)
RANKING_LINE = re.compile(r"QS World University|NIRF|NAAC Accreditation|Shanghai ARWU|Times Higher Education", re.I)
MIN_BODY_LINES = 2


def strip_boilerplate(text):
    lines = (text or "").splitlines()
    kept = []
    for line in lines:
        if SIGNATURE_START.match(line) or QUOTED_REPLY_START.match(line):
            if len([l for l in kept if l.strip()]) >= MIN_BODY_LINES:
                break
        if RANKING_LINE.search(line) or line.lstrip().startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def decode_text(raw):
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="ignore")


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(html_text):
    extractor = _TextExtractor()
    extractor.feed(html_text or "")
    extractor.close()
    lines = []
    for raw in "".join(extractor.parts).splitlines():
        cells = [" ".join(c.split()) for c in raw.split("|")]
        line = " | ".join(c for c in cells if c)
        if line:
            lines.append(line)
    return "\n".join(lines)


def read_csv(filename, raw):
    text = decode_text(raw)
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    lines = [row_to_line(row) for row in csv.reader(io.StringIO(text), dialect)]
    return Document(filename, "csv", [line for line in lines if line])


def read_xlsx(filename, raw):
    workbook = load_workbook(io.BytesIO(raw), data_only=True)
    lines = []
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows(values_only=True):
            line = row_to_line(row)
            if line:
                lines.append(line)
    workbook.close()
    return Document(filename, "excel", lines)


def read_xls(filename, raw):
    frames = pd.read_excel(
        io.BytesIO(raw), sheet_name=None, header=None, dtype=str, keep_default_na=False
    )
    lines = []
    for frame in frames.values():
        for row in frame.itertuples(index=False):
            line = row_to_line(row)
            if line:
                lines.append(line)
    return Document(filename, "excel", lines)


def read_spreadsheet(filename, raw):
    lower = filename.lower()
    readers = [read_xlsx, read_xls] if lower.endswith((".xlsx", ".xlsm")) else [read_xls, read_xlsx]
    last_error = None
    for reader in readers:
        try:
            return reader(filename, raw)
        except Exception as e:
            last_error = e
    raise last_error


def table_lines(table):
    lines = []
    for row in table.rows:
        seen = []
        cells = []
        for cell in row.cells:
            if any(cell._tc is tc for tc in seen):
                continue
            seen.append(cell._tc)
            cells.append(cell.text)
            for nested in cell.tables:
                lines.extend(table_lines(nested))
        line = row_to_line(cells)
        if line:
            lines.append(line)
    return lines


def read_docx(filename, raw):
    document = docx.Document(io.BytesIO(raw))
    lines = []
    for child in document.element.body.iterchildren():
        if child.tag.endswith("}p"):
            line = " ".join(Paragraph(child, document).text.split())
            if line:
                lines.append(line)
        elif child.tag.endswith("}tbl"):
            lines.extend(table_lines(Table(child, document)))
    return Document(filename, "word", lines)


def apply_ocr(doc, raw, mime_type, ocr):
    if ocr is None:
        doc.issues.append("text could not be extracted and OCR is unavailable")
        return
    if len(raw) > MAX_OCR_BYTES:
        doc.issues.append("file too large for OCR")
        return
    try:
        transcription = ocr(raw, mime_type)
    except Exception as e:
        doc.issues.append(f"OCR failed: {e}")
        return
    doc.lines.extend(text_to_lines(transcription or ""))
    doc.via_ocr = True
    doc.issues.append("read through OCR, so a missing name cannot be trusted")


def read_pdf(filename, raw, ocr):
    lines = []
    blank_pages = 0
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        total_pages = len(pdf.pages)
        for page in pdf.pages[:MAX_PDF_PAGES]:
            page_lines = text_to_lines(page.extract_text() or "")
            for table in page.extract_tables():
                for row in table:
                    line = row_to_line(row)
                    if line:
                        page_lines.append(line)
            if not page_lines:
                blank_pages += 1
            lines.extend(page_lines)
    doc = Document(filename, "pdf", lines)
    if total_pages == 0:
        doc.complete = False
        doc.issues.append("the PDF has no pages")
    if total_pages > MAX_PDF_PAGES:
        doc.complete = False
        doc.issues.append(f"only the first {MAX_PDF_PAGES} of {total_pages} pages were read")
    if blank_pages:
        doc.complete = False
        doc.issues.append(f"{blank_pages} of {total_pages} pages had no extractable text")
        apply_ocr(doc, raw, "application/pdf", ocr)
    return doc


def read_image(filename, raw, mime_type, ocr):
    if len(raw) < MIN_IMAGE_BYTES:
        return None
    doc = Document(filename, "image", [], complete=False)
    apply_ocr(doc, raw, mime_type, ocr)
    return doc


def read_attachment(filename, raw_bytes, ocr=None):
    lower = filename.lower()
    extension = lower[lower.rfind("."):] if "." in lower else ""
    try:
        if extension == ".csv":
            return read_csv(filename, raw_bytes)
        if extension in (".xlsx", ".xlsm", ".xls"):
            return read_spreadsheet(filename, raw_bytes)
        if extension == ".docx":
            return read_docx(filename, raw_bytes)
        if extension == ".pdf":
            return read_pdf(filename, raw_bytes, ocr)
        if extension in IMAGE_TYPES:
            return read_image(filename, raw_bytes, IMAGE_TYPES[extension], ocr)
        if extension == ".txt":
            return Document(filename, "text", text_to_lines(decode_text(raw_bytes)))
        if extension in (".html", ".htm"):
            return Document(filename, "html", text_to_lines(html_to_text(decode_text(raw_bytes))))
        if extension in UNSUPPORTED_TYPES:
            return Document(
                filename, "unsupported", [], complete=False,
                issues=[f"{extension} files cannot be read automatically"],
            )
    except Exception as e:
        return Document(
            filename, "unreadable", [], complete=False,
            issues=[f"could not open the file: {e}"],
        )
    return None