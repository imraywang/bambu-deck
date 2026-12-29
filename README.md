# bambu-deck

面向 **Bambu Lab H3C** 的轻量开源打样工作台：**AI / CLI-first 无头切片 + 零依赖本地看板（SwapTek™ 9 头 / AMS 3H 槽位管理）**。

> Independent open-source project; not affiliated with Bambu Lab.

![bambu-deck dashboard](docs/dashboard-preview.png)

## 为什么做 bambu-deck？

相比需要 Docker / 数据库的重型打印农场面板，`bambu-deck` 专注**桌面办公 & AI 协作打样**场景：

- **纯 Python 标准库零依赖**：无需 Docker、无需 `pip install`（仅实机 MQTT 实时监控可选 `paho-mqtt`），开箱即用。
- **真正可靠的 H3C 无头 CLI 切片**（[`scripts/slice_h3c.py`](./scripts/slice_h3c.py)）：
  - 自动递归拍平 Bambu Studio 配置 JSON 的 **`inherits` + `include` 继承链**，避免直接传原始 JSON 时回退到通用启动 G-code 与 `0 g/cm³` 耗材密度，确保写入真实的 **H3C 启停/换头 G-code** 与 `filament_id`。
  - 自动将 `.step` / `.stp` 通过 `build123d` 转为临时 `.stl`（Bambu Studio CLI 本身不直接接受 `.step`）。
  - 保留 Bambu Studio 的 G-code 冲突检查（不加 `--no-check`），支持 `--override KEY=VALUE` 与 `--json` 结构化指标输出，方便 AI Agent 直接读写与迭代。
- **CLI ↔ 看板自动同步**：命令行运行 `slice_h3c.py` 完成后会自动注册到看板「已切片待打」列（传 `--no-register` 可跳过），附带板面预览图、耗时、克重与层数。
- **SwapTek™ 9 头 & AMS 3H 槽位管理**：3×3 网格编辑 `T0–T8 / AMS 1–9` 的喷嘴直径（`0.2–0.8`）、本地安装的全部 H3C 官方耗材预设、颜色、装料状态与余量。
- **诚实的离线优先遥测**：未配置 `.env` 时明确显示「未连接实机 · 本地配置模式」（`--°C` / `--%`），绝不伪造温度或打印进度。

## 环境要求

