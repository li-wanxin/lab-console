# Lab Console API 参考（HTTP · 外部程序调用）

> 适用对象：**另一套软件 / 自动化测试脚本**通过本机 HTTP 接口控制 Lab Console 的仪器、读取实时值与波形、录制数据。
> 适用版本：v0.0.9 起；标注「新增」的接口为自动化增强（源码已可用，随下一次发版进入安装包）。
> 契约版本：`api_version = 1`（见 `GET /api/info`）。
> 给 AI 客户端用？同套能力的 MCP 封装见 [`docs/MCP.md`](MCP.md)（`mcp_server.py`，stdio，28 个工具，内部转发到本 HTTP API）。

---

## 1. 能做什么 / 不能做什么（自动化能力评估）

| 能力 | 支持 | 接口 | 说明 |
|---|---|---|---|
| 枚举设备、连接 / 断开 | ✅ | `/api/state`、`/api/connect`、`/api/disconnect` | 支持真实串口、USB（示波器）、`sim` 模拟 |
| 电源设定电压 / 限流、开关输出 | ✅ | `/api/power/set`、`/api/power/output` | 单通道或一次关/开全部通道；未连接时设定记为预置，连接后自动写入 |
| 负载设定模式 / 值、开关输入 | ✅ | `/api/load/set`、`/api/load/input` | CC / CV / CR / CW；输入开启时改设定会先自动关输入 |
| 示波器控制 | ✅（有限） | `/api/scope/action` | RUN / STOP / SINGLE / Auto / 通道开关 / 回读频率。**时基、垂直档位、触发源/边沿/电平的细调暂无接口**（用面板旋钮或 `auto`） |
| 示波器波形读数 | ✅ 新增 | `/api/scope/wave` | 同步取一帧（全量点或按 `max_points` 包络压缩），与界面是否在看示波器页无关 |
| 实时值轮询 | ✅ 新增 | `/api/state` | 轻量快照（约 2 KB，不含历史与波形）；`/api/status` 为界面用的全量快照（约 20 KB+） |
| 记录采样（电源 / 负载） | ✅ | `/api/record/*` | 开始 / 停止 / 导出 xlsx / 丢弃；**录制中或停止后都可以用 `/api/record/data` 直接取 JSON 行**（新增） |
| 记录采样（示波器） | ❌ | — | `record_start` 对示波器返回 400「暂不支持」；外部系统请自行轮询 `/api/state` 取 Vpp/Vavg/频率 |
| IV 扫描（电源+负载） | ✅ | `/api/sweep/start`、`/api/sweep/stop`、`/api/export.csv?role=sweep` | 后台线程执行；扫描期间示波器采集线程暂停（`busy=true`） |
| 安全保护 | ✅ | `/api/limits`、`/api/estop` | 软件限流/限功率自动脱扣；急停关全部输出；连接时 `safe_start` 默认先关输出 |
| 程序化收尾 | ✅ 新增 | `/api/shutdown` | 先急停再退出进程（清理 `api.json`） |
| 事件推送（SSE / WebSocket） | ❌ | — | 只有轮询；`/api/state` 体积小，建议 100–500 ms 轮询 |
| 鉴权 / 多用户 | ❌ | — | 仅监听 `127.0.0.1`，本机任意进程可调用；跨机访问需自行加反向代理/隧道（默认 `--host 127.0.0.1` 不对外） |
| 内置序列 / 宏引擎 | ❌ | — | 多仪器编排由调用方（脚本）完成；本 API 提供的是可组合的原子操作 |
| 扫描时同时示波器采样 | ❌ | — | 扫描期间 `_busy=true`，示波器采集与 `/api/scope/wave` 现场抓取会排队等扫描结束 |

> 结论：**做「多仪器联合控制测试系统」的远程控制层是够用的** —— 外部程序负责时序/判定/看门狗，Lab Console 负责仪器 I/O、状态与数据。
> 缺失的主要是：示波器参数细调、示波器录制导出、事件推送、鉴权（详见第 8 节）。

---

## 2. 找到服务地址（服务发现）

桌面版默认监听 `127.0.0.1` 上的**随机端口**。启动成功后会把实际地址写入固定文件：

| 平台 | 路径 |
|---|---|
| Windows | `%APPDATA%\LabConsole\api.json` |
| macOS | `~/Library/Application Support/LabConsole/api.json` |
| Linux | `~/.local/share/LabConsole/api.json`（或 `$XDG_DATA_HOME/LabConsole/api.json`） |

`api.json` 内容示例：

```json
{"host": "127.0.0.1", "port": 58069, "url": "http://127.0.0.1:58069/",
 "pid": 10576, "app_version": "0.0.9", "api_version": 1, "started": 1798039929.62}
```

