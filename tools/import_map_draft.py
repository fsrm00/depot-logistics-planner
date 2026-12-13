"""MapDraft v0.1 -> 新建系统项目（Editor/storage 0.2.0），并回读验证。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad_core.map_draft_codec import (  # noqa: E402
    BLOCKED_KINDS,
    COLOR_RE,
    DRAFT_VERSION,
    TERRAIN_IDS,
    TERRAIN_KIND,
    TERRAIN_NAME,
    DraftError,
    build_project,
    cells_of,
    check_overlap,
    fail,
    load_draft,
    require_int,
    require_rects,
    require_text,
    validate_draft,
)


def load_storage(repo_root):
    resolved = Path(repo_root).resolve()
    if resolved == ROOT:
        import core.storage_codec as storage_mod
        from core.domain_model import new_project as domain_new_project
        return storage_mod, domain_new_project
    root = str(resolved)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import storage  # noqa: WPS433
        from domain import new_project
    except Exception as error:  # noqa: BLE001
        fail(
            'REPO_ROOT_INVALID',
            '无法从 --repo-root 导入 storage/domain（需指向含 storage/ 的仓库根）',
            repo_root=root,
            error=str(error),
        )
    return storage, new_project


def verify_readback(storage, project, checked, output):
    data = Path(output).read_bytes()
    reread = storage.load_project(data)
    problems = []
    if reread.get('project_id') != project['project_id']:
        problems.append('project_id 不一致')
    layout = reread['layout']
    if layout['grid']['columns'] != checked['grid']['columns'] or layout['grid']['rows'] != checked['grid']['rows']:
        problems.append('grid 尺寸不一致')
    cell_map = {(c['col'], c['row']): c for c in layout['cells']}
    expected_cells = dict(checked['terrain_cells'])
    for cell, _zone_id in checked['zone_cells'].items():
        expected_cells.setdefault(cell, 'T_OUTSIDE')
    for cell, terrain_id in expected_cells.items():
        actual = cell_map.get(cell)
        if actual is None:
            problems.append('回读缺少格子 %s' % (cell,))
            continue
        if actual['terrain_id'] != terrain_id:
            problems.append('格子 %s 地形回读不一致' % (cell,))
        if actual.get('zone_id') != checked['zone_cells'].get(cell):
            problems.append('格子 %s 分区回读不一致' % (cell,))
    if {z['id'] for z in layout['zones']} != set(checked['zones']):
        problems.append('分区集合不一致')
    if layout['annotations'] != checked['annotations']:
        problems.append('位置、接入格或来源不一致')
    ext = (layout.get('extensions') or {}).get('map_import') or {}
    if (ext.get('source') or {}).get('sha256') != checked['source']['sha256']:
        problems.append('extensions.map_import.source.sha256 不一致')
    if ext.get('cad') != project['layout']['extensions']['map_import'].get('cad'):
        problems.append('extensions.map_import.cad 不一致')
    if (layout.get('extensions') or {}).get('drawing_geometry') != project['layout']['extensions'].get(
        'drawing_geometry'
    ):
        problems.append('extensions.drawing_geometry 不一致')
    if problems:
        fail('READBACK_MISMATCH', '写后回读校验失败', problems=problems[:20], count=len(problems))
    return dict(
        valid=True,
        schema_version=reread['schema_version'],
        cells=len(layout['cells']),
        zones=len(layout['zones']),
        annotations=len(layout['annotations']),
        terrain_types=[t['id'] for t in layout['terrain_types']],
        has_map_import=bool(ext),
        bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def main():
    parser = argparse.ArgumentParser(description='MapDraft v0.1 -> 系统项目 JSON（Editor/storage 0.2.0）')
    parser.add_argument('--input', required=True, help='MapDraft JSON（UTF-8，可含 BOM）')
    parser.add_argument('--output', required=True, help='输出项目 JSON 路径（已存在则失败，不覆盖）')
    parser.add_argument('--cad-report', type=Path, help='同次 CAD 映射报告，含 MapDraft 内容哈希与格段溯源')
    parser.add_argument(
        '--repo-root',
        default=str(ROOT),
        help='含 storage/domain 的仓库根（默认本仓库；集成时应指向 S5 master 根）',
    )
    args = parser.parse_args()
    try:
        draft, raw = load_draft(args.input)
        checked = validate_draft(draft)
        output = Path(args.output)
        if output.exists():
            fail('OUTPUT_EXISTS', '输出文件已存在，拒绝覆盖（请换路径或先自行备份后删除）', path=str(output))
        storage, new_project = load_storage(args.repo_root)
        draft_hash = hashlib.sha256(raw).hexdigest()
        project = build_project(checked, new_project(checked['project_name'], **checked['grid']), draft_hash)
        if args.cad_report:
            report_bytes = args.cad_report.read_bytes()
            report = json.loads(report_bytes.decode('utf-8-sig'))
            if (
                report.get('version') != '0.1'
                or report.get('draft_sha256') != draft_hash
                or report.get('source') != checked['source']
                or any(issue.get('blocking') is not False for issue in report.get('issues', []))
                or not isinstance(report.get('feature_grid_spans'), dict)
            ):
                fail('CAD_REPORT_MISMATCH', 'CAD 映射报告与当前 MapDraft 不匹配')
            project['layout']['extensions']['map_import']['cad'] = dict(
                report_sha256=hashlib.sha256(report_bytes).hexdigest(),
                inventory_sha256=report['inventory_sha256'],
                mapping_sha256=report['mapping_sha256'],
                feature_grid_spans=report['feature_grid_spans'],
            )
            if 'standard_sha256' in report:
                standard_hash = report['standard_sha256']
                if not isinstance(standard_hash, str) or not re.fullmatch('[0-9a-f]{64}', standard_hash):
                    fail('CAD_REPORT_MISMATCH', 'CAD 报告中的 StandardDrawing 哈希无效')
                project['layout']['extensions']['map_import']['cad']['standard_sha256'] = standard_hash
            if report.get('merged_sources'):
                project['layout']['extensions']['map_import']['cad']['merged_sources'] = report['merged_sources']
            if 'drawing_geometry' in report:
                overlay = report['drawing_geometry']
                if (
                    not isinstance(overlay, dict)
                    or overlay.get('version') != '1'
                    or checked['terrain_cells']
                    or checked['zone_cells']
                    or checked['annotations']
                    or not any(issue.get('code') == 'DRAWING_PREVIEW' for issue in report['issues'])
                ):
                    fail('CAD_PREVIEW_MISMATCH', '参考底图报告与当前 MapDraft 不匹配')
                project['layout']['extensions']['drawing_geometry'] = overlay
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='.map-import-', dir=output.parent) as staging:
            staged = Path(staging) / 'project.json'
            storage.save_project(project, staged)
            readback = verify_readback(storage, project, checked, staged)
            try:
                data = staged.read_bytes()
                try:
                    with open(output, 'xb') as target:
                        target.write(data)
                        target.flush()
                        os.fsync(target.fileno())
                except BaseException:
                    try:
                        output.unlink()
                    except OSError:
                        pass
                    raise
            except FileExistsError:
                fail('OUTPUT_EXISTS', '输出文件已存在，拒绝覆盖', path=str(output))
        print(
            json.dumps(
                dict(
                    ok=True,
                    output=str(output.resolve()),
                    bytes=readback['bytes'],
                    project_id=project['project_id'],
                    name=project['name'],
                    grid=checked['grid'],
                    counts=checked['counts'],
                    cells_written=len(project['layout']['cells']),
                    unknowns=checked['unknowns'],
                    readback=readback,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except DraftError as error:
        print(error.report(), file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        issue = getattr(error, 'issue', None) or {}
        print('[%s] %s' % (issue.get('code', 'IMPORT_FAILED'), issue.get('message', str(error))), file=sys.stderr)
        return 1


__all__ = [
    'BLOCKED_KINDS',
    'COLOR_RE',
    'DRAFT_VERSION',
    'DraftError',
    'TERRAIN_IDS',
    'TERRAIN_KIND',
    'TERRAIN_NAME',
    'build_project',
    'cells_of',
    'check_overlap',
    'fail',
    'load_draft',
    'load_storage',
    'main',
    'require_int',
    'require_rects',
    'require_text',
    'validate_draft',
    'verify_readback',
]


if __name__ == '__main__':
    sys.exit(main())
