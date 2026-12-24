"""Parse the Yidong protocol workbook used by the data view."""

from __future__ import annotations

from collections import OrderedDict
import json
import logging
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


def _read_sheet(path: Path, sheet_name: str) -> list[list[Any]]:
    suffix = path.suffix.lower()
    if suffix == '.xls':
        try:
            import xlrd
        except ImportError as exc:  # pragma: no cover - packaging guard
            raise TemplateError('缺少 xlrd 依赖，无法读取 .xls 文件。') from exc
        book = xlrd.open_workbook(str(path))
        sheet = next((item for item in book.sheets() if item.name.strip() == sheet_name), None)
        if sheet is None:
            raise TemplateError(f'模板缺少「{sheet_name}」工作表。')
        return [[sheet.cell_value(row, col) for col in range(sheet.ncols)] for row in range(sheet.nrows)]
    if suffix == '.xlsx':
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - packaging guard
            raise TemplateError('缺少 openpyxl 依赖，无法读取 .xlsx 文件。') from exc
        book = load_workbook(str(path), read_only=True, data_only=True)
        try:
            sheet = next((item for item in book.worksheets if item.title.strip() == sheet_name), None)
            if sheet is None:
                raise TemplateError(f'模板缺少「{sheet_name}」工作表。')
            return [list(row) for row in sheet.iter_rows(values_only=True)]
        finally:
            book.close()
    raise TemplateError('只支持 .xls 或 .xlsx 文件。')


def parse_parameters(path: Path) -> list[dict[str, Any]]:
    try:
        rows = _read_sheet(path, '配置参数')
    except TemplateError:
        return []
    header_row = None
    headers: list[str] = []
    for index, row in enumerate(rows[:20]):
        values = [_text(value) for value in row]
        if {'地址', '变量名称', '子索引'} <= set(values):
            header_row = index
            headers = values
            break
    if header_row is None:
        return []
    columns: dict[str, int] = {}
    for index, header in enumerate(headers):
        if header and header not in columns:
            columns[header] = index

    def cell(row: list[Any], name: str) -> Any:
        index = columns.get(name)
        return row[index] if index is not None and index < len(row) else None

    parameters = []
    segment = 0
    for row in rows[header_row + 1:]:
        name = _text(cell(row, '变量名称'))
        address = _number(cell(row, '地址'))
        if not name or address is None:
            continue
        sequence = _text(cell(row, '序号'))
        if not parameters or (sequence.isdigit() and int(sequence) == 0):
            segment += 1
        parameters.append({
            'segment': segment,
            'address': address,
            'name': name,
            'mainIndex': _text(cell(row, '主索引')),
            'page': _text(cell(row, '页面')),
            'sequence': sequence,
            'subIndex': _text(cell(row, '子索引')),
            'initial': _text(cell(row, '初始值')),
            'type': _text(cell(row, '数据类型')),
            'range': _text(cell(row, '取值范围')),
            'description': _text(cell(row, '含义说明')),
            'format': _number(cell(row, '显示格式')),
            'transport': _text(cell(row, '传输方式')),
            'period': _text(cell(row, '周期(单位:mS)')),
            'access': _text(cell(row, '读写属性')).upper(),
            'net': _text(cell(row, 'NET通道')),
            'selection': _text(cell(row, '参数选择')),
        })
    parameters.sort(key=lambda item: (float(item['address']) if str(item['address']).replace('.', '', 1).isdigit() else 10**12, item['address']))
    segment_order = {}
    for parameter in parameters:
        segment_order.setdefault(parameter['segment'], parameter['address'])
    remap = {segment: index for index, segment in enumerate(
        sorted(segment_order, key=lambda segment: (float(segment_order[segment]) if str(segment_order[segment]).replace('.', '', 1).isdigit() else 10**12, segment_order[segment])), 1)}
    for parameter in parameters:
        parameter['segment'] = remap[parameter['segment']]
    return parameters