- 进程正常退出（关窗口 / `POST /api/shutdown`）时会删除本进程写的 `api.json`。
- 若同时开了多个实例，**后启动的覆盖文件**；请以 `GET /api/info` 的 `pid` 确认身份。
- 也可以**固定端口**，省去读文件：

```bash
# 桌面窗口版（安装版 LabConsole.exe / 源码 desktop.py）
LabConsole.exe --port 8765
set LAB_CONSOLE_PORT=8765 && LabConsole.exe

# 只跑 API、不打开窗口（无界面，适合被测系统托管）
LabConsole.exe --headless --port 8765

# 源码方式（开发/调试；同样是纯 HTTP 服务）
python app.py --port 8765 --no-browser
```

> 端口被占用时桌面版会退回随机端口（以 `api.json` / `/api/info` 为准）。
> 若 `api.json` 存在但 `GET /api/info` 连不上，通常是上次进程被硬杀留下的陈旧文件（正常退出会删除）；调用方应做探活失败兜底（重新启动程序，或尝试默认端口）。
> 无窗口模式（`--headless` 或 `--windowed` 打包的 exe）没有控制台，请用 `POST /api/shutdown` 结束（或被 `taskkill` 硬杀时先 `POST /api/estop` 关输出）。

**探活与握手**：`GET /api/info` —— 不触发任何仪器通信，返回版本、pid、端口、设备清单摘要。

---

## 3. 通用约定

- 请求 / 响应均为 **UTF-8 JSON**（`Content-Type: application/json`），除 `GET /api/export.csv` 返回 CSV。
- POST 请求体：JSON 对象；字段名区分大小写，下文「?」表示可选。
- **成功**：HTTP 200。绝大多数控制类接口返回**完整快照**（与 `/api/status` 同结构，含历史曲线，体积约 20 KB+）。自动化轮询请改用 `/api/state`。
- **失败**：HTTP 400/500 + `{"error": "中文错误说明"}`；缺少必填参数为 400 `{"error": "缺少参数: 'dev'"}`。
- 时间均为 Unix 时间戳（秒，浮点）。
- 设备 id：默认清单 `d1` 电源、`d2` 负载、`d3` 示波器；**以 `/api/state` 或 `/api/info` 的 `devices[].id` 为准**（可增删、id 不复用）。
- `role`：`power` 电源 | `load` 负载 | `scope` 示波器；`model` 见 `/api/status` 的 `models`。
- **设备 I/O 是串行的**：全部设备操作与后台轮询共用 `Bench` 锁（`poll_once` 每 0.8 s 一次，示波器采集在独立线程）。连接（`/api/connect`）或扫描进行中时，其他请求会排队；串口超时 1 s、USB 超时 6 s。避免在连接/扫描的同时发起依赖实时性的读操作。

---

## 4. 接口一览

### GET

| 路径 | 说明 |
|---|---|
| `/api/info` | 握手/探活（新增） |
| `/api/state` | 轻量状态快照，自动化轮询用（新增） |
| `/api/status` | 全量快照（界面用，含历史曲线、波形、型号表等） |
| `/api/scope/wave` | 取一帧示波器波形（新增） |
| `/api/record/data` | 取一条记录的采样数据 JSON（新增） |
| `/api/ports` | 本机可用串口列表 |
| `/api/export.csv?role=sweep` | 下载 IV 扫描结果 CSV |
| `/api/fs/list?path=` | 列目录（路径选择器用） |

### POST

| 路径 | 说明 |
|---|---|
| `/api/connect` / `/api/disconnect` | 连接 / 断开设备 |
| `/api/power/set` / `/api/power/output` | 电源设定 / 输出开关 |
| `/api/load/set` / `/api/load/input` | 负载设定 / 输入开关 |
| `/api/scope/action` | 示波器操作（run/stop/single/auto/通道/回读频率） |
| `/api/scope/capture` | 高清单次抓取：读原始记录（最多 10 万点 / 50 MSa/s），运行中读完自动恢复 RUN（新增） |
| `/api/estop` | 紧急停止（关全部输出与输入） |
| `/api/shutdown` | 急停并退出程序（新增） |
| `/api/limits` | 软件保护限值 |
| `/api/instrument/add` / `remove` / `reorder` | 仪器清单管理 |
| `/api/sweep/start` / `/api/sweep/stop` | IV 扫描 |
| `/api/record/start` / `stop` / `export` / `discard` | 记录采样（power/load） |
| `/api/history/clear` | 清空历史缓存 |
| `/api/selftest` | 仪器通信自检 |
| `/api/update/check` / `/api/update/download` | 版本更新（自动化一般不需要） |
| `/api/fs/mkdir` | 建目录 |

---

## 5. 接口详解

### 5.1 `GET /api/info`（新增）

握手、探活、版本核对。

