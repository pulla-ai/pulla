"""Read only the documents a user explicitly uploaded to a builder session."""

import io
import zipfile
from pathlib import PurePosixPath

from pulla.tabular import workbook_page
from pulla.templates.store import MAX_MATERIAL, TEXT_SUFFIXES

MAX_IMPORT = 16 * 1024**2
MAX_ENTRIES = 256
MAX_SHEETS = 12
SPREADSHEET_SUFFIXES = {".xlsx"}
IGNORED = {"node_modules", "__pycache__", "__MACOSX"}


def source_path(name):
    path = PurePosixPath(str(name).replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.name:
        raise ValueError("来源材料需要相对路径")
    return path


def supported(name):
    path = source_path(name)
    return all(
        not p.startswith(".") and p not in IGNORED for p in path.parts
    ) and path.suffix.lower() in TEXT_SUFFIXES | SPREADSHEET_SUFFIXES | {".zip"}


def _spreadsheet_to_text(name: str, raw: bytes) -> bytes:
    try:
        first = workbook_page(io.BytesIO(raw), {"sheet": 0, "row_limit": 200, "column_limit": 40})
    except Exception as exc:
        raise ValueError(f"表格「{name}」无法读取，请确认为有效的 .xlsx 文件") from exc
    sheet_names = list(first.get("sheets") or [])
    sections = []
    for idx in range(min(len(sheet_names), MAX_SHEETS)):
        page = first if idx == 0 else workbook_page(io.BytesIO(raw), {"sheet": idx, "row_limit": 200, "column_limit": 40})
        lines = [f"# Sheet {idx + 1}: {page.get('sheet') or sheet_names[idx]}"]
        row_numbers = page.get("row_numbers") or []
        for i, row in enumerate(page.get("rows") or []):
            rno = row_numbers[i] if i < len(row_numbers) else i + 1
            cells = [str(cell).replace("\t", " ").replace("\r\n", " ").replace("\n", " ") for cell in row]
            lines.append(f"r{rno}\t" + "\t".join(cells))
        if page.get("truncated"):
            lines.append("...（工作表内容较多，已截取前 200 行 × 40 列作为参考摘要）")
        sections.append("\n".join(lines))
    if len(sheet_names) > MAX_SHEETS:
        sections.append(f"...（共 {len(sheet_names)} 个工作表，仅展示前 {MAX_SHEETS} 个）")
    text = "\n\n".join(sections).strip() or f"# {name}\n（空工作簿）"
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_MATERIAL:
        encoded = text[: MAX_MATERIAL // 4].encode("utf-8")
    return encoded


def import_files(templates, actor, tid, uploads):
    templates.require_designer(actor)
    templates.get(actor, tid)
    stored = []
    expanded = 0
    received = 0
    with templates.store.tx() as db:

        def keep(name, raw):
            nonlocal expanded
            if not raw:
                return
            path = source_path(name)
            store_name = str(path)
            payload = raw
            if path.suffix.lower() in SPREADSHEET_SUFFIXES:
                payload = _spreadsheet_to_text(store_name, raw)
                store_name = f"{store_name}.txt"
            expanded += len(payload)
            if expanded > MAX_IMPORT or len(stored) >= MAX_ENTRIES:
                raise ValueError("每次最多导入 256 份材料、16 MiB 文本")
            item = templates.store.put_material(db, tid, actor, store_name, payload)
            stored.append({k: v for k, v in item.items() if k != "text"})

        for name, raw in uploads:
            if not supported(name):
                continue
            received += len(raw)
            if received > MAX_IMPORT:
                raise ValueError("导入的材料超过 16 MiB")
            if source_path(name).suffix.lower() != ".zip":
                keep(name, raw)
                continue
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
                    for entry in bundle.infolist():
                        if (
                            entry.is_dir()
                            or not supported(entry.filename)
                            or entry.filename.lower().endswith(".zip")
                        ):
                            continue
                        limit = MAX_IMPORT if source_path(entry.filename).suffix.lower() in SPREADSHEET_SUFFIXES else MAX_MATERIAL
                        if entry.file_size > limit or expanded + entry.file_size > MAX_IMPORT:
                            raise ValueError("解包后的材料过大")
                        keep(str(source_path(name).with_suffix("") / entry.filename), bundle.read(entry))
            except zipfile.BadZipFile as exc:
                raise ValueError("ZIP 无法读取") from exc
    return stored
