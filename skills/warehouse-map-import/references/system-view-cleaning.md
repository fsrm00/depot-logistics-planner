# 从 CAD 清洗到物流系统视图

1. **确认系统视图接口。** 正式视图使用 [MapDraft 0.1.0](map-draft.md) 的 `terrain`、`zones`、`locations` 和 `unknowns`，导入后成为画板项目。参考视图由转换报告交接 `drawing_geometry`，保存墙线、通道边线、参考路线和标注。参考视图适用于业务语义尚未确认的几何。
2. **识别并归入泛型。** 从 CAD 实体清单按审核后的 `LayerMapping` 生成 `StandardDrawing`。墙、障碍、地面、分区等采用同一坐标系下的面，边线和路线采用线，点位及文字锚点采用点。原图的层名、实体类型、句柄和实例路径仍随对象保留。
3. **清洗与合并。** 在审核规则中加 `merge_group`。只合并同标签、同组、同名称、同坐标平面且几何类型兼容的对象。面取几何并集并保留洞和不连续部分，线去掉重叠并合并恰好相接的部分，间隙原样保留。零长度参考线留存来源和处置记录。点仍按原对象保留。墙线和墙填充边界可以归于同一视图类别，需要分别设置组名，避免把两种表达误合成正式墙体。CAD 填充的参考边界可用 DXF 提取器的 `--hatch-layer` 显式读取。
4. **生成并回读视图。** 用清洗后的文件生成 `MapDraft`。画板与报告均可用归并对象 ID 回查 `source_refs`。业务轮廓、关键范围或对象用途有阻断项时可交付对照视图。正式输出需补齐所需证据。

清洗后的 `StandardDrawing` 增加 `cleaning` 输入哈希、`geometry.type=paths`（由多条路径组成）或 `surface`（可含多个多边形，每个含外环与内洞），归并对象同时保留 `source_refs[]`。清洗报告保留输入和输出哈希、每组成员、线长或面积的变化。标记和归并范围来自审核规则。脚本不以图层名称相似度自动认定两个对象相同。

```powershell
$scripts = 'skills\warehouse-map-import\scripts'
rtk proxy .\.venv\Scripts\python.exe -X utf8 "$scripts\clean_standard_drawing.py" --standard "归并前.json" --output "归并后.json" --report "清洗报告.json"
rtk proxy .\.venv\Scripts\python.exe -X utf8 "$scripts\standard_to_map_draft.py" --standard "归并后.json" --report "转换报告.json" --draft "MapDraft.json"
rtk proxy .\.venv\Scripts\python.exe -X utf8 tools\import_map_draft.py --input "MapDraft.json" --cad-report "转换报告.json" --output "系统视图.json"
```

验证时逐组对账，检查重合部分去重、间隙和内洞保留、预期区域只生成一个系统对象、原实体可查回，以及画板能够回读。批量采用前按 [CAD 分组出图与视觉复核](cad-visual-review.md) 抽核。依赖见 `scripts/requirements-cad.txt`。
