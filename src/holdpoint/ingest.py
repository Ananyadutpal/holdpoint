"""Turn PDF / DOCX / XLSX / CSV / TXT into Document objects.

No LLM here. Scanned PDF pages are marked needs_transcription; the pipeline
decides later whether a vision-capable provider can transcribe them.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path

from .models import Document, Page, Table
from .config import settings

SUPPORTED = {".pdf", ".docx", ".xlsx", ".xlsm", ".csv", ".txt", ".md"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return s[:40] or "doc"


def ingest(path: str | Path, doc_id: str | None = None) -> Document:
    p = Path(path)
    ext = p.suffix.lower()
    did = doc_id or slug(p.stem)
    base = dict(id=did, filename=p.name, path=str(p), sha256=sha256_file(p))
    if ext == ".pdf":
        return Document(kind="pdf", **base, **_pdf(p))
    if ext == ".docx":
        return Document(kind="docx", **base, **_docx(p))
    if ext in (".xlsx", ".xlsm"):
        return Document(kind="xlsx", **base, **_xlsx(p))
    if ext == ".csv":
        return Document(kind="csv", **base, **_csv(p))
    if ext in (".txt", ".md"):
        return Document(kind="txt", **base, **_txt(p))
    raise ValueError(f"Unsupported file type: {p.name}")


def ingest_many(paths: list[str | Path]) -> dict[str, Document]:
    docs: dict[str, Document] = {}
    for path in paths:
        did = slug(Path(path).stem)
        n, cand = 2, did
        while cand in docs:
            cand = f"{did}_{n}"
            n += 1
        docs[cand] = ingest(path, cand)
    return docs


# ------------------------------------------------------------------- PDF
def _pdf(p: Path) -> dict:
    import pymupdf as fitz

    min_chars = settings()["ingest"]["min_text_chars_per_page"]
    pages: list[Page] = []
    warnings: list[str] = []
    with fitz.open(p) as pdf:
        for i, page in enumerate(pdf, start=1):
            text = page.get_text("text") or ""
            if len(text.strip()) < min_chars and page.get_images(full=True):
                pages.append(Page(n=i, text=text.strip(), source_mode="needs_transcription"))
                warnings.append(f"Page {i} has no usable text layer (looks like a scan).")
            else:
                pages.append(Page(n=i, text=text))
    return {"pages": pages, "warnings": warnings}


def render_pdf_page_png(path: str, n: int, dpi: int = 150) -> bytes:
    import pymupdf as fitz

    with fitz.open(path) as pdf:
        return pdf[n - 1].get_pixmap(dpi=dpi).tobytes("png")


# ------------------------------------------------------------------ DOCX
def _docx(p: Path) -> dict:
    import docx
    from docx.oxml.ns import qn

    d = docx.Document(str(p))
    pages: list[list[str]] = [[]]
    tables: list[Table] = []

    def para_text_with_breaks(par) -> list[str]:
        chunks, cur = [], []
        for run in par._p.iter():
            if run.tag == qn("w:t") and run.text:
                cur.append(run.text)
            elif run.tag == qn("w:br") and run.get(qn("w:type")) == "page":
                chunks.append("".join(cur))
                cur = []
                chunks.append("\f")
            elif run.tag == qn("w:tab"):
                cur.append("\t")
            elif run.tag == qn("w:footnoteReference"):
                cur.append(f"[{run.get(qn('w:id'))}]")
        chunks.append("".join(cur))
        return chunks

    body = d.element.body
    tcount = 0
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            from docx.text.paragraph import Paragraph

            for chunk in para_text_with_breaks(Paragraph(child, d)):
                if chunk == "\f":
                    pages.append([])
                elif chunk.strip():
                    pages[-1].append(chunk)
        elif child.tag == qn("w:tbl"):
            from docx.table import Table as DTable

            tcount += 1
            t = DTable(child, d)
            rows = []
            for r in t.rows:
                cells = []
                for c in r.cells:
                    txt = c.text.strip()
                    if not cells or cells[-1] != txt:  # merged cells repeat
                        cells.append(txt)
                rows.append(cells)
            if rows:
                name = f"table_{tcount}"
                tables.append(
                    Table(name=name, header=rows[0], header_row=1, rows=rows[1:], row_numbers=list(range(2, len(rows) + 1)))
                )
                pages[-1].append("\n".join(f"{name}!R{i}: " + " | ".join(r) for i, r in enumerate(rows, start=1)))

    # Footnotes and footers often hide exclusions and validity. Read them.
    extra: list[str] = []
    for rel in d.part.rels.values():
        if "footnotes" in rel.reltype:
            from lxml import etree

            root = etree.fromstring(rel.target_part.blob)
            for fn in root.iter(qn("w:footnote")):
                fid = fn.get(qn("w:id"))
                txt = "".join(t.text or "" for t in fn.iter(qn("w:t"))).strip()
                if txt and fid not in ("-1", "0"):
                    extra.append(f"Footnote [{fid}]: {txt}")
    for sec in d.sections:
        for part in (sec.footer, sec.header):
            try:
                txt = "\n".join(par.text for par in part.paragraphs if par.text.strip())
            except Exception:
                txt = ""
            if txt and txt not in extra:
                extra.append(txt)
    if extra:
        pages[-1].append("\n".join(extra))

    return {
        "pages": [Page(n=i, text="\n".join(lines)) for i, lines in enumerate(pages, start=1) if lines or i == 1],
        "tables": tables,
    }


# ------------------------------------------------------------------ XLSX
def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return str(v).strip()


def _table_from_rows(name: str, raw: list[tuple[int, list[str]]]) -> Table | None:
    raw = [(n, r) for n, r in raw if any(c for c in r)]
    if not raw:
        return None
    hdr_idx = 0
    for i, (_, r) in enumerate(raw[:15]):
        nonempty = [c for c in r if c]
        if len(nonempty) >= 2 and sum(not re.fullmatch(r"[-$\d.,% ]+", c) for c in nonempty) >= max(2, len(nonempty) - 1):
            hdr_idx = i
            break
    header_row, header = raw[hdr_idx]
    rows = raw[hdr_idx + 1 :]
    return Table(name=name, header=header, header_row=header_row, rows=[r for _, r in rows], row_numbers=[n for n, _ in rows])


def _xlsx(p: Path) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(p, data_only=True, read_only=False)
    wb_f = None
    pages, tables, warnings = [], [], []
    for si, ws in enumerate(wb.worksheets, start=1):
        raw: list[tuple[int, list[str]]] = []
        lines = [f"[Sheet: {ws.title}]"]
        for row in ws.iter_rows():
            vals = [_cell(c.value) for c in row]
            rn = row[0].row
            # formulas without cached values come back as None; show the formula text instead
            if any(c.value is None for c in row):
                if wb_f is None:
                    wb_f = openpyxl.load_workbook(p, data_only=False)
                fr = wb_f[ws.title][rn]
                for j, c in enumerate(row):
                    if c.value is None and j < len(fr) and isinstance(fr[j].value, str) and fr[j].value.startswith("="):
                        vals[j] = fr[j].value
                        warnings.append(f"{ws.title}!R{rn}: formula {fr[j].value} has no cached value; shown as written.")
            while vals and vals[-1] == "":
                vals.pop()
            if any(vals):
                raw.append((rn, vals))
                lines.append(f"{ws.title}!R{rn}: " + " | ".join(vals))
        # cell comments are another hiding place for conditions
        for row in ws.iter_rows():
            for c in row:
                if c.comment and c.comment.text.strip():
                    lines.append(f"{ws.title}!{c.coordinate} comment: {c.comment.text.strip()}")
        t = _table_from_rows(ws.title, raw)
        if t:
            tables.append(t)
        pages.append(Page(n=si, text="\n".join(lines), label=ws.title))
    return {"pages": pages, "tables": tables, "warnings": warnings}


# ------------------------------------------------------------------- CSV
def _csv(p: Path) -> dict:
    raw_text = p.read_bytes().decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(raw_text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(raw_text), dialect))
    name = "csv"
    raw = [(i, [c.strip() for c in r]) for i, r in enumerate(rows, start=1)]
    t = _table_from_rows(name, raw)
    lines = [f"{name}!R{n}: " + " | ".join(r) for n, r in raw if any(r)]
    return {"pages": [Page(n=1, text="\n".join(lines), label=name)], "tables": [t] if t else []}


# ------------------------------------------------------------------- TXT
def _txt(p: Path) -> dict:
    text = p.read_bytes().decode("utf-8", errors="replace")
    chunks = text.split("\f") if "\f" in text else [text]
    return {"pages": [Page(n=i, text=c) for i, c in enumerate(chunks, start=1)]}


def page_batches(doc: Document, max_chars: int | None = None) -> list[list[Page]]:
    """Group pages into batches under max_chars. A single oversize page is split, never cut."""
    max_chars = max_chars or settings()["ingest"]["max_chars_per_batch"]
    batches: list[list[Page]] = []
    cur: list[Page] = []
    size = 0
    for pg in doc.pages:
        if pg.source_mode == "needs_transcription":
            continue
        if len(pg.text) > max_chars:
            if cur:
                batches.append(cur)
                cur, size = [], 0
            lines = pg.text.split("\n")
            part: list[str] = []
            psize = 0
            for ln in lines:
                if psize + len(ln) > max_chars and part:
                    batches.append([Page(n=pg.n, text="\n".join(part), source_mode=pg.source_mode, label=pg.label)])
                    part, psize = [], 0
                part.append(ln)
                psize += len(ln) + 1
            if part:
                batches.append([Page(n=pg.n, text="\n".join(part), source_mode=pg.source_mode, label=pg.label)])
            continue
        if size + len(pg.text) > max_chars and cur:
            batches.append(cur)
            cur, size = [], 0
        cur.append(pg)
        size += len(pg.text)
    if cur:
        batches.append(cur)
    return batches


def render_pages(pages: list[Page], doc_id: str) -> str:
    out = []
    for pg in pages:
        tag = f"[doc={doc_id} page={pg.n}" + (f" sheet={pg.label}" if pg.label else "") + (" (vision transcription)" if pg.source_mode == "vision" else "") + "]"
        out.append(f"{tag}\n{pg.text.strip()}")
    return "\n\n".join(out)
