# DWG 图层与标签中间层 0.1

按 **原图 → CadInventory + 经复核的 LayerMapping → StandardDrawing 0.1 → MapDraft 0.1 → 画板** 交接。LLM 根据图层、几何和局部图提出归类或合并建议。脚本按经复核的规则生成标准图形文件，逻辑合并保留每个源实体和原图层名。分类有未匹配或冲突时，查看逐实体报告后再调整规则。

## CadInventory

在独立目录复制原 DWG，记录原件 SHA-256，并核对副本在取数前后的哈希。用本机 AutoCAD Core Console 的 `/i` 打开副本、用 `/s` 执行 [cad_inventory.scr](../scripts/cad_inventory.scr)。脚本在副本同目录写 `cad-extract.txt`，目录应是本次运行新建的。先看是否正常退出且末行有 `END`，中文 Windows 的传统 CAD 输出可显式传入 `--encoding gb18030`。

`CadInventory` 使用 UTF-8 JSON。顶层包括 `version`、原件文件名和哈希 `source`、取数方式和覆盖范围 `capture`、图层与按实体类型统计 `layers`、顶层模型空间对象 `entities`、外参定义 `references`。每个实体有 `id`（当前等于原文件内的句柄）、`handle`、`layer`、`type`、原始提取组码及可读的基础几何。今后展开同一块的多个实例时，ID 需包括各级插入实例路径，句柄仍单独保留。

目前清单记录顶层块引用与外参定义。曲线、块内部、代理对象及纸空间的转换需单独核对，基础几何缺失时仍可做分类。显式用 `--filtered` 接入历史筛选件时，结果仅供诊断。单一图层的颜色或名称不足以证明其业务用途。

有旋转块或曲线时，使用 [export_dxf.scr](../scripts/export_dxf.scr) 在副本目录导出 `cad-export.dxf`，再用 `cad_dxf_inventory.py` 读取同图导出件。安装 [CAD 专用依赖](../scripts/requirements-cad.txt) 到项目虚拟环境。命令的 `--curve-tolerance` 采用原图单位，在已变换的坐标中控制曲线展平。按需加 `--expand-layer`，嵌套实体记录原句柄、实例路径、原层和继承后的图层。原 DWG 和导出 DXF 的字节哈希随清单保存。外参、扩展字典块和未支持的几何保留诊断。若提供 `--layer` 筛选，此清单只能做复核或对照底图。

## LayerMapping

规则以 UTF-8 JSON 保存，示例格式如下。相同文件重复运行得到相同分类、报告和草稿。更换清单时，复核规则与单实体覆盖后更新哈希。

```json
{
  "version": "0.1",
  "name": "车间小样",
  "inventory_sha256": "<CadInventory 文件 SHA-256>",
  "rules": [
    {"id":"floor","match":{"layer":"总图边界"},"label":"ground","basis":"已核实的库房内轮廓"},
    {"id":"mixed-default","match":{"layer":"杂项"},"label":"reference"},
    {"id":"mixed-outline","match":{"layer":"杂项","type":"LWPOLYLINE"},"label":"wall"},
    {"id":"mixed-exception","match":{"id":"4F","layer":"杂项"},"label":"column_candidate"}
  ],
  "grid": {
    "origin_wcs": [0, 6000],
    "columns": 8,
    "rows": 6,
    "meters_per_unit": 0.001,
    "basis": "横向轴距 8000 图纸单位对应 8 m，WCS 向上翻转为格网向下",
    "independent_check": {"source_ref":"纵向独立尺寸线", "drawing_units":6000, "expected_m":6, "tolerance_m":0.01}
  }
}
```

- 规则优先级依次是实体 ID、图层加实体类型、图层。同级多条命中即冲突。未匹配实体仍列在报告里。可用 `entity_ids` 明列分类范围，报告按层和类型统计范围外实体。试点对整份清单做完映射审核才生成草稿，避免抽样遗漏墙或块。
- 业务标签包括 `ground`、`wall`、`obstacle`、`aisle`、`zone`、`station`。区域和工位规则带 `name`。普通图纸文字用 `drawing_label`，以只读位置标记导入，锚点遵循现有导入器的可通行格要求。`reference`、`route_reference`、`column_candidate` 和 `ignore` 只写入决策报告。
- 可用 `column` 表示已确认的柱轮廓，`opening` 表示明确标记的开口，`access_point` 表示出入口点。出入口规则带 `name`。地面规则的 `basis` 引用已核实的库房内部轮廓。隐藏层或状态未知的实体进入异常报告。
- 未核外参默认拦截。确认某个外参对本次范围无影响后，可在 `xref_exclusions` 按外参原名填写证据或排除理由，报告保留非阻断记录。标题栏等无关实体可用带 `reason` 的 `ignore` 明确排除。将块引用保留为参考时也要写原因，待核的未知块不能静默略过。
- 分类报告记录每个选中实体的源层、类型、命中的规则和结果。遇到异常，从对象 ID、规则、原图层和句柄回查原图，修正规则或补证据后重跑。同一异常最多三轮有效调整，仍不通过就转人工看图、补源资料或调整转换范围。确认无效的对象才记为 `ignore`。

