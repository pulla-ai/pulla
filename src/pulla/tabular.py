"""Read-only windows over actual worksheet rows, including streaming exports."""

TABLE_FIELDS = {
    "sheet": {"type": "integer", "description": "工作表序号，从 0 开始。返回 sheets、rows 和原表行号 row_numbers。"},
    "column": {"type": "integer", "description": "起始列偏移，从 0 开始。沿用 next_column 读取更多列。"},
    "column_limit": {"type": "integer", "description": "返回列数，最多 40。"},
    "row_limit": {"type": "integer", "description": "返回行数，最多 201。"},
    "find": {"type": "string", "description": "在所选表所有列查找包含此文字的行。沿用 next_offset 继续查。"},
}


def table_options(args):
    return {key: args[key] for key in TABLE_FIELDS if key in args}


def workbook_page(source, options):
    import openpyxl

    book = openpyxl.load_workbook(source, read_only=True, data_only=True)
    try:
        names = [sheet.title for sheet in book.worksheets]
        index = int(options.get("sheet") or 0)
        if not 0 <= index < len(names):
            raise ValueError("工作表不存在")
        sheet = book[names[index]]
        # Dimensions may be missing or wrong. Read an extra matching row and
        # use actual cell positions rather than trusting the XML dimension.
        sheet.reset_dimensions()
        start = max(0, int(options.get("offset") or 0))
        col = max(0, int(options.get("column") or 0))
        end = col + min(40, max(1, int(options.get("column_limit") or 40)))
        count = min(201, max(1, int(options.get("row_limit") or 201)))
        query = str(options.get("find") or "")
        needle = query.casefold()
        rows, numbers = [], []
        header_row = None
        next_offset = next_column = None
        for number, values in enumerate(sheet.iter_rows(values_only=True), 1):
            if number == 1:
                header_row = ["" if v is None else str(v) for v in values[col:end]]
                if len(values) > end:
                    next_column = end
            if number <= start or (needle and not any(needle in str(v).casefold() for v in values if v is not None)):
                continue
            if len(rows) == count:
                next_offset = number - 1
                break
            if len(values) > end:
                next_column = end
            rows.append(["" if v is None else str(v) for v in values[col:end]])
            numbers.append(number)
        width = max([len(header_row) if header_row is not None else 0, *map(len, rows)], default=0)
        for row in rows:
            row.extend([""] * (width - len(row)))
        if header_row is not None:
            header_row.extend([""] * (width - len(header_row)))
        return dict(kind="table", binary=False, text="", sheets=names, sheet=sheet.title,
                    header_row=header_row,
                    rows=rows, row_numbers=numbers, column=col, offset=start, find=query,
                    next_offset=next_offset, next_column=next_column, formula_cached_values=True,
                    truncated=bool(start or col or next_offset or next_column or needle))
    finally:
        book.close()