```json
{
  "ok": true, "app_version": "0.0.9", "api_version": 1,
  "pid": 10576, "started": 1798039929.62, "uptime": 5.45,
  "host": "127.0.0.1", "port": 8799,
  "devices": [
    {"id": "d1", "role": "power", "name": "电源 1", "model": "IT6302", "connected": false, "sim": false},
    {"id": "d2", "role": "load",  "name": "负载 1", "model": "IT8511A+", "connected": false, "sim": false},
    {"id": "d3", "role": "scope", "name": "示波器 1", "model": "DSOX1102G", "connected": false, "sim": false}
  ],
  "docs": "docs/API.md"
}
```

### 5.2 `GET /api/state[?watch=<dev>]`（新增）

轻量状态：**设备实时值 + 摘要**（约 2 KB），不含 `history`、`recent`、示波器 `wave`、型号表、串口列表。

| 参数 | 说明 |
|---|---|
| `watch` | 可选。传示波器 id（如 `d3`）表示「有人在看示波器」→ 触发后台连续采集（同 `/api/status?watch=`）。只要持续带 `watch`，界面或脚本都能看到新鲜的 `channels` 测量值与 `scope` 信息。 |

返回字段：

| 字段 | 说明 |
|---|---|
| `ts` | 服务器时间戳（秒） |
| `app_version` / `api_version` | 版本号 |
| `devices[]` | 每台设备：`id, role, name, model, connected, sim, port, baud, idn, error` + 角色字段（见下） |
| `limits` | `{max_v, max_i, max_p, auto_trip}`（软件保护设置） |
| `sweep` | `{running, type, progress, total, message}`（扫描进度摘要，不含点数据） |
| `busy` | `true` 表示后台扫描占用中（此时示波器采集暂停） |
| `buffered` | 历史缓存条数（0.8 s 一条） |
| `recordings` | 进行中的记录：`[{id, dev, role, channels, outputs, interval, t0, path, count}]` |
| `pending` | 已停止待导出的记录：`[{id, dev, role, t0, path, count}]` |
| `alerts` | 最近 10 条日志：`[{t, level, text}]`（`level`: info/ok/warn/error） |

各角色字段：

- **power**：`channels` 为 `{"1": {vset, iset, on, v, i, p}, "2": …, "3": …}`
  - `vset` / `iset`：设定值（V/A）；`on`：输出是否开启；`v/i/p`：实测值（0.8 s 刷新）。
  - 未连接时也能通过 `/api/power/set` 预置 `vset/iset`（连接后写入仪器）。
- **load**：`mode`（CC/CV/CR/CW）、`level`（设定值）、`on`（输入）、`v/i/p`（实测）、`range{max_v,max_i,max_p,max_r}`。
- **scope**：
  - `channels` 为 `{"1": {vpp, freq, vavg, vrms, vmax, vmin, on}, "2": …}`：
    `vpp` 与 `freq` 来自仪器自动测量槽位（`:MEASure:RESults?` 直读；4 个槽位 = CH1/CH2 的 Pk-Pk + Frequency；仪器测不出时为 `null`），
    `vavg / vrms / vmax / vmin` 由本机按当前帧回读波形（8 位量化）计算。
  - `run`：是否 RUN —— 以仪器 Operation Status 的 Run 位为准（前面板 STOP/RUN、单次触发完成都会同步）。
  - `scope`：`{tdiv, tpos, trig, srate, fps, frame, frame_ms, ...}` + 全部设置项（均由 SCPI 查询从仪器直读）：
    - 时基：`tmode`（`MAIN`…）、`tref`（`CENT` / `LEFT` / `RIGHT`）
    - 触发：`trig_mode`（`EDGE`…）、`trig_src`（`CHAN1` / `CHAN2` / `EXT` / `LINE`）、`trig_slope`（`POS` / `NEG` / `EITH`）、
      `trig_sweep`（`AUTO` / `NORM` / `SING`）、`trig_status`（`run` 运行中 / `wait` 等待触发 / `stop` 已停止）、
      `trig_holdoff`（s）、`trig_nrej`、`trig_hf`
    - 采集：`acq_type`（`NORM` / `AVER` / `PEAK` / `HRES`）、`acq_mode`（`RTIM` 实时 / `SEGM` 分段）、
      `acq_points`（记录长度，如 1000000）、`overload`（50 Ω 输入过载标志）
    - 通道：`ch{"1": {vdiv, off, coupling, probe, bw, invert, imp}, "2": …}`（V/div、偏置 V、耦合、探头衰减、带宽 Hz、反相、输入阻抗 `ONEM`/`FIFT`）
  - **不含 `wave`** —— 波形用 `/api/scope/wave` 取。

