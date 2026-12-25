"""Objective file declarations; content and format choices belong to the author."""
import re
from pathlib import PurePosixPath

ANY_FILE = "any_file"
ANY_FILE_LABEL = "任意 1 份真实原件"


def alternatives(pattern):
    return tuple(part.strip() for part in pattern.split("|"))


def is_any_file(pattern):
    return isinstance(pattern, str) and pattern.strip().lower() == ANY_FILE


def describe_files(patterns):
    return "、".join(
        ANY_FILE_LABEL if is_any_file(p) else " 或 ".join(alternatives(p))
        for p in patterns
    )


def valid_declaration(value):
    if not isinstance(value, str):
        return False
    parts = alternatives(value)
    if any(p.lower() == ANY_FILE for p in parts):
        return len(parts) == 1
    return all(_valid_part(p) for p in parts)


def _valid_part(value):
    if not isinstance(value, str):
        return False
    value = value.strip()
    if not value or value in {"*", "*.*", ".*", ".", ".."} or any(c in value for c in "/\\"):
        return False
    suffix = value[2:] if value.startswith("*.") else value[1:] if value.startswith(".") else value
    return bool(suffix.strip(".")) and not any(c in suffix for c in "*?[]{}<>")


def require_files(values, label, *, published=False):
    if published and isinstance(values, (list, tuple)):
        fixed = [re.sub(r"\{[^{}\/]+\}", "id", v) if isinstance(v, str) else v for v in values]
        if fixed != list(values) and all(valid_declaration(v) for v in fixed):
            return tuple(v.strip() for v in values)
    if isinstance(values, (list, tuple)) and any(isinstance(v, str) and re.search(r"[{}<>]", v) for v in values):
        raise ValueError("文件名声明不能包含 {...} 或 <...> 占位符，请使用固定文件名 precheck.json、格式后缀 *.json 或 any_file")
    if not isinstance(values, (list, tuple)) or not values or not all(valid_declaration(v) for v in values):
        raise ValueError(
            f"节点「{label}」必须指定至少一个合法文件名或文件格式后缀（或 any_file），如 report、report.json 或 *.md"
        )
    return tuple(ANY_FILE if is_any_file(v) else v.strip() for v in values)


def missing_files(expected, files):
    # Collision suffixes are storage names, not separately delivered originals.
    names = [PurePosixPath(str(f.get("original_filename") or f.get("filename") or "")).name.lower() for f in files]
    real_names = [
        PurePosixPath(str(f.get("filename") or "")).name.lower()
        for f in files
        if f.get("filename") and not f.get("generated_summary")
    ]

    def matches(part):
        pat = part.lower()
        if pat == ANY_FILE:
            return bool(real_names)
        if "{" in pat:  # Previously published declarations may contain a business ID.
            parts = re.split(r"\{[^{}\/]+\}", pat)
            pattern = "[^/]+".join(map(re.escape, parts))
            return any(re.fullmatch(pattern, name) for name in names)
        if pat.startswith("*.") or pat.startswith("."):
            suffix = pat[1:] if pat.startswith("*") else pat
            match = any(name.endswith(suffix) for name in names)
        elif PurePosixPath(pat).suffix:
            match = pat in names
        else:
            match = any(name == pat or PurePosixPath(name).stem == pat for name in names)
        return match

    return [p for p in expected if not any(matches(part) for part in alternatives(p))]


def sample_names(expected, slot):
    """A rehearsal needs one alternative per clause, never a file for every option."""
    candidates = dict.fromkeys(output_filename(p, slot) for clause in expected for p in alternatives(clause))
    covers = {name: set(expected) - set(missing_files(expected, [{"filename": name}])) for name in candidates}
    remaining = set(expected)
    samples = []
    while remaining:
        best = max(covers, key=lambda name: len(covers[name] & remaining))
        if not covers[best] & remaining:
            raise ValueError("无法为必交文件生成预演样本")
        samples.append(best)
        remaining -= covers[best]
    return samples


def output_filename(pattern, slot):
    pattern = alternatives(pattern)[0]
    if pattern.lower() == ANY_FILE:
        return f"{slot}.md"
    if pattern.startswith("*."):
        return slot + pattern[1:]
    if pattern.startswith("."):
        return slot + pattern
    return pattern if PurePosixPath(pattern).suffix else pattern + ".json"
