"""Drawing-surface capabilities: what the editable board itself supports.

绘图能力此前只散落在 `ui/app.js` 与使用说明里，聚合端点只能手写转述，
因此没有权威来源可核对。这个模块把它收成唯一来源：`capabilities()` 给出
能力值，`limitations[]` 给出**带依据字段**的限制清单。

约定（与 GPT 互检时确定）：
- `limitations[]` 每项含稳定 `id`、`item`、`reason`、`evidence`；
- `evidence` 必须指向该限制的权威来源（模块字段或文档路径），便于校验层核对，
  不允许只写一句没有出处的说明；
- 本模块只描述「声明」，不冒充 CAD/PDF 环境实测或功能验收。
"""
from core.grid_routing import VERSION

# 文档依据路径：把这些限制写清楚的地方。
_DOC = 'docs/sprints/S5/收尾功能证据索引-20261110.md'
_USAGE = '使用与验收说明.md'


def limitations():
    return [
        dict(id='drawing.photo_import', item='照片/栅格图转绘图',
             reason='只提供 DWG/DXF 取数、图层映射、标准图形与画板导入链路，没有栅格识别',
             evidence=_USAGE + '#当前适用范围'),
        dict(id='drawing.cad_linetype', item='CAD 虚/实线样式还原',
             reason='对照线转可编辑标记只按 1 米格取整，虚线与实线都绘制为实线',
             evidence=_DOC + '#二功能一cad-线转可编辑标注'),
        dict(id='drawing.generic_import', item='通用节点/任意图纸导入',
             reason='受控场景受 101 节点上限与专用适配 profile 约束，不是通用厂房导入器',
             evidence='skills/warehouse-map-import/references/cad-mapping.md'),
    ]


def capabilities():
    return dict(
        version=VERSION,
        surface='drawing',
        implemented=True,
        editable_board=True,
        map_marks=True,
        promote_drawing_geometry=True,
        structured_import='DWG/DXF 取数 → 图层映射 → StandardDrawing → MapDraft → 画板',
        raster_or_photo_import=False,
        capabilities_endpoint='/api/drawing/capabilities',
        limitations=limitations(),
    )