> `watch` 只在 2.5 s 内有效：轮询循环要一直带上，示波器才会持续采集；否则后台停止读示波器（避免打断仪器屏幕）。

### 5.3 `GET /api/status[?watch=<dev>]`

全量快照（界面用）。在 `/api/state` 的基础上还有：

- `update`：更新检查结果（`latest / available / assets / html_url / error`）
- `models`、`model_specs`：型号表与串口波特率能力
- `history`：均匀降采样后的整段历史（≤360 条），每条 `{t, devs: {d1: {ch1:[v,i,p],…}, d2: {load:[v,i,p], lset:[mode, level]}, d3: {scope: {ch1:[vpp,freq], …}}}}`
- `recent`：最近 ≤200 条原始采样（同上结构）
- `devices[].wave`：示波器绘图缓存 `{ch1: {y, x0, dx, dx0, n0, vdiv, off}, ch2: …}`（min/max 包络，供界面绘图）。**运行中** 700 桶（≤1400 点，轻量实时）；**停采后（STOP / 单次触发完成）**自动切到 2400 桶（≤4800 点）——数据源同时从测量记录（约 6.25 万点 / 31 MSa/s）变为原始记录（最多 10 万点 / 50 MSa/s），`n0` 为原始点数
- `ports`、`has_serial`

> 自动化如果只是要实时值，别用 `/api/status`（体积大且带历史）。**测点取值以 `/api/state` 为准**。

### 5.4 `GET /api/scope/wave`（新增）

取一帧示波器波形（**独立于界面**；不传 `watch` 也能取）。这是自动化读数/算法的推荐入口。

| 查询参数 | 默认 | 说明 |
|---|---|---|
| `dev` | — | 示波器设备 id（必填） |
| `ch` | `1` | 通道 1 / 2 |
| `fresh` | `1` | `1` 现场向仪器要一帧（运行中约 0.25–0.5 s）；`0` 用采集线程缓存（快，但可能不是最新；无缓存时自动改为现场抓取，响应中 `fresh` 会是 `true`） |
| `max_points` | `0` | `0` = 全部原始点（运行时约 6.25 万点、停采约 10 万点）；>1 时按「每桶 min/max」包络压缩到不超过该点数（保留极值，避免混叠） |

返回字段：

| 字段 | 说明 |
|---|---|
| `dev, ch, fresh, ts` | 设备、通道、是否现场抓取、请求时间戳 |
| `x0, dx, n` | 时间轴：`t[i] = x0 + i*dx`（秒，相对触发点）；`n = len(y)`（`max_points` 压缩后为输出点数）。`x0` 是记录起点（显示窗口左边缘）的时刻：仪器设了水平延迟（`:TIMebase:POSition` ≠ 0）时 `x0 ≠ -5×tdiv`，窗口覆盖 `x0 … x0+10×tdiv`，触发点 t=0 在窗口中按延迟偏移。压缩后每桶 min/max 两点各占半个桶宽（`dx = 桶宽/2`），`n×dx ≈ n_original×dx_original` |
| `n_original` | 压缩前原始点数 |
| `t_end` | `x0 + (n_original-1) * dx_original` |
| `y[]` | 电压数组（V）。`downsampled=true` 时每两个相邻元素是同一时间桶的 (min,max) 极小/极大对，桶间隔为新的 `dx` |
| `downsampled` | 是否压缩 |
| `vdiv, off` | 该通道垂直档位（V/div）与偏置（V）—— 与示波器面板一致（`off` 是屏幕中心电压） |
| `tdiv, tpos, trig, srate` | 时基（s/div）、水平延迟（s，触发点到屏幕中心的偏移，对应 `:TIMebase:POSition?`）、触发电平（V）、仪器 ADC 采样率（Sa/s） |
| `run` | 示波器是否在 RUN |
| `vpp, vavg, freq` | 通道当前测量：`vpp`、`freq` 为仪器自动测量槽位值（测不出为 0.0），`vavg` 为本机按当前帧波形求均值 |

示例（截断）：

```json
{
  "dev": "d3", "ch": 1, "fresh": true, "ts": 1798040100.2,
  "x0": -0.001, "dx": 3.2e-08, "n": 62500, "n_original": 62500,
  "t_end": 0.000999968, "downsampled": false,
  "vdiv": 1.0, "off": 0.0, "tdiv": 0.0002, "tpos": 0.0, "trig": 1.0875, "srate": 500000000.0,
  "run": true, "vpp": 0.2814, "vavg": -0.0009, "freq": 81800.0,
  "y": [-0.0012, 0.0138, 0.0301, ...]
}
```

备注：