def parse_alarms(path: Path) -> list[dict[str, Any]]:
    try:
        rows = _read_sheet(path, '故障告警信息')
    except TemplateError:
        return []
    header_row = None
    headers: list[str] = []
    for index, row in enumerate(rows[:20]):
        values = [_text(value) for value in row]
        if {'地址', 'bit', '变量名称', '子索引'} <= set(values):
            header_row = index
            headers = values
            break
    if header_row is None:
        return []
    columns: dict[str, int] = {}
    for index, header in enumerate(headers):
        if header and header not in columns:
            columns[header] = index

    current_address = ''
    current_word = ''
    alarms = []
    seen = set()
    for row in rows[header_row + 1:]:
        def value(name: str) -> Any:
            index = columns.get(name)
            return row[index] if index is not None and index < len(row) else None

        address = _text(value('地址')) or current_address
        if address:
            current_address = address
        word = _text(value('子索引')) or current_word
        if word:
            current_word = word
        name = _text(value('变量名称'))
        bit = _number(value('bit'))
        if not name or not address or bit is None or not word:
            continue
        try:
            address_number = int(float(address))
            word_number = int(float(word))
            bit_number = int(float(bit))
        except (TypeError, ValueError):
            continue
        if address_number not in (52, 53) or not 0 <= word_number <= 3 or not 0 <= bit_number <= 15:
            continue
        key = (address_number, word_number, bit_number)
        if key in seen:
            continue
        seen.add(key)
        alarms.append({
            'address': address_number,
            'word': word_number,
            'bit': bit_number,
            'name': name,
            'description': _text(value('含义说明')),
            'level': 'alarm' if address_number == 52 else 'fault',
            'label': '告警' if address_number == 52 else '故障',
        })
    alarms.sort(key=lambda item: (item['address'], item['word'], item['bit']))
    return alarms



def attach_english(data: dict[str, Any]) -> None:
    """Keep the original protocol fields intact for decoding and writes."""
    path = Path(__file__).resolve().parent / 'i18n' / 's3g_bcmu_v315_px.en.json'
    try:
        catalog = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        logging.warning("Unable to load %s, keeping original template labels", path)
        return

    def annotate(row, section, key):
        entry = catalog[section].get(key)
        if not entry or entry['zh'] != row['name']:
            return False
        row['nameEn'] = entry['en']
        description = row.get('description', '')
        if description != entry.get('descriptionKey', '') and description not in entry.get('descriptionAliases', ()):
            return False
        if description:
            row['descriptionEn'] = catalog['descriptions'][description]
        return True

    for page in data['pages']:
        page['nameEn'] = catalog['pages'].get(page['name'], page['name'])
    for main in data['mainIndices']:
        index = main['index']
        group = catalog['groups'].get(index)
        main['pageEn'] = catalog['pages'].get(main['page'], main['page'])
        if group and group['zh'] == main['category']:
            main['categoryEn'] = group['en']
        for field in main['fields']:
            key = f"{index}.{field['sub']}"
            if annotate(field, 'telemetry', key):
                if key in catalog['enums']:
                    field['enumEn'] = {str(int(code, 16) if code.startswith('0x') else int(code)): text
                                       for code, text in catalog['enums'][key].items()}
                if key in catalog['bitfields']:
                    field['bitsEn'] = catalog['bitfields'][key]
    for alarm in data['alarms']:
        annotate(alarm, 'alarms', f"{alarm['address']}.{alarm['word']}.{alarm['bit']}")
    for param in data['parameters']:
        annotate(param, 'parameters', f"{param['segment']}.{param['address']}")


def parse_template(path: Path) -> dict[str, Any]:
    rows = _read_sheet(path, '当前状态')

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
    alarms = parse_alarms(path)
    parameters = parse_parameters(path)
    data = {
        'sheet': '当前状态',
        'summary': {
            'mainIndexCount': len(main_indices),
            'fieldCount': sum(item['fieldCount'] for item in main_indices),
            'pageCount': len(pages),
            'readOnlyMainIndexCount': ro_main,
            'alarmCount': len(alarms),
            'parameterCount': len(parameters),
        },
        'pages': pages,
        'mainIndices': main_indices,
        'alarms': alarms,
        'parameters': parameters,
    }
    attach_english(data)
    return data
