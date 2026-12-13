"""W3-1 AST architecture gate: 5-layer unidirectional package invariants, full-repo 0 cycles & shim patch parity."""
from __future__ import annotations

import ast
from collections import defaultdict
import importlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

FIVE_LAYERS: dict[str, int] = {
    'core': 1,
    'persistence': 2,
    'cad_core': 3,
    'services': 4,
    'web_api': 5,
}

# Frozen or pure leaf packages allowed strictly below specific layers
EXTERNAL_INTERNAL_RANKS: dict[str, float] = {
    'plant_problem': 0.0,
    'delivery_input': 0.0,
    'skills': 2.5,  # pure CAD geometry leaf scripts loaded by cad_core.bridge (L3)
    'plant_validation': 3.5,
    'solvers': 3.5,
}

EXCLUDED_TOP_DIRS = frozenset({
    '.git',
    '.venv',
    '.cache',
    '__pycache__',
    'checks',
    'runtime',
    '.runtime',
    'data',
    'outputs',
    'projects',
    'releases',
    'research',
    'docs',
    'ui',
    '系统输入',
})


def _module_name_for_path(path: Path) -> str:
    rel = path.relative_to(ROOT)
    parts = list(rel.with_suffix('').parts)
    if parts[-1] == '__init__':
        parts = parts[:-1]
    return '.'.join(parts)


def _discover_repo_modules() -> dict[str, Path]:
    modules: dict[str, Path] = {}
    for py in sorted(ROOT.rglob('*.py')):
        rel_parts = py.relative_to(ROOT).parts
        if any(part in EXCLUDED_TOP_DIRS or part == '__pycache__' for part in rel_parts):
            continue
        mod_name = _module_name_for_path(py)
        if mod_name:
            modules[mod_name] = py
    # Also include every git-tracked .py file (including tracked diagnostic scripts under checks/)
    try:
        tracked = subprocess.check_output(
            ['git', 'ls-files', '*.py'], cwd=str(ROOT), text=True, encoding='utf-8'
        ).splitlines()
        for rel in tracked:
            py = ROOT / rel.strip()
            if py.is_file():
                mod_name = _module_name_for_path(py)
                if mod_name:
                    modules[mod_name] = py
    except (OSError, subprocess.SubprocessError):
        pass
    return modules


def _build_stem_map(modules: dict[str, Path]) -> dict[str, list[str]]:
    stems: dict[str, list[str]] = defaultdict(list)
    for mod, path in modules.items():
        if path.name != '__init__.py':
            stems[path.stem].append(mod)
    return stems


def _resolve_import_targets(
    src_mod: str,
    src_path: Path,
    tree: ast.AST,
    known_modules: set[str],
    stems: dict[str, list[str]],
) -> list[tuple[str, int]]:
    is_pkg_init = src_path.name == '__init__.py'
    src_parts = src_mod.split('.')
    base_parts = src_parts if is_pkg_init else src_parts[:-1]
    edges: list[tuple[str, int]] = []

    def add_candidate(cand: str, lineno: int) -> bool:
        if not cand or cand == src_mod:
            return False
        candidates = [cand]
        if base_parts:
            sibling = '.'.join([*base_parts, cand])
            if sibling in known_modules:
                candidates.append(sibling)
        if cand not in known_modules and '.' not in cand and len(stems.get(cand, ())) == 1:
            candidates.append(stems[cand][0])
        matched = False
        for item in candidates:
            bits = item.split('.')
            for k in range(len(bits), 0, -1):
                prefix = '.'.join(bits[:k])
                if prefix in known_modules and prefix != src_mod:
                    edges.append((prefix, lineno))
                    matched = True
                    break
        return matched

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_candidate(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                up = node.level - 1
                prefix = base_parts[: max(0, len(base_parts) - up)]
                mod_base = '.'.join(prefix + ([node.module] if node.module else []))
            else:
                mod_base = node.module or ''
            matched_sub = False
            for alias in node.names:
                if alias.name == '*':
                    continue
                sub = f'{mod_base}.{alias.name}' if mod_base else alias.name
                if add_candidate(sub, node.lineno):
                    matched_sub = True
            if mod_base and not matched_sub:
                add_candidate(mod_base, node.lineno)
    return edges


def _tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    cycles: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)

        for w in sorted(graph.get(v, ())):
            if w not in graph:
                continue
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1 or (len(comp) == 1 and v in graph.get(v, ())):
                cycles.append(sorted(comp))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return cycles