- 单次抓取约 0.25–0.5 s（仪器每次 `:WAVeform:DATA?` 要等一次新采集）；`fresh=0` 立即返回缓存。
- 抓取会与界面采集线程互斥（同一 USB 链路），期间界面波形帧率略降，属正常。
- 停采（`action=stop` 或 `single` 完成后）取到的是原始记录（10 万点；点间隔 = 10×tdiv / 10 万，例如 200µs/div → 20 ns/点 ≈ 50 MSa/s，500µs/div → 50 ns/点 ≈ 20 MSa/s）；
  RUN 中取到测量记录（约 62 500 点，点间隔 = 10×tdiv / 62 500，例如 200µs/div → 32 ns/点 ≈ 31 MSa/s）。
- `single` 触发采集后，可循环 `GET /api/scope/wave?fresh=1`（或等 `/api/state` 的 `run=false`）再取数。
  `run` 取自仪器 Operation Status 的 Run 位：单次触发武装期间仍为 `true`，触发完成（armed → stopped）后变 `false`，
  界面同时自动切到原始记录的高清包络（2400 桶）。

#### 高清单次抓取：`POST /api/scope/capture`（新增）

取一帧**原始记录**：读取示波器已开启的全部通道（停采后最多 10 万点 / 50 MSa/s，20 ns/点）。
用于截图、报告或需要比实时回读（约 6.25 万点 / 31 MSa/s）更细的瞬时波形。

| 字段 | 必填 | 说明 |
|---|---|---|
| `dev` | ✔ | 示波器 id |
| `max_points` | | 每通道点数上限；默认 `0` = 不压缩返回全部原始点；`>1` 按 min/max 包络压缩 |

行为：

- **运行中（RUN）**：先 `:STOP` → 逐通道读原始记录 → 读完自动 `:RUN` 恢复（约 0.3–0.5 s；期间仪器屏幕会闪一下，可能错过一次触发）。`was_run=true`、返回的 `run=true`。
- **已停止（STOP 或单次触发后）**：直接读当前冻结的记录，不改变运行状态（`was_run=false`、`run=false`）。
- 全程独占该示波器的 USB 链路（`Dev.io`），界面采集线程排队等待；同时刷新 `/api/status` 的 `wave`（停采状态下为 2400 桶高清包络）、`channels` 测量值与 `run`。
- 报错（400）：未连接 / 不是示波器 / 没有开启的通道 / `max_points` 非整数。

返回（节选）：

```json
{
  "ok": true, "dev": "d3", "was_run": true, "run": true,
  "tdiv": 0.0002, "tpos": 0.0, "trig": 1.0875, "srate": 500000000.0, "ts": 1798040100.2,
  "channels": {
    "1": {"dev": "d3", "ch": 1, "fresh": true, "x0": -0.001, "dx": 2e-08,
          "n": 100000, "n_original": 100000, "t_end": 0.00099998,
          "vdiv": 1.0, "off": 0.0, "tdiv": 0.0002, "trig": 1.0875,
          "srate": 500000000.0, "run": true,
          "vpp": 0.2814, "vavg": -0.0009, "freq": 81800.0, "downsampled": false,
          "y": [ ... ]},
    "2": { ... }
  }
}
```

每个通道的字段与 `GET /api/scope/wave` 完全一致（压缩规则相同：`downsampled=true` 时相邻两元素为同一时间桶的 min/max）。

> 界面「高清截图」按钮即调用本接口：`max_points=0` 取原始记录 → 浏览器端按 3000×1800 重绘栅格/读数/波形 → 另存为 PNG（桌面版弹系统另存为对话框）。

### 5.5 `GET /api/record/data?id=<id>`（新增）

取一条记录（录制中或已停止待导出）的采样数据。导出（`record/export`）或丢弃后记录即消失，此接口返回 400。

| 字段 | 说明 |
|---|---|
| `id, dev, role, t0, t1, interval, path, count, status` | `status`: `recording`（录制中）或 `stopped`（已停止、待导出） |
| `channels, outputs` | 与 `record/start` 一致 |
| `columns` | 列名：`["t", "CH1_电压_V", "CH1_电流_A", "CH1_功率_W", …]`；负载为 `["t","电压_V","电流_A","功率_W","工作模式","设定值"]` |
| `rows` | 每行与 `columns` 一一对应：`t` 为 epoch 秒；`工作模式` 为字符串（如 `"CC"`） |

示例：

```json
{
  "id": 1, "dev": "d1", "role": "power", "status": "stopped",
  "interval": 0.8, "t0": 1798040210.5, "t1": 1798040213.1, "count": 3,
  "channels": [1], "outputs": [{"chs": [1], "series": false, "label": "CH1"}],
  "path": "C:\\tmp\\rec.xlsx",
  "columns": ["t", "CH1_电压_V", "CH1_电流_A", "CH1_功率_W"],
  "rows": [[1798040210.9, 5.001, 0.102, 0.510], [1798040211.7, 5.002, 0.101, 0.505], …]
}
```

