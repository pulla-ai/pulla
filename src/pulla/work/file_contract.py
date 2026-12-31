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


def _file_info(f):
    raw_name = str(f.get("original_filename") or f.get("filename") or "")
    name = PurePosixPath(raw_name).name.lower() if raw_name else ""
    fn = str(f.get("filename") or "").strip()
    is_real = bool(fn) and not f.get("generated_summary")
    return name, is_real


def _part_matches_file(part: str, name: str, is_real: bool) -> bool:
    pat = part.lower()
    if pat == ANY_FILE:
        return is_real
    if not name:
        return False
    if "{" in pat:  # Previously published declarations may contain a business ID.
        parts = re.split(r"\{[^{}\/]+\}", pat)
        pattern = "[^/]+".join(map(re.escape, parts))
        return bool(re.fullmatch(pattern, name))
    if pat.startswith("*.") or pat.startswith("."):
        suffix = pat[1:] if pat.startswith("*") else pat
        return name.endswith(suffix)
    if PurePosixPath(pat).suffix:
        return name == pat
    return name == pat or PurePosixPath(name).stem == pat


def _part_specificity(part: str) -> int:
    pat = part.strip().lower()
    if pat == ANY_FILE:
        return 4
    if pat.startswith("*.") or pat.startswith("."):
        return 3
    if "{" in pat:
        return 2
    if PurePosixPath(pat).suffix:
        return 0
    return 1


def _clause_specificity(clause: str) -> int:
    return min((_part_specificity(p) for p in alternatives(clause)), default=4)


def missing_files(expected, files):
    # Strict 1-to-1 bipartite matching: each independent file can satisfy at most one
    # expected slot, prioritizing more specific declarations before wildcards / any_file.
    # Collision suffixes are storage names, not separately delivered originals.
    expected = list(expected or ())
    if not expected:
        return []
    file_infos = [_file_info(f) for f in (files or ())]
    adj = [
        [
            fi
            for fi, (name, is_real) in enumerate(file_infos)
            if any(_part_matches_file(part, name, is_real) for part in alternatives(clause))
        ]
        for clause in expected
    ]
    order = sorted(range(len(expected)), key=lambda i: (_clause_specificity(expected[i]), i))
    matched_file: dict[int, int] = {}
    matched_clause: set[int] = set()

    def _augment(ci: int, seen: set[int]) -> bool:
        for fi in adj[ci]:
            if fi in seen:
                continue
            seen.add(fi)
            prev = matched_file.get(fi)
            if prev is None or _augment(prev, seen):
                matched_file[fi] = ci
                return True
        return False

    for ci in order:
        if _augment(ci, set()):
            matched_clause.add(ci)

    return [expected[i] for i in range(len(expected)) if i not in matched_clause]


def overlapping_file_declarations(expected) -> list[tuple[str, str]]:
    """Detect pairs of expected_files clauses in the same slot where a single file matches both."""
    clauses = list(expected or ())
    overlaps: list[tuple[str, str]] = []
    if len(clauses) < 2:
        return overlaps
    samples = [
        [
            re.sub(r"\{[^{}\/]+\}", "sample", output_filename(part, f"sample_{i}"))
            for part in alternatives(clause)
        ]
        for i, clause in enumerate(clauses)
    ]
    for i in range(len(clauses)):
        for j in range(i + 1, len(clauses)):
            probe_names = samples[i] + samples[j]
            if any(
                any(_part_matches_file(p1, probe.lower(), True) for p1 in alternatives(clauses[i]))
                and any(_part_matches_file(p2, probe.lower(), True) for p2 in alternatives(clauses[j]))
                for probe in probe_names
            ):
                overlaps.append((clauses[i], clauses[j]))
    return overlaps


