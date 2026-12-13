"""Apply evidence-backed Agent additions to a specific script-generated map."""
from copy import deepcopy
import re

from core.domain_model import TERRAINS
from core.storage_codec import encode, load_project


def passable_components(project):
    unseen = {(c['col'], c['row']) for c in project['layout']['cells']
              if c['terrain_id'] in ('T_AISLE', 'T_GROUND')}
    sizes = []
    while unseen:
        stack = [unseen.pop()]
        count = 0
        while stack:
            col, row = stack.pop()
            count += 1
            for neighbor in ((col-1,row), (col+1,row), (col,row-1), (col,row+1)):
                if neighbor in unseen:
                    unseen.remove(neighbor)
                    stack.append(neighbor)
        sizes.append(count)
    return dict(count=len(sizes), sizes=sorted(sizes, reverse=True))


def apply_repair_plan(project, plan, input_sha256):
    """This trial adds cells to outside terrain; it never erases walls or pits."""
    project = load_project(encode(project))
    if plan.get('format') != 'CadAgentRepairPlan' or plan.get('version') != '0.1':
        raise ValueError('只支持 CadAgentRepairPlan 0.1')
    if not re.fullmatch('[0-9a-f]{64}', input_sha256) or plan.get('input_sha256') != input_sha256:
        raise ValueError('Agent 修复计划与当前输入文件哈希不一致，请重新审查当前版本')
    repairs = plan.get('repairs')
    if not isinstance(repairs, list) or not repairs:
        raise ValueError('修复计划没有 repairs；未确定项应保留在 unresolved，不能伪造修复')
    result = deepcopy(project)
    layout = result['layout']
    before = {(c['col'], c['row']): deepcopy(c) for c in layout['cells']}
    cells = deepcopy(before)
    ids, changed, records = set(), set(), []
    allowed = {t['id'] for t in TERRAINS} - {'T_OUTSIDE'}
    for repair in repairs:
        identifier = repair.get('id')
        if not isinstance(identifier, str) or not identifier.strip() or identifier in ids:
            raise ValueError('修复项 id 为空或重复')
        ids.add(identifier)
        refs, basis = repair.get('source_refs'), repair.get('basis')
        if not isinstance(refs, list) or not refs or not all(isinstance(r, str) and r.strip() for r in refs):
            raise ValueError(identifier + ': 缺少非空 source_refs 来源定位')
        if not isinstance(basis, str) or not basis.strip():
            raise ValueError(identifier + ': 缺少修复判断依据 basis')
        if repair.get('classification') != 'inferred_from_drawing':
            raise ValueError(identifier + ': 本试验的 Agent 补充需标明 inferred_from_drawing')
        terrain = repair.get('terrain_id')
        if terrain not in allowed or repair.get('expected_terrain_id') != 'T_OUTSIDE':
            raise ValueError(identifier + ': 本轮只允许在场外格补充系统地形，不覆盖既有墙、坑或已铺地形')
        patches = repair.get('cells')
        if not isinstance(patches, list) or not patches:
            raise ValueError(identifier + ': cells 必须为非空数组')
        own = []
        for cell in patches:
            col, row = cell.get('col'), cell.get('row')
            if type(col) is not int or type(row) is not int or not (0 <= col < layout['grid']['columns'] and 0 <= row < layout['grid']['rows']):
                raise ValueError(identifier + ': 格子坐标越界或不是整数')
            key = (col, row)
            if key in changed:
                raise ValueError(identifier + ': 同一格在计划中重复修改')
            if before.get(key, {}).get('terrain_id', 'T_OUTSIDE') != 'T_OUTSIDE':
                raise ValueError(identifier + f': ({col},{row}) 已有地形，不能作为空白格补入')
            changed.add(key)
            cells[key] = dict(col=col, row=row, terrain_id=terrain, zone_id=None)
            own.append(dict(col=col, row=row, before='T_OUTSIDE', after=terrain))
        records.append(dict(id=identifier, source_refs=deepcopy(refs), basis=basis,
                            classification='inferred_from_drawing', changes=own))
    layout['cells'] = [value for _, value in sorted(cells.items(), key=lambda p: (p[0][1], p[0][0]))]
    layout['revision'] += 1
    report = dict(format='CadAgentRepairReport', version='0.1', input_sha256=input_sha256,
                  status='agent_repaired_pending_user_review', changed_cell_count=len(changed),
                  before_cell_count=len(before), after_cell_count=len(cells), repairs=records,
                  before_components=passable_components(project), after_components=passable_components(result),
                  unresolved=deepcopy(plan.get('unresolved', [])), transport_approved=False,
                  existing_cells_unchanged=all(cells[k] == v for k, v in before.items()))
    layout.setdefault('extensions', {})['cad_agent_repair'] = deepcopy(report)
    return load_project(encode(result)), report