### 5.6 `POST /api/connect`

| 字段 | 必填 | 说明 |
|---|---|---|
| `dev` | ✔ | 设备 id |
| `port` | | 串口名（如 `COM3`）或示波器 `USB`（空串 = 按型号默认 VID:PID 找）；`sim=true` 时忽略 |
| `baud` | | 波特率，默认 9600（示波器忽略） |
| `sim` | | `true` 使用模拟设备（不需要硬件，用于联调/演示） |
| `safe_start` | | 默认 `true`：连接后先关电源输出 / 关负载输入 |
| `model` | | 仅负载可改型号（`IT8511A+` / `IT8510`），其他角色忽略 |

返回完整快照；连接失败 400 `{"error": "..."}`。电源连接后会把未连接时的预置设定写入仪器（若之前 `/api/power/set` 过）。

### 5.7 `POST /api/disconnect` — `{dev}`

断开并释放驱动；电源/负载输出先被关闭。返回快照。

### 5.8 `POST /api/power/set` — `{dev, ch, v?, i?}`

| 字段 | 说明 |
|---|---|
| `dev` | 电源 id |
| `ch` | 1 / 2 / 3 |
| `v` | 电压设定（V），范围 `0 ~ MAX_V[ch]`（IT6302: CH1/CH2 30 V，CH3 5 V） |
| `i` | 限流设定（A），范围 `0 < i ≤ MAX_I`（3 A） |

- `v`/`i` 至少给一个；只给 `v` 时保留原限流，反之亦然。
- 未连接时：只记入预置（`/api/state` 的 `vset/iset` 立即更新），连接后自动写入仪器。
- **已连接且输出正在开启时**：本接口直接改仪器设定，输出会立刻按新设定变化 —— 若希望「先关输出再改」，请先调 `/api/power/output {on:false}`（界面就是这样做的）。
- 返回快照。

### 5.9 `POST /api/power/output` — `{dev, ch?, on}`

`ch` 省略或 `null` → 同时作用于 3 路。`on`: `true/false`。返回快照。

### 5.10 `POST /api/load/set` — `{dev, mode, value}`

`mode`: `CC` | `CV` | `CR` | `CW`；`value` 范围取自负载 `range`：
CC `(0, max_i]`、CV `(0, max_v]`、CW `(0, max_p]`、CR `[0.01, max_r]`。
**若负载输入当前开启，会先自动关输入**（`on` 变 `false`，日志提示），改完后需再次 `/api/load/input {on:true}`。返回快照。

### 5.11 `POST /api/load/input` — `{dev, on}` → 快照。

### 5.12 `POST /api/scope/action` — `{dev, action}`

| `action` | 作用 |
|---|---|
| `run` | 连续采集 |
| `stop` | 停止采集（冻结）。之后快照 `wave` 自动改用原始记录的高密度包络（2400 桶，见 5.3） |
| `single` | 单次触发采集（触发后自动停止） |
| `auto` | 自动设置（Auto，会占约 1.2 s，并重置测量槽位） |
| `ch1` / `ch2` | 切换该通道显示（开↔关） |
| `rate:fast` / `rate:mid` / `rate:slow` / `rate:pause` | 后台回读节流：0 / 0.35 / 1.0 / 86400 s；`pause` 即暂停回读（不打扰仪器屏幕） |

返回快照。未知 action → 400。

### 5.13 `POST /api/estop` — `{}`

立即关闭所有电源输出与负载输入，停止正在进行的扫描。返回快照。用于异常/收尾。

### 5.14 `POST /api/shutdown` — `{}`（新增）

先急停（关输出/输入）、断开并释放串口、删除 `api.json`，约 0.4 s 后进程退出。响应先返回：

```json
{"ok": true, "shutting_down": true, "app_version": "0.0.9"}
```

> 自动化脚本结束时应调用它（或至少先 `estop`），否则硬杀进程时仪器输出可能保持开启。

### 5.15 `POST /api/limits` — `{max_v?, max_i?, max_p?, auto_trip?}`

软件保护（由 0.8 s 轮询线程检查）：

- `max_p`（默认 150 W）：负载开启且实测功率 `p > max_p` → 脱扣；
- `max_i`（默认 3 A）：电源某通道开启且实测电流 `i > max_i × 1.02` → 脱扣；
- 脱扣动作 = 关闭**所有**电源输出与负载输入；`auto_trip: false` 可关闭自动脱扣（仍会记录 `limits` 值）。
- `max_v` 目前仅保存、不参与自动脱扣（限压由各型号 `MAX_V` 与设定校验保证）。

返回快照。

### 5.16 仪器清单

