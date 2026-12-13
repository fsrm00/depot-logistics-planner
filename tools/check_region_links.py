"""跨区连接交接校验器（只证拓扑，不证通行格）。

输入（v0.1）：
{
  "version": "0.1.0",
  "regions": [{"id": "...", "origin_col": 0, "origin_row": 0, "columns": 4, "rows": 4}],
  "links":   [{"id": "...", "status": "confirmed"|"pending",
               "a": {"region_id": "...", "col": 0, "row": 0},
               "b": {"region_id": "...", "col": 3, "row": 0}}]
}
语义：区域原点是同一全局整数 1m 格；link 端点是**区域局部格**（0<=col<columns, 0<=row<rows）；
      confirmed 两端换算到全局后必须四邻接（|dcol|+|drow|==1）；pending 只保留，不做邻接要求。
校验：唯一 ID、区域不重叠、引用存在、局部越界、跨区（两端不同区域）、状态合法、投影后邻接。
边界：本工具**只证明拓扑**（区域切片 + 端点邻接 + 引用/边界/状态），不核验通行格（禁止占用/可通行格
      由主控在网格/通行层核验）；不读写画板，不调求解器，不合并任何区域数据。

用法：
  python -X utf8 tools/check_region_links.py --input links.json [--output report.json [--force]]
退出码：0 无错误；1 有错误（错误清单写 stderr / 报告文件）。
"""
import argparse
import json
import sys
from pathlib import Path

INPUT_VERSION = '0.1.0'
STATUSES = ('confirmed', 'pending')
REGION_FIELDS = ('id', 'origin_col', 'origin_row', 'columns', 'rows')
LINK_FIELDS = ('id', 'status', 'a', 'b')
ENDPOINT_FIELDS = ('region_id', 'col', 'row')


