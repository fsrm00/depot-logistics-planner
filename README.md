# 轨道交通架修车间生产与物流统一规划系统 (Depot Logistics Planner)

面向轨道交通车辆架修车间的本地离线一体化生产排产与厂内物流配送规划系统（`v1.0.0`）。

> **说明**：本公开仓库为已完成全量脱敏的开源版本，不包含任何实际厂区图纸、生产计划 Excel、物料 BOM 原件或运行期数据库；内置合成演示算例与全套自动化验证门禁，开箱即可运行。

## 核心特性

1. **五层单向解耦后端（零循环依赖 + AST 架构门禁）**
   - `core/` ← `persistence/` ← `cad_core/` ← `services/` ← `web_api/`
   - 基于 Python 标准库 `ThreadingHTTPServer`（绑定 `127.0.0.1`），支持单实例端口自动复用与顺延。
   - **SQLite WAL + SAVEPOINT 事务 + 每周自动滚动热备份**（`weekly-YYYY-Www.zip`，默认保留最近 8 周，手动备份与恢复前备份永不自动清理）。
   - **有界子进程 CP-SAT 求解**：独立子进程执行 OR-Tools CP-SAT 精确求解，前端实时读秒、并发只读不阻塞、支持 `≤ 2s` 安全取消。

2. **精确厂内运筹求解与严格通道路由（`C1–C5`）**
   - 整数精确建模支持多车型车队（含叉车、地牛、平板车、AGV）、额定载重、工装净载重/自重、一车多站拼载与工序时间窗约束。
   - 支持 **`planned_roads`（按规划通道）** 与 **`strict_ground_aisle`（地面与通道自由通行）** 两种 1m 网格路径模式，干线严格沿规划通道行驶并自动校验四邻接可达性。
   - 支持单车可选任务范围限定（`allowed_tiers` 物料分级白名单、`allowed_zones` 作业区域白名单）。

3. **三级参数准入与透明单据审计（`2C` 路线）**
   - 严格区分 `synthetic`（合成演示）、`field_trial`（现场试算 · 含分级估算，单据强制加印试运行核对水印）、`field_verified`（现场全项核实 · 零估算，无水印正式单据）。
   - 支持从最近排产快照一键带出逐工序实测清单并导出跟车实测核对表 CSV。
   - 计划改排修订号自动递增（`Rev 1 / Rev 2…`），旧版运输方案自动触发 `PLAN_SUPERSEDED` 锁定并禁止打印；独立 `Decimal` 物料守恒验算确保派车单与拣货单零误差。

4. **六视图统一工作台（`3C` 路线）**
   - `概览首页`、`日常排产中心`（`1~N` 列车动态混排 + 遗留待办池）、`实绩回顾与月历`、`运输求解与配送单`（求解后直接展示 1m 网格逐格轨迹回放与时间线）、`资料库/参数模板/1m 场地画板与 CAD 导入`、`系统与数据维护`。
   - 全面适配 `1440×900`、`1024×768`、`390×844` 桌面/平板/移动端视口。

5. **Windows EXE 与一体化离线安装包构建工具链**
   - `tools/build_windows_release.py` + `tools/installer/SetupStub.cs` + `tools/seed_maps_only.py` 支持一键构建冻结态 Windows `.exe` 及内含 `vc_redist.x64.exe` 自动检测补装的单文件图形安装向导。

## 快速开始

### 环境要求
- Windows 10 / 11 (x64) 或 Linux / macOS
- Python 3.12+
- 核心求解与 CAD 依赖见 `requirements-solver.txt`（`ortools`、`ezdxf`、`shapely`、`jsonschema`）

### 安装与启动

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-solver.txt -r requirements-dev.lock.txt

# 启动本地服务（默认 http://127.0.0.1:8765，自动打开浏览器）
.\.venv\Scripts\python.exe -X utf8 -u app.py
```

### 运行测试与架构门禁

```powershell
# 运行五层单向包与零循环 AST 门禁 + 核心业务集成测试
.\.venv\Scripts\python.exe -X utf8 -m unittest tests.test_architecture tests.test_unified tests.test_startup_reuse -v

# 运行 Ruff 代码规范检查
.\.venv\Scriptsuff.exe check app.py core persistence cad_core services web_api
```

## 文档

- 操作手册：[docs/操作手册.md](docs/操作手册.md)
- 架构与开发文档：[docs/开发文档.md](docs/开发文档.md)