- `POST /api/instrument/add` `{role?, model?}`：`role` = `power` | `load` | `scope`；`model` 省略取该角色第一个。新设备命名「电源 N / 负载 N / 示波器 N」，id 为 `d{递增序号}`（从 `/api/state` 里找）。返回快照。
- `POST /api/instrument/remove` `{dev}`：移除设备（运行中的扫描若涉及它会停止）。
- `POST /api/instrument/reorder` `{ids: [...]}`：按给定顺序重排（必须恰好是当前全部 id）。

### 5.17 IV 扫描

`POST /api/sweep/start`

| 字段 | 说明 |
|---|---|
| `type` | `"load"`：负载电流扫描（电源恒压），或 `"psu"`：电源电压扫描（负载恒流） |
| `pdev, ldev` | 电源 / 负载设备 id（都必须已连接） |
| `ch` | 电源通道（1..3） |
| `dwell_ms` | 每点停留毫秒（默认 400，最小 50） |
| `safe_end` | 默认 `true`：结束/中断后关电源输出与负载输入 |
| type=load | `v_fixed`（电源电压）、`start`（起始电流 A）、`end`（终止电流 A）、`step`（步进 A）、`i_limit`（电源限流 A） |
| type=psu | `start`（起始电压 V）、`end`（终止电压 V）、`step`（步进 V）、`i_load`（负载恒流 A）、`i_limit`（电源限流 A） |

- 异步执行；进度看 `/api/state` 的 `sweep`；点数据在 `/api/status` 的 `sweep.points`（`{set, v, i, p, vpsu, ipsu}`）；CSV 下载 `GET /api/export.csv?role=sweep`。
- 同一时间只能一个扫描（否则 400「已有扫描任务在运行」）。
- `POST /api/sweep/stop` `{}`：请求停止（异步，看 `sweep.running` 变 false）。

### 5.18 记录（电源 / 负载）

- `POST /api/record/start`：`{dev, channels?, path?, outputs?, interval?}`
  - `dev`：电源或负载 id（**示波器不支持**，400）。
  - `channels`：电源通道数组如 `[1, 2]`；负载忽略。省略时电源取 `outputs` 或全部通道。
  - `outputs`：可选，组合输出定义 `[{chs:[1,2], series:true, label:"CH1+CH2"}]`（用于串联/并联组合记录）。
  - `path`：`.xlsx` 路径（目录不存在会自动建）；省略 → 当前目录 `{设备名}记录_{时间}.xlsx`。所给路径已被其他记录占用 → 400。
  - `interval`：采样间隔秒，钳制在 `[0.8, 3600]`（默认 0.8）。采样点来自轮询线程（与 `/api/state` 的 `v/i/p` 同源）。
  - 返回：`{id, t0, path, interval, channels, recordings}`
- `POST /api/record/stop` `{id}` → `{stopped: true, id, path, count, dev}`（转入 `pending`，数据保留，可导出或 `record/data` 读取）
- `POST /api/record/export` `{id, overview?, chart?}` → `{ok: true, path, count, overview, chart}`，写出 xlsx（概览/数据/曲线图）；文件被 Excel 占用 → 400。导出后记录释放。
- `POST /api/record/discard` `{id}` → `{ok: true}`
- `GET /api/record/data?id=`（新增，见 5.5）

> 当前每条记录只绑**一台**设备；多仪器联合记录请为每台各开一条（`record/start` 可并发多条），或直接由外部系统轮询 `/api/state` 自行入库。

### 5.19 其他

- `GET /api/ports` → `{ports: ["COM3", …], has_serial: true}`（自动找串口用）
- `GET /api/export.csv?role=sweep` → `text/csv`（UTF-8 BOM），文件名在 `Content-Disposition`
- `POST /api/selftest` `{dev}` → `{ok, lines: ["*IDN? → …", …], error}`
- `POST /api/history/clear` `{}` → 清空缓存历史
- `GET /api/fs/list?path=` → `{path, parent, dirs: [...]}`；`POST /api/fs/mkdir` `{path}` → `{ok, path}`
- `POST /api/update/check` `{}` → `{latest, available, assets, html_url, …}`；`/api/update/download` 会拉起安装器/替换便携版，自动化场景勿用

---

## 6. 典型自动化流程（Python / 无第三方依赖）