def _disambiguate_flexible_sample(alt: str, slot: str, used_lower: set[str]) -> str | None:
    pat = alt.strip().lower()
    if pat == ANY_FILE:
        base = f"{slot}.md"
        if base.lower() not in used_lower:
            return base
        n = 2
        while True:
            cand = f"{slot}-{n}.md"
            if cand.lower() not in used_lower:
                return cand
            n += 1
    if "{" in pat:
        n = 1
        while True:
            token = "sample" if n == 1 else f"sample{n}"
            cand = re.sub(r"\{[^{}\/]+\}", token, alt.strip())
            if cand.lower() not in used_lower:
                return cand
            n += 1
    if pat.startswith("*.") or pat.startswith("."):
        ext = pat[1:] if pat.startswith("*") else pat
        base = slot + ext
        if base.lower() not in used_lower:
            return base
        n = 2
        while True:
            cand = f"{slot}-{n}{ext}"
            if cand.lower() not in used_lower:
                return cand
            n += 1
    if not PurePosixPath(pat).suffix:
        stem = alt.strip()
        for ext in (".json", ".md", ".txt", ".csv", ".pdf", ".xml", ".xlsx"):
            cand = stem + ext
            if cand.lower() not in used_lower:
                return cand
        return None
    return None


def sample_names(expected, slot):
    """A rehearsal needs one distinct file per clause, respecting strict 1-to-1 matching
    regardless of clause ordering."""
    clauses = list(expected or ())
    if not clauses:
        return []
    # 1. Assign all purely rigid exact-filename clauses first using bipartite matching
    #    (ordered by fewest alternatives first) so order never breaks valid combinations
    #    such as ["a.csv|b.csv", "a.csv"].
    rigid_indices = [
        i for i, c in enumerate(clauses)
        if all(_part_specificity(p) == 0 for p in alternatives(c))
    ]
    rigid_order = sorted(rigid_indices, key=lambda i: (len(alternatives(clauses[i])), i))
    rigid_cands: dict[int, list[str]] = {}
    for idx in rigid_order:
        seen_c: set[str] = set()
        opts: list[str] = []
        for alt in alternatives(clauses[idx]):
            cand = output_filename(alt, slot)
            key = cand.lower()
            if key not in seen_c:
                seen_c.add(key)
                opts.append(cand)
        rigid_cands[idx] = opts

    matched_cand: dict[str, int] = {}
    assigned: dict[int, str] = {}

    def _augment_rigid(ci: int, seen: set[str]) -> bool:
        for cand in rigid_cands[ci]:
            key = cand.lower()
            if key in seen:
                continue
            seen.add(key)
            prev = matched_cand.get(key)
            if prev is None or _augment_rigid(prev, seen):
                matched_cand[key] = ci
                assigned[ci] = cand
                return True
        return False

    for idx in rigid_order:
        if not _augment_rigid(idx, set()):
            raise ValueError(
                f"必交文件声明存在无法同时满足的重复精确文件名（{clauses[idx]}），请修改为不同的文件名"
            )

    used_lower: set[str] = {cand.lower() for cand in assigned.values()}

    # 2. Assign remaining (flexible or mixed) clauses in specificity order.
    flex_indices = [i for i in range(len(clauses)) if i not in assigned]
    flex_order = sorted(
        flex_indices,
        key=lambda i: (_clause_specificity(clauses[i]), len(alternatives(clauses[i])), i),
    )
    for idx in flex_order:
        clause = clauses[idx]
        alts = alternatives(clause)
        picked = ""
        # Try any unused alternative directly first.
        for alt in alts:
            cand = re.sub(r"\{[^{}\/]+\}", "sample", output_filename(alt, slot))
            if cand.lower() not in used_lower:
                picked = cand
                break
        # Otherwise disambiguate using a flexible alternative (never mutating a rigid exact filename).
        if not picked:
            for alt in alts:
                if _part_specificity(alt) > 0:
                    cand = _disambiguate_flexible_sample(alt, slot, used_lower)
                    if cand:
                        picked = cand
                        break
        if not picked:
            raise ValueError(
                f"必交文件声明存在无法同时满足的重复文件名（{clause}），请修改为不同的文件名"
            )
        assigned[idx] = picked
        used_lower.add(picked.lower())

    return [assigned[i] for i in range(len(clauses))]


def output_filename(pattern, slot):
    pattern = alternatives(pattern)[0]
    if pattern.lower() == ANY_FILE:
        return f"{slot}.md"
    if pattern.startswith("*."):
        return slot + pattern[1:]
    if pattern.startswith("."):
        return slot + pattern
    return pattern if PurePosixPath(pattern).suffix else pattern + ".json"
