"""Read only the documents a user explicitly uploaded to a builder session."""

import io
import zipfile
from pathlib import PurePosixPath

from pulla.templates.store import MAX_MATERIAL, TEXT_SUFFIXES

MAX_IMPORT = 16 * 1024**2
MAX_ENTRIES = 256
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
    ) and path.suffix.lower() in TEXT_SUFFIXES | {".zip"}


def import_files(templates, actor, tid, uploads):
    templates.require_admin(actor)
    stored = []
    expanded = 0
    received = 0
    with templates.store.tx() as db:

        def keep(name, raw):
            nonlocal expanded
            if not raw:
                return
            expanded += len(raw)
            if expanded > MAX_IMPORT or len(stored) >= MAX_ENTRIES:
                raise ValueError("每次最多导入 256 份材料、16 MiB 文本")
            item = templates.store.put_material(db, tid, actor, name, raw)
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
                        if entry.file_size > MAX_MATERIAL or expanded + entry.file_size > MAX_IMPORT:
                            raise ValueError("解包后的材料过大")
                        keep(str(source_path(name).with_suffix("") / entry.filename), bundle.read(entry))
            except zipfile.BadZipFile as exc:
                raise ValueError("ZIP 无法读取") from exc
    return stored