```python
import json, os, time, urllib.request

def find_api():
    """从 api.json 找到正在运行的 Lab Console。"""
    p = os.path.join(os.environ.get("APPDATA", ""), "LabConsole", "api.json")
    info = json.load(open(p, encoding="utf-8"))
    return info["url"].rstrip("/")

BASE = find_api()
def call(path, body=None, timeout=15):
    req = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def wait_until(fn, timeout=10, interval=0.2):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v: return v
        time.sleep(interval)
    raise TimeoutError("等待超时")

# 1) 握手 & 连接（有硬件传 port，无硬件 sim=True）
info = call("/api/info")
devs = {d["role"]: d["id"] for d in info["devices"]}   # 默认 d1/d2/d3
call("/api/connect", {"dev": devs["power"], "port": "COM3", "baud": 9600})
call("/api/connect", {"dev": devs["load"],  "port": "COM4", "baud": 9600})
call("/api/connect", {"dev": devs["scope"], "port": "USB"})

# 2) 设定并开启输出（先设后开；若输出已开，先关再改）
call("/api/power/set", {"dev": devs["power"], "ch": 1, "v": 5.0, "i": 0.5})
call("/api/power/output", {"dev": devs["power"], "ch": 1, "on": True})
call("/api/load/set", {"dev": devs["load"], "mode": "CC", "value": 0.2})
call("/api/load/input", {"dev": devs["load"], "on": True})

# 3) 等输出稳定：轮询 /api/state（轻量、约 2KB）
def steady():
    st = call("/api/state")
    p = [d for d in st["devices"] if d["role"] == "power"][0]["channels"]["1"]
    l = [d for d in st["devices"] if d["role"] == "load"][0]
    return st if (p["on"] and abs(p["v"] - 5.0) < 0.05 and l["i"] > 0.1) else None
st = wait_until(steady, timeout=10)
print("电源:", p_now := [d for d in st["devices"] if d["role"] == "power"][0]["channels"]["1"])

# 4) 取示波器一帧波形（全量点；要省流量加 max_points=2000）
w = call(f"/api/scope/wave?dev={devs['scope']}&ch=1&fresh=1")
print("波形点数", w["n"], "Vpp", w["vpp"], "频率", w["freq"], "时基", w["tdiv"])

# 5) 记录 30 秒并取 JSON 数据
rec = call("/api/record/start", {"dev": devs["power"], "channels": [1], "interval": 1.0, "path": ""})
time.sleep(30)
call("/api/record/stop", {"id": rec["id"]})
data = call(f"/api/record/data?id={rec['id']}")      # rows: [[t, v, i, p], ...]
print("采集到", data["count"], "行")
call("/api/record/export", {"id": rec["id"], "overview": True, "chart": True})

# 6) 收尾：先急停，再退出
call("/api/estop", {})
call("/api/shutdown", {})
```

---

## 7. 安全与可靠性提示

- 该 API **没有鉴权**，只绑定 `127.0.0.1`：本机任何进程都能控制仪器。不要用 `--host 0.0.0.0` 暴露到不可信网络。
- 自动化脚本必须自己兜底：主流程包 `try/finally`，`finally` 里调 `/api/estop`（或逐个关输出）；进程异常退出不会自动关输出（只有正常关闭窗口 / `/api/shutdown` 会先急停）。
- 软件保护（`/api/limits`）是第二道防线：负载功率超 `max_p`、电源电流超 `max_i×1.02` 会自动脱扣并留下 `alerts` 记录；但它依赖 0.8 s 轮询，不是硬实时。
- 关键操作顺序：**先设定 → 再开输出**；改设定前建议先关输出（`/api/power/set` 直接改会使输出立即变化；`/api/load/set` 自动关输入）。
- 扫描（`/api/sweep/start`）与示波器现场抓取互斥：扫描中 `busy=true`，`/api/scope/wave` 会等到扫描结束才返回（或先 `sweep/stop`）。
- `interval` / 轮询最快 0.8 s（`POLL_INTERVAL`）；示波器测量 `freq` 约 1.2 s 更新一次；`/api/scope/wave?fresh=1` 单次 0.25–0.5 s。

---

## 8. 已知限制 / 后续可扩展

1. 示波器参数细调（时基、V/div、偏置、触发源/边沿/电平、单次触发条件）暂无 API —— 目前用 `auto` 或面板旋钮；建议外部系统从 `/api/scope/wave` 读回 `tdiv/vdiv/off/trig` 后按实际档位做换算。
2. 示波器记录/导出不支持（`record_start` 返回 400）；波形数据走 `/api/scope/wave`，逐帧落库由外部系统完成。
3. 无事件推送（SSE/WebSocket）；用 `/api/state` 轮询 + `alerts` 判断异常。
4. 无鉴权、无 TLS；如需跨机调用请自行加本地代理并限制访问。
5. 无内置序列引擎（多仪器时序/判定）—— 该层属于外部编排系统或未来软件内「自动化测试」模块；内部调用可直接用 Python API（见 `docs/API_PYTHON.md`）。
6. 控制类接口返回完整快照（20 KB+），批量操作时建议忽略响应体、用 `/api/state` 复查。
7. `/api/status` 的 `history` 只保留最近 2 万条（约 4.4 小时 @0.8 s）且降采样到 360 点；长期数据请用记录或外部存储。