class ArchitectureTests(unittest.TestCase):
    def test_five_layer_packages_exist_and_full_repo_scanned(self):
        for pkg in FIVE_LAYERS:
            pkg_init = ROOT / pkg / '__init__.py'
            self.assertTrue(pkg_init.is_file(), f'缺少五层架构包：{pkg}/__init__.py')
            py_files = [p for p in (ROOT / pkg).glob('*.py') if p.name != '__init__.py']
            self.assertGreater(len(py_files), 0, f'包 {pkg}/ 不能为空壳')
        modules = _discover_repo_modules()
        self.assertIn('tools.check_runtime', modules)
        self.assertIn('tools.import_map_draft', modules)
        self.assertTrue(any(m.startswith('skills.') for m in modules))
        if (ROOT / 'checks').is_dir():
            self.assertTrue(any(m.startswith('checks.') for m in modules))
        self.assertGreaterEqual(len(modules), 220)

    def test_unidirectional_layer_imports_and_no_shim_or_tools_backimports(self):
        modules = _discover_repo_modules()
        known = set(modules)
        stems = _build_stem_map(modules)
        violations: list[str] = []

        for mod, path in sorted(modules.items()):
            top_pkg = mod.split('.', 1)[0]
            if top_pkg in FIVE_LAYERS:
                src_rank = float(FIVE_LAYERS[top_pkg])
                tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
                for target_mod, lineno in _resolve_import_targets(mod, path, tree, known, stems):
                    target_top = target_mod.split('.', 1)[0]
                    if target_top in FIVE_LAYERS:
                        dst_rank = float(FIVE_LAYERS[target_top])
                        if dst_rank > src_rank:
                            violations.append(
                                f'{mod}:{lineno} 违反五层单向依赖（{top_pkg}[L{int(src_rank)}] -> {target_mod}[L{int(dst_rank)}]）'
                            )
                    elif target_top in EXTERNAL_INTERNAL_RANKS:
                        dst_rank = EXTERNAL_INTERNAL_RANKS[target_top]
                        if dst_rank > src_rank:
                            violations.append(
                                f'{mod}:{lineno} 违反内核层级约束（{top_pkg}[L{src_rank}] -> {target_mod}[L{dst_rank}]）'
                            )
                    else:
                        violations.append(
                            f'{mod}:{lineno} 五层包禁止依赖上层脚本、测试或根目录兼容薄壳模块 `{target_mod}`'
                        )
            elif top_pkg == 'skills':
                # CAD skill scripts loaded by cad_core.bridge must stay pure leaf scripts
                tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
                for target_mod, lineno in _resolve_import_targets(mod, path, tree, known, stems):
                    if target_mod.split('.', 1)[0] != 'skills':
                        violations.append(
                            f'{mod}:{lineno} 技能叶子脚本禁止反向依赖主仓模块 `{target_mod}`'
                        )
        self.assertEqual(violations, [], '发现单向分层违规：\n' + '\n'.join(violations))

    def test_zero_circular_dependencies_across_packages_and_full_repo(self):
        modules = _discover_repo_modules()
        known = set(modules)
        stems = _build_stem_map(modules)
        pkg_graph: dict[str, set[str]] = {}
        full_graph: dict[str, set[str]] = {}

        for mod, path in sorted(modules.items()):
            tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
            targets = {t for t, _ in _resolve_import_targets(mod, path, tree, known, stems)}
            full_graph[mod] = targets
            if mod.split('.', 1)[0] in FIVE_LAYERS:
                pkg_graph[mod] = {t for t in targets if t.split('.', 1)[0] in FIVE_LAYERS}

        pkg_cycles = _tarjan_sccs(pkg_graph)
        self.assertEqual(pkg_cycles, [], f'五层架构包内存在循环依赖：{pkg_cycles}')
        full_cycles = _tarjan_sccs(full_graph)
        self.assertEqual(full_cycles, [], f'全仓库模块存在循环依赖：{full_cycles}')

    def test_god_modules_split_below_threshold(self):
        for shim_name in ('delivery_api.py', 'cad_raw_overlay.py', 'app.py', 'local_data.py'):
            lines = (ROOT / shim_name).read_text(encoding='utf-8-sig').splitlines()
            self.assertLessEqual(len(lines), 60, f'根目录兼容薄壳 {shim_name} 行数过多：{len(lines)}')
        for pkg in FIVE_LAYERS:
            for py in sorted((ROOT / pkg).glob('*.py')):
                lines = py.read_text(encoding='utf-8-sig').splitlines()
                self.assertLessEqual(
                    len(lines), 1600, f'模块 {py.relative_to(ROOT)} 超过单文件复杂度上限（{len(lines)} 行）'
                )

    def test_legacy_shim_patch_and_alias_compatibility(self):
        for shim, target in (
            ('app', 'web_api.app_server'),
            ('local_data', 'persistence.local_store'),
            ('grid_routing', 'core.grid_routing'),
            ('cad_workbench', 'services.cad_workbench_service'),
            ('delivery_api', 'web_api.delivery_routes'),
            ('cad_raw_overlay', 'cad_core.overlay_board'),
        ):
            mod_a = importlib.import_module(shim)
            mod_b = importlib.import_module(target)
            self.assertIs(mod_a, mod_b, f'{shim} 必须与 {target} 共享同一模块实例')

        import delivery_api
        import local_data

        with tempfile.TemporaryDirectory(prefix='arch_shim_test_') as tmp:
            tmp_root = Path(tmp)
            sample = tmp_root / 'sample.xlsx'
            sample.write_bytes(b'0123456789')
            with patch.dict(os.environ, {'LOGISTICS_DATA_DIR': str(tmp_root / 'data')}):
                store = local_data.LocalStore(tmp_root, tmp_root / 'data')
                try:
                    with patch('local_data.now', return_value='2099-01-01T00:00:00+08:00'):
                        store.put_document('delivery_drafts', 'probe', {'ok': True})
                        meta = store.document_entries('delivery_drafts')[0]
                        self.assertEqual(meta['created_at'], '2099-01-01T00:00:00+08:00')
                finally:
                    store.close_all()

                ws = delivery_api.DeliveryWorkspace(tmp_root)
                try:
                    with patch('delivery_api.MAX_SOURCE_BYTES', 5):
                        with self.assertRaises(delivery_api.DeliveryApiError) as ctx:
                            ws._resolve_source_path(str(sample), 'plan_path', ('.xlsx',))
                        self.assertEqual(ctx.exception.code, 'SOURCE_TOO_LARGE')
                    with patch('delivery_api.MAX_DRAFT_CHARS', 5):
                        with self.assertRaises(delivery_api.DeliveryApiError) as ctx2:
                            ws.save_draft({'draft_name': 'oversize_probe', 'state': {'hello': 'world'}})
                        self.assertEqual(ctx2.exception.code, 'DRAFT_TOO_LARGE')
                finally:
                    if ws._local_store is not None:
                        ws._local_store.close_all()


if __name__ == '__main__':
    unittest.main()