class LinkError(Exception):
    def __init__(self, code, message, details=None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(message)


def require(ok, code, message, **details):
    if not ok:
        raise LinkError(code, message, details)


def load_json(path):
    raw = Path(path).read_bytes()
    try:
        text = raw.decode('utf-8-sig')          # 兼容 BOM
    except UnicodeDecodeError as error:
        require(False, 'INPUT_ENCODING', '输入不是 UTF-8（可含 BOM）文本', error=str(error))
    try:
        doc = json.loads(text, parse_constant=lambda v: (_ for _ in ()).throw(ValueError(v)))
    except ValueError as error:
        require(False, 'INPUT_JSON', '输入不是有效 JSON（拒绝 NaN/Infinity）', error=str(error))
    require(isinstance(doc, dict), 'INPUT_SCHEMA', '输入必须是 JSON 对象')
    return doc


def integer(value):
    return type(value) is int


def rect_of(region):
    """全局闭区间 [c0,r0,c1,r1]（零基，含端点）。"""
    return (region['origin_col'], region['origin_row'],
            region['origin_col'] + region['columns'] - 1, region['origin_row'] + region['rows'] - 1)


def overlap_rect(left, right):
    """两闭区间矩形的交（无交返回 None）。"""
    c0, r0 = max(left[0], right[0]), max(left[1], right[1])
    c1, r1 = min(left[2], right[2]), min(left[3], right[3])
    return None if c0 > c1 or r0 > r1 else (c0, r0, c1, r1)


def validate(doc):
    require(doc.get('version') == INPUT_VERSION, 'UNSUPPORTED_VERSION',
            '仅支持 version=%s' % INPUT_VERSION, version=doc.get('version'))
    extra_top = sorted(set(doc) - {'version', 'regions', 'links'})
    regions = doc.get('regions')
    require(isinstance(regions, list) and regions, 'REGIONS_MISSING', 'regions 必须是非空数组')
    links = doc.get('links')
    require('links' in doc, 'LINKS_MISSING', 'links 字段缺失（合同要求显式给出，可为空数组）')
    require(isinstance(links, list), 'LINKS_TYPE', 'links 必须是数组（false/null/对象都不接受）',
            value_type=type(links).__name__)

    warnings, errors = [], []
    region_by_id = {}
    rects = []
    for index, region in enumerate(regions):
        require(isinstance(region, dict), 'REGION_ITEM', 'regions[%d] 必须是对象' % index, index=index)
        missing = [f for f in REGION_FIELDS if f not in region]
        require(not missing, 'REGION_FIELDS', 'regions[%d] 缺少字段 %s' % (index, missing), index=index, missing=missing)
        region_id = region['id']
        require(isinstance(region_id, str) and region_id.strip(), 'REGION_ID', 'regions[%d].id 必须为非空文本' % index, index=index)
        require(region_id not in region_by_id, 'DUPLICATE_REGION_ID', '区域 id 重复：%s' % region_id, region_id=region_id)
        for field in ('origin_col', 'origin_row'):
            require(integer(region[field]), 'REGION_ORIGIN', 'regions[%d].%s 必须是整数（全局 1m 格，可负）' % (index, field),
                    index=index, field=field)
        for field in ('columns', 'rows'):
            require(integer(region[field]) and region[field] >= 1, 'REGION_SIZE',
                    'regions[%d].%s 必须是 >=1 的整数' % (index, field), index=index, field=field)
        extra = sorted(set(region) - set(REGION_FIELDS))
        if extra:
            warnings.append(dict(code='EXTRA_REGION_FIELD', region_id=region_id, fields=extra))
        region = dict(region, id=region_id)
        region_by_id[region_id] = region
        rects.append((region_id, rect_of(region), region))

    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            left, right = rects[i], rects[j]
            hit = overlap_rect(left[1], right[1])
            if hit is not None:
                errors.append(dict(code='REGION_OVERLAP', message='区域矩形重叠：%s 与 %s' % (left[0], right[0]),
                                   regions=[left[0], right[0]], overlap=list(hit)))

    link_by_id = {}
    confirmed_pairs = {}
    report_links = []
    if not links:
        warnings.append(dict(code='NO_LINKS', message='links 为空：本报告只证明区域切片合法，未证明任何跨区连接经拓扑检验'))
    for index, link in enumerate(links):
        require(isinstance(link, dict), 'LINK_ITEM', 'links[%d] 必须是对象' % index, index=index)
        missing = [f for f in LINK_FIELDS if f not in link]
        require(not missing, 'LINK_FIELDS', 'links[%d] 缺少字段 %s' % (index, missing), index=index, missing=missing)
        link_id = link['id']
        require(isinstance(link_id, str) and link_id.strip(), 'LINK_ID', 'links[%d].id 必须为非空文本' % index, index=index)
        require(link_id not in link_by_id, 'DUPLICATE_LINK_ID', '连接 id 重复：%s' % link_id, link_id=link_id)
        link_by_id[link_id] = link
        extra = sorted(set(link) - set(LINK_FIELDS))
        if extra:
            warnings.append(dict(code='EXTRA_LINK_FIELD', link_id=link_id, fields=extra))
        status = link['status']
        require(status in STATUSES, 'LINK_STATUS', 'links[%d].status 必须是 %s' % (index, '/'.join(STATUSES)),
                link_id=link_id, status=status)

        endpoints = {}
        for side in ('a', 'b'):
            endpoint = link[side]
            require(isinstance(endpoint, dict), 'LINK_ENDPOINT', 'links[%d].%s 必须是对象' % (index, side), link_id=link_id, side=side)
            missing = [f for f in ENDPOINT_FIELDS if f not in endpoint]
            require(not missing, 'LINK_ENDPOINT_FIELDS', 'links[%d].%s 缺少字段 %s' % (index, side, missing),
                    link_id=link_id, side=side, missing=missing)
            region_id = endpoint['region_id']
            require(isinstance(region_id, str) and region_id.strip(), 'LINK_ENDPOINT_REGION_ID',
                    'links[%d].%s.region_id 必须为非空文本（数组/数字/对象都会在查表前被拒）' % (index, side),
                    link_id=link_id, side=side, region_id_type=type(region_id).__name__)
            require(region_id in region_by_id, 'UNKNOWN_REGION', 'links[%d].%s 引用未知区域 %s' % (index, side, region_id),
                    link_id=link_id, side=side, region_id=region_id)
            region = region_by_id[region_id]
            for field in ('col', 'row'):
                require(integer(endpoint[field]), 'LINK_LOCAL_TYPE',
                        'links[%d].%s.%s 必须是整数（区域局部格）' % (index, side, field), link_id=link_id, side=side, field=field)
            local = (endpoint['col'], endpoint['row'])
            require(0 <= local[0] < region['columns'] and 0 <= local[1] < region['rows'], 'LINK_LOCAL_OUT_OF_BOUNDS',
                    'links[%d].%s 局部格 %s 越界（区域 %s 为 %dx%d）' % (index, side, local, region_id, region['columns'], region['rows']),
                    link_id=link_id, side=side, local=list(local), region_id=region_id,
                    region_size=[region['columns'], region['rows']])
            endpoints[side] = dict(region_id=region_id, local=list(local),
                                   global_cell=[region['origin_col'] + local[0], region['origin_row'] + local[1]])
        require(endpoints['a']['region_id'] != endpoints['b']['region_id'], 'SAME_REGION_LINK',
                'links[%d] 两端在同一区域 %s：跨区连接必须跨两个区域' % (index, endpoints['a']['region_id']),
                link_id=link_id, region_id=endpoints['a']['region_id'])
        ga, gb = endpoints['a']['global_cell'], endpoints['b']['global_cell']
        distance = abs(ga[0] - gb[0]) + abs(ga[1] - gb[1])
        adjacent = distance == 1
        entry = dict(id=link_id, status=status, a=endpoints['a'], b=endpoints['b'],
                     distance_cells=distance, four_adjacent=adjacent)
        report_links.append(entry)
        if status == 'confirmed':
            pair = tuple(sorted([tuple(ga), tuple(gb)]))       # 无序对：交换 a/b 视为同一对端点
            if pair in confirmed_pairs:
                errors.append(dict(code='DUPLICATE_CONFIRMED_ENDPOINTS',
                                   message='confirmed 连接 %s 与 %s 指向同一对全局端点（a/b 交换也算重复）' % (confirmed_pairs[pair], link_id),
                                   link_id=link_id, duplicate_of=confirmed_pairs[pair], endpoints=[list(ga), list(gb)]))
            else:
                confirmed_pairs[pair] = link_id
        if status == 'confirmed' and not adjacent:
            errors.append(dict(code='LINK_NOT_ADJACENT', message='confirmed 连接 %s 投影后不四邻接（distance_cells=%d）' % (link_id, distance),
                               link_id=link_id, a_global=list(ga), b_global=list(gb), distance_cells=distance))

    confirmed = [e for e in report_links if e['status'] == 'confirmed']
    pending = [e for e in report_links if e['status'] == 'pending']
    used_regions = {e['a']['region_id'] for e in confirmed} | {e['b']['region_id'] for e in confirmed}
    for region_id in sorted(set(region_by_id) - used_regions):
        warnings.append(dict(code='REGION_WITHOUT_CONFIRMED_LINK', region_id=region_id))
    if pending:
        warnings.append(dict(code='PENDING_RETAINED', count=len(pending)))
    if extra_top:
        warnings.append(dict(code='EXTRA_TOP_FIELD', fields=extra_top))

    report = dict(version=INPUT_VERSION, scope='topology_only',
                  passable_cells='not_checked_by_this_tool',
                  ok=not errors, errors=errors, warnings=warnings,
                  regions=[dict(id=r['id'], origin_col=r['origin_col'], origin_row=r['origin_row'],
                                columns=r['columns'], rows=r['rows'], global_rect=list(rects[i][1]))
                           for i, r in enumerate([item[2] for item in rects])],
                  links=report_links,
                  summary=dict(regions=len(regions), links=len(report_links), confirmed=len(confirmed),
                               pending=len(pending), confirmed_adjacent=sum(1 for e in confirmed if e['four_adjacent']),
                               errors=len(errors), warnings=len(warnings)))
    return report


def main():
    parser = argparse.ArgumentParser(description='跨区连接交接校验（只证拓扑）')
    parser.add_argument('--input', required=True, help='跨区连接 JSON（UTF-8，可含 BOM）')
    parser.add_argument('--output', help='可选：把报告写入该 JSON（已存在需 --force）')
    parser.add_argument('--force', action='store_true', help='覆盖已存在的 --output')
    args = parser.parse_args()
    try:
        report = validate(load_json(args.input))
        text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        if args.output:
            target = Path(args.output)
            if target.exists() and not args.force:
                require(False, 'OUTPUT_EXISTS', '报告文件已存在，拒绝覆盖（加 --force 或换路径）', path=str(target))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
        sys.stdout.write(text)
        return 0 if report['ok'] else 1
    except LinkError as error:
        print('[%s] %s' % (error.code, error.message), file=sys.stderr)
        if error.details:
            print(json.dumps(error.details, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
