# MapDraft 0.1.0

MapDraft 用于交接已经标定并归并到系统格子的图纸信息。使用 UTF-8 JSON，导入端兼容输入 BOM。

| 字段 | 类型和用途 |
|---|---|
| `version`, `name` | 版本固定为 `0.1.0`，名称是画板项目名。 |
| `source` | `file_name` 与原件的 `sha256`。在 `source_ref` 中记录页码、图层、图幅或可定位区域。 |
| `calibration` | `basis` 记录比例依据，`meters_per_source_unit` 为正数，`origin:{x,y}` 是格网左上角在校正图坐标中的位置，`y_axis` 固定为 `down`。原图纵轴向上时，先转换并把原坐标及变换记入 `basis`。 |
| `grid` | `columns` 与 `rows` 均为 1 至 500 的整数。格长固定为 1 米。 |
| `terrain[]` | 每项为 `{terrain_id,rects}`，地形 ID 取 `T_GROUND`、`T_WALL`、`T_OBSTACLE`、`T_AISLE`。未列格默认为场外。 |
| `zones[]` | 每项为 `{id,name,category,color,rects}`，颜色为 `#RRGGBB`。分区和地形分别保存。 |
| `locations[]` | 每项为 `{id,text,kind,anchor:{col,row},source_ref}`。ID 稳定、唯一，`text` 是显示名，`kind` 是原图可核实的用途。接入格须为地面或通道。 |
| `unknowns[]` | 每项为 `{source_ref,reason,blocking}`。阻断项须先解决。可接受的非阻断疑点随项目保留。 |

矩形用 `{col_start,row_start,col_end,row_end}`，为从零开始的整数闭区间。地形矩形之间互斥，分区矩形之间互斥，分区不得包含场外格。复杂形状可拆成多个不相交的矩形或单行区间。通过两个控制点拟合比例后，用未参与拟合的尺寸检查尺度。对于旋转或透视图，先得到正射图与校正依据，再标定格网。画板的列向右、行向下。

阻断项包括比例无法证实、关键边界无法定位、通行口无法判断、量化后破坏了关键通道。阻断项可以写在草稿中，解决前不产出可用项目。

导入前保留原件与草稿。以物流规划系统仓库为工作目录运行。

```powershell
rtk proxy .\.venv\Scripts\python.exe -X utf8 -u tools\import_map_draft.py --input "检查\场地草稿.json" --output "projects\场地导入.json"
```

用首页「打开」读取输出。布局保存位置标记，来源、标定及疑点见 `layout.extensions.map_import`。在画板上确认墙体和通道的实际位置；核对位置标记时用项目 JSON 里的 `layout.annotations`。保留独立的新文件名，已有文件保持原样。