## StandardDrawing 0.1

这是 DWG 分析和画板转换之间可独立保存的 UTF-8 JSON 接口。

| 字段 | 用途 |
|---|---|
| `format`、`version`、`name` | 固定标识 `StandardDrawing`、版本 `0.1` 和图纸名称 |
| `source`、`inventory_sha256`、`mapping_sha256` | 原图文件名、原图哈希以及清单、规则的字节哈希 |
| `frame` | 局部坐标单位 `m`，向右和向下为正。`extent_m` 是从左上原点出发的宽、高 |
| `calibration` | 原图 WCS 左上原点、每个原图单位对应的米数、标定依据、独立尺寸校核和原始 `INSUNITS` 证据 |
| `features[]` | 稳定 ID、标准标签、可选名称、米制几何、原层与实体类型、原句柄、规则 ID 及块实例路径。顶层对象的实例路径为空。 |
| `issues[]` | 问题码、对象或外参定位、理由以及是否阻断。含阻断项的文件可留待审查，转换脚本会拒绝生成草稿。 |

几何支持 `rect.bounds=[xmin,ymin,xmax,ymax]`、`point.at=[x,y]`、`line.points`、`polyline.points` 及后者的 `closed`。无法表达的参考对象允许几何为空，沿源定位回查原清单。已展开块仍按各子实体审核。带属性块只在显式按 ATTRIB 或实体 ID 匹配时写入正式位置。图幅超过 500 米边长时须分批取图。

转换脚本将矩形和有效的闭合多边形按正面积相交投影到 1 米格网，工位、出入口和普通文字投影为位置标记。若经图纸证实开放墙线是中心线，可在规则提供 `width_m` 和 `basis` 后按实际宽度构造轮廓。报告提供矢量面积、格网面积及比值，便于复核斜边和薄墙的量化差异。若开口的格段被墙体覆盖则报错，由上游修正规则或轮廓。报告另列相邻墙 ID 和与物件重叠的格段。

标准文件中的几何是相对左上原点的米制坐标。`MapDraft.calibration.origin` 仍沿用原导入器的来源标定约定，保存原图单位下的校正坐标 `(x, -y)`。转换报告保留格段、标准文件哈希和草稿哈希，供导入与回读核对。

## 调用

在集成版仓库根运行。每次给输出使用新文件名。仅分类时省略 `--standard` 和 `--draft`，仍要查报告里的 `issues`。旧 `cad_map.py --draft` 命令可通过同一接口一步生成草稿。

```powershell
$scripts = 'skills\warehouse-map-import\scripts'
rtk proxy python -X utf8 "$scripts\cad_inventory.py" --source "取数\车间副本.dwg" --extract "取数\cad-extract.txt" --encoding gb18030 --output "取数\清单.json"
rtk proxy python -X utf8 "$scripts\cad_map.py" --inventory "取数\清单.json" --mapping "取数\映射规则.json" --report "取数\分类报告.json" --standard "取数\标准图形数据.json"
rtk proxy python -X utf8 "$scripts\standard_to_map_draft.py" --standard "取数\标准图形数据.json" --report "取数\转换报告.json" --draft "取数\MapDraft.json"
rtk proxy python -X utf8 tools\import_map_draft.py --input "取数\MapDraft.json" --cad-report "取数\转换报告.json" --output "取数\系统画板.json"
```

在新项目中检查墙体、开口、分区与标记位置。原图和中间产物一并保留，项目的 `layout.extensions.map_import.cad` 存标准文件哈希、转换报告哈希与格段索引。原 CAD 格段是导入时快照，后续画板编辑以当前地形为准。

若底板或对象用途证据不足，但需要在画板上对照源图，给独立转换脚本加 `--reference-preview`，并用对应报告导入。可显示 `wall_reference`、`aisle_reference`、`route_reference`、矩形 `column_candidate` 与 `label_reference`。对照底图按图幅裁剪来源线条，保留待核项，地形格、分区和正式位置为空。画布可手工补绘，源图对照仍按独立图层显示。

高级几何回归入口为 `tools/run_checks.py --cad-geometry`。