- **Python 3.10+**（仅使用标准库）
- **Bambu Studio v2.9.1+**（需包含 H3C 配置；默认指向 macOS 路径 `/Applications/BambuStudio.app`，其他平台可通过环境变量覆盖）
- **可选**：安装 [`build123d`](https://github.com/gumyr/build123d) 的 Python 环境（用于参数化建模和 `.step` → `.stl` 自动转换；可通过 `CAD_PYTHON` 环境变量指定）
- **可选**：`paho-mqtt`（开启 H3C `LAN Only + Developer Mode` 后读取实时 MQTT 状态）

## 快速开始

```bash
git clone https://github.com/imraywang/bambu-deck.git
cd bambu-deck
```

### 1. 无头 CLI 切片

```bash
# 使用默认预设切片（Bambu Lab H3C 0.4 nozzle / 0.20mm Standard @BBL H3C / Bambu PLA Basic @BBL H3C）
python3 scripts/slice_h3c.py h3c_calibration_card.step

# AI 友好的 JSON 输出 + 覆盖工艺参数
python3 scripts/slice_h3c.py h3c_calibration_card.step --json \
  --override sparse_infill_density=25% \
  --override enable_support=1
```

如果本地使用自定义 Bambu Studio / CAD Python 路径，可通过环境变量覆盖（见 [`.env.example`](./.env.example)）：

| 环境变量 | 说明 |
| :--- | :--- |
| `BAMBU_STUDIO_CLI` | Bambu Studio 可执行文件路径 |
| `BAMBU_STUDIO_DATADIR` | Bambu Studio 配置目录 |
| `BAMBU_PROFILES_DIR` | `profiles/BBL` 目录路径 |
| `CAD_PYTHON` | 包含 `build123d` 的 Python 可执行文件路径（用于 `.step` 转换） |

### 2. 启动本地 Web 看板

```bash
python3 dashboard/server.py --host 127.0.0.1 --port 8787
# 浏览器打开 http://127.0.0.1:8787
```

看板能力：
- **切片与打样队列**：`切片中` / `已切片待打` / `打印中` / `已完成` 状态流转、日志查看、一键下载 `.gcode.3mf`。
- **模型库**：自动扫描根目录与 `models/`，支持网页上传 `.step` / `.stp` / `.stl` / `.3mf`，直接弹窗触发 CLI 切片。
- **槽位配置**：点击任意 `T0–T8 / AMS 1–9` 卡片编辑喷嘴、耗材、颜色与余量，并在切片弹窗中一键引用已装料槽位。

### 3. 可选：接入 H3C 实机（LAN + Developer Mode）

1. 在 H3C 触摸屏开启 **Settings → LAN Only Mode + Developer Mode**，记录局域网 IP、序列号与 8 位 Access Code。
2. 复制 [`.env.example`](./.env.example) 为 `.env`（已被 `.gitignore` 忽略），填入 `H3C_IP`、`H3C_SERIAL`、`H3C_ACCESS_CODE`。
3. 安装可选依赖 `paho-mqtt` 并重启 `python3 dashboard/server.py`。

## 示例零件：H3C 公差校准卡

仓库附带一个基于 `build123d` 的参数化首件脚本 [`h3c_calibration_card.py`](./h3c_calibration_card.py)（外形 `72.0 × 32.0 × 5.0 mm`，左上角 `6.0 mm` 定位斜角，上下边缘 `0.35 mm` 倒角），用于快速实测当前耗材与喷嘴的真实孔径/卡槽配合：

| 位置 | 规格 | 设计尺寸 (mm) | 用途 |
| :--- | :--- | :---: | :--- |
| 上排 (`Y = +6.5`) | M2 / M3 / M4 / M5 通孔 | `2.2 / 3.2 / 4.3 / 5.3` | 螺丝无螺纹过孔间隙 |
| 下排 (`Y = -6.5`) | M2 / M3 / M4 / M5 热熔螺母孔 | `3.2 / 4.0 / 5.6 / 6.4` | 铜螺母预留底孔 |
| 右侧 (`+X`, 深 `6.0`) | 板槽卡规 | `1.6 / 2.0 / 3.0` | 标准 PCB / 亚克力 / 结构厚板插槽 |

导出的示例模型：[`h3c_calibration_card.step`](./h3c_calibration_card.step)、[`h3c_calibration_card.stl`](./h3c_calibration_card.stl)、[`h3c_calibration_card_views.png`](./h3c_calibration_card_views.png)。

实测默认切片指标（`0.4 mm` 喷嘴、`0.20mm Standard @BBL H3C`、`PLA Basic`）：
- 预计耗时：`18m 17s`（纯模型打印 `11m 12s`）
- 耗材用量：`6.9 g` / `2.28 m`（`25` 层，最高 Z `5.0 mm`，无需支撑）

## REST API 概览

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /api/overview` | 聚合返回打印机状态、KPI、模型列表、任务队列与 H3C 预设 |
| `GET /api/models` | 扫描工作区与 `models/` 下的 CAD/网格文件 |
| `POST /api/models/upload?filename=<name>` | 上传 `.step` / `.stp` / `.stl` / `.3mf`（上限 100 MB） |
| `GET /api/jobs` | 获取所有切片与打样任务 |
| `POST /api/jobs/slice` | 后台异步提交 `scripts/slice_h3c.py` 切片任务 |
| `PATCH /api/jobs/<id>` | 更新队列状态（`queue_stage`）或备注（`notes`） |
| `DELETE /api/jobs/<id>` | 从队列移除任务 |
| `GET /api/jobs/<id>/download` | 下载 `.gcode.3mf` 切片包 |
| `GET /api/printer` | 获取 H3C 参数、槽位与可选 LAN MQTT 遥测 |
| `PUT /api/printer/slots` | 保存 9 槽位 SwapTek / AMS 3H 配置 |
| `GET /api/profiles` | 列出本地安装的 H3C 工艺与耗材预设 |

## 项目结构

```text
bambu-deck/
├── scripts/
│   └── slice_h3c.py              # 无头 BambuStudio CLI 切片封装（含继承链拍平）
├── dashboard/
│   ├── server.py                 # 零依赖 HTTP 服务与 REST API
│   ├── state.py                  # 线程安全 JSON 存储、模型扫描、异步切片调度
│   ├── h3c_client.py             # 离线本地状态 & 可选 LAN MQTT 接入
│   └── static/                   # 纯原生 HTML / CSS / JS 深色工业风看板
├── docs/
│   └── dashboard-preview.png     # 看板实机截图
├── models/                       # 上传或新增的模型目录
├── h3c_calibration_card.py       # build123d 参数化公差校准卡示例
├── .env.example                  # 可选实机接入与路径覆盖模板
└── LICENSE                       # MIT License
```

## Roadmap

- [ ] `scripts/print_h3c.py`：基于 LAN Developer Mode 的 FTPS 上传 + MQTT 一键下发打印与进度回传
- [ ] 多色 / 多头（T0–T8）切片任务自动映射与耗材余量扣减
- [ ] MCP Server 封装，方便 Claude Code / Codex / Antigravity 直接调用切片与查队列
- [ ] Windows / Linux 默认 Bambu Studio 路径自动探测

## License

[MIT](./LICENSE) © 2026 Ray Wang
