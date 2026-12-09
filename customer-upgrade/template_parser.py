"""Parse the Yidong protocol workbook used by the data view."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any


class TemplateError(ValueError):
    pass


GROUP_COLUMNS = ('信息名称', '地址', '主索引', '控制显示', '导出sheet名', '设备类型')


def _text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _number(value: Any) -> int | float | str | None:
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)):
        return int(value) if isinstance(value, float) and value.is_integer() else value
    try:
        number = float(str(value).strip())
    except ValueError:
        return str(value).strip()
    return int(number) if number.is_integer() else number


def _read_xls(path: Path) -> list[list[Any]]:
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover - packaging guard
        raise TemplateError('缺少 xlrd 依赖，无法读取 .xls 文件。') from exc
    book = xlrd.open_workbook(str(path))
    sheet = next((item for item in book.sheets() if item.name.strip() == '当前状态'), None)
    if sheet is None:
        raise TemplateError('模板缺少「当前状态」工作表。')
    return [[sheet.cell_value(row, col) for col in range(sheet.ncols)] for row in range(sheet.nrows)]


def _read_xlsx(path: Path) -> list[list[Any]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - packaging guard
        raise TemplateError('缺少 openpyxl 依赖，无法读取 .xlsx 文件。') from exc
    book = load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet = next((item for item in book.worksheets if item.title.strip() == '当前状态'), None)
        if sheet is None:
            raise TemplateError('模板缺少「当前状态」工作表。')
        return [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        book.close()


def parse_template(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == '.xls':
        rows = _read_xls(path)
    elif suffix == '.xlsx':
        rows = _read_xlsx(path)
    else:
        raise TemplateError('只支持 .xls 或 .xlsx 文件。')

    header_row = None
    headers: list[str] = []
    for index, row in enumerate(rows[:20]):
        values = [_text(value) for value in row]
        if {'信息名称', '主索引', '变量名称'} <= set(values):
            header_row = index
            headers = values
            break
    if header_row is None:
        raise TemplateError('「当前状态」表头中找不到信息名称、主索引或变量名称。')

    columns: dict[str, int] = {}
    for index, header in enumerate(headers):
        if header and header not in columns:
            columns[header] = index

    required = {'信息名称', '地址', '主索引', '子索引', '变量名称', '数据类型', '读写属性', '导出sheet名'}
    missing = sorted(required - columns.keys())
    if missing:
        raise TemplateError('「当前状态」缺少列：' + '、'.join(missing))

    current: dict[str, str] = {name: '' for name in GROUP_COLUMNS}
    groups: OrderedDict[str, dict[str, Any]] = OrderedDict()
    page_order: list[str] = []

    for row in rows[header_row + 1:]:
        def value(name: str) -> Any:
            index = columns.get(name)
            return row[index] if index is not None and index < len(row) else None

        for name in GROUP_COLUMNS:
            item = _text(value(name))
            if item:
                current[name] = item

        variable = _text(value('变量名称'))
        if not variable:
            continue
        main = current['主索引']
        if not main:
            continue

        access = _text(value('读写属性')).upper()
        if access not in {'RO', 'RW'}:
            access = ''
        field = {
            'sub': _text(value('子索引')),
            'name': variable,
            'type': _text(value('数据类型')),
            'scale': _number(value('缩放')),
            'offset': _number(value('偏差')),
            'description': _text(value('含义说明')),
            'format': _number(value('显示格式')),
            'access': access,
            'parameter': _text(value('是否参数配置')),
            'active': _text(value('是否主动更新')),
        }
        group = groups.get(main)
        if group is None:
            group = {
                'index': main,
                'category': current['信息名称'] or '未分类',
                'page': current['导出sheet名'] or '未分类',
                'device': current['设备类型'] or '',
                'fields': [],
            }
            groups[main] = group
            if group['page'] not in page_order:
                page_order.append(group['page'])
        group['fields'].append(field)
        if current['信息名称']:
            group['category'] = current['信息名称']
        if current['设备类型']:
            group['device'] = current['设备类型']

    main_indices = []
    for group in groups.values():
        fields = group.pop('fields')
        accesses = {field['access'] for field in fields if field['access']}
        if accesses == {'RO'}:
            access = 'RO'
        elif accesses == {'RW'}:
            access = 'RW'
        elif accesses:
            access = 'MIXED'
        else:
            access = 'UNKNOWN'
        group['access'] = access
        group['readOnly'] = access != 'RW'
        group['fieldCount'] = len(fields)
        group['fields'] = fields
        main_indices.append(group)

    main_indices.sort(key=lambda item: (float(item['index']) if item['index'].replace('.', '', 1).isdigit() else 10**9, item['index']))
    pages = []
    for page in page_order:
        items = [item for item in main_indices if item['page'] == page]
        if items:
            pages.append({
                'name': page,
                'fieldCount': sum(item['fieldCount'] for item in items),
                'mainIndexCount': len(items),
                'mainIndices': [item['index'] for item in items],
            })
    ro_main = sum(1 for item in main_indices if item['readOnly'])
    return {
        'sheet': '当前状态',
        'summary': {
            'mainIndexCount': len(main_indices),
            'fieldCount': sum(item['fieldCount'] for item in main_indices),
            'pageCount': len(pages),
            'readOnlyMainIndexCount': ro_main,
        },
        'pages': pages,
        'mainIndices': main_indices,
    }
