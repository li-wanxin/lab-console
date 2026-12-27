# Lab Console MCP 服务（stdio）

把 Lab Console 的本机 HTTP API 包装成 [MCP（Model Context Protocol）](https://modelcontextprotocol.io/)
工具，让 AI 客户端（Claude Desktop、Cursor、WorkBuddy 等）可以直接控制电源、负载、示波器并读取数据。

- 服务文件：`mcp_server.py`（**零第三方依赖**，仅 Python 标准库；单文件可拷走）
- 回归测试：`tools/test_mcp.py`（`python tools/test_mcp.py`）
- 相关文档：[`docs/API.md`](API.md)（底层 HTTP 接口）、[`docs/API_PYTHON.md`](API_PYTHON.md)（软件内调用）

---

## 1. 架构与前置条件

```
AI 客户端 ──(stdio: 换行分隔的 JSON-RPC 2.0)──> mcp_server.py ──(HTTP 127.0.0.1)──> Lab Console
                                                                                  （桌面版 / --headless）
```

- MCP 服务**不直接碰硬件**，所有操作转发给正在运行的 Lab Console 的 HTTP API，因此：
  - **Lab Console 必须先启动**（桌面窗口版，或无窗口 `LabConsole.exe --headless --port 8765` /
    `python desktop.py --headless --port 8765` / `python app.py --port 8765 --no-browser`）。
  - 服务地址自动发现：`--url` 参数 > 环境变量 `LAB_CONSOLE_URL` > `api.json`（桌面版启动时写入
    `%APPDATA%\LabConsole\api.json`）> `LAB_CONSOLE_PORT` > 默认 `http://127.0.0.1:8765`。
  - 客户端断开或重启 `mcp_server.py` 不影响 Lab Console 与仪器状态。
- 软件**没有启动**时调用工具不会崩：返回 `isError: true` 并附启动提示。
- 只建议本机使用：与 HTTP API 一样仅绑定回环地址、**无鉴权**。

---

## 2. 客户端配置

通用方式（任何支持 stdio MCP 的客户端）：**命令 = Python 解释器，参数 = `mcp_server.py` 路径**。

```json
{
  "mcpServers": {
    "lab-console": {
      "command": "C:/Users/liwanxin/.workbuddy/binaries/python/versions/3.14.3/python.exe",
      "args": [
        "C:/Users/liwanxin/WorkBuddy/2026-10-28-22-40-24/itech-bench/mcp_server.py"
      ]
    }
  }
}
```

- **WorkBuddy**：写入用户级 `~/.workbuddy/mcp.json` 的 `mcpServers`，或在「连接器管理 → 自定义连接器」里
  添加后点「信任」；重启会话生效。
- **Claude Desktop**（Windows）：`%APPDATA%\Claude\claude_desktop_config.json` 的同结构 `mcpServers`。
- **Cursor**：`~/.cursor/mcp.json` 同结构。
- 若固定了端口或使用另一实例，给 `args` 追加 `"--url", "http://127.0.0.1:8765"`；
  调试时加 `"--debug"`（JSON-RPC 往来日志打到 stderr，不影响协议通道）。
- Python 要求 3.9+（本机为 3.14），**不需要** `pip install mcp`，也不需要 pyserial 等（那些只在 Lab Console 那边需要）。
- 只装了安装版 `LabConsole.exe` 时，同样可从仓库拷出单个 `mcp_server.py` 配合任意 Python 3 使用。

启动自检：

```bash
python mcp_server.py --help
python tools/test_mcp.py
```

---

## 3. 传输与协议

- **传输**：stdio。客户端→服务：stdin 每行一个 JSON-RPC 2.0 消息；服务→客户端：stdout 每行一个响应（UTF-8，`\n` 分隔）。
  服务自身日志只在 `--debug` 时写 stderr，**stdout 不输出任何非协议内容**。
- **协议版本协商**：支持 `2025-06-18`（默认）、`2025-03-26`、`2024-11-05`；客户端传哪个就回显哪个，未知版本回落到
  `2025-06-18`。
- **支持的方法**：

| 方法 | 说明 |
|---|---|
| `initialize` | 返回 `protocolVersion`、`capabilities.tools`、`serverInfo{name:"lab-console", version}`、`instructions`（中文用法摘要） |
| `notifications/initialized` 等 `notifications/*` | 通知，无响应 |
| `ping` | 返回 `{}` |
| `tools/list` | 返回 28 个工具（全部一次性返回，无分页） |
| `tools/call` | 调工具；返回 `content[]` + `structuredContent`，失败时 `isError: true` |
| `resources/list` / `prompts/list` | 返回空数组（未提供资源/提示词，仅为兼容部分客户端） |
| `logging/setLevel` | 空操作，返回 `{}` |

- **错误分层**：
  - JSON-RPC 协议错误：未知方法 `-32601`、未知工具 `-32602`、坏 JSON `-32700`（`id: null`）、非法请求 `-32600`；
  - 工具执行错误（参数缺失、量程超限、设备未连接、服务不可达、HTTP 400…）：**不是**协议错误，而是 `result.isError = true`，
    `content[0].text` 为 `{"ok": false, "error": "…", "http_status": 400?}`，AI 可读后自行纠正重试。
- 消息**顺序处理**：一次工具调用未返回前，后续请求排队（与 HTTP API 的 `Bench.lock` 串行语义一致）。
  慢调用：`lab_connect`（串口/扫描）、`lab_scope_wave`（`fresh=true` 约 0.25–0.5 s）、`lab_sweep_start`（立即返回，扫描后台跑）。

### 工具返回格式

```json
{
  "content": [{"type": "text", "text": "{\"ok\": true, ...}"}],
  "structuredContent": {"ok": true, "...": "..."},
  "isError": false
}
```

- `structuredContent` 与 `text` 解析出的对象**完全相同**（`text` 是它的 JSON 字符串），两种读法的客户端都能用；
  文本始终是紧凑 JSON（`ensure_ascii=False`）。
- **快照裁剪**：控制类工具底层返回 20 KB+ 全量快照（含 `history`/`recent`/`wave`/`models`…），MCP 层会裁成
  `/api/state` 同级（保留 `devices`（示波器去掉 `wave`）、`limits`、`sweep` 摘要、`recordings`、`pending`、`alerts`…）。
  需要历史曲线或扫描点时请用 `lab_status` / `lab_sweep_status`。
- `lab_scope_wave` / `lab_scope_capture` 默认 `max_points=1000`，用一个响应塞下波形；要原始点请显式传 `max_points: 0`
  （运行中约 62 500 点 / 停采最多 100 000 点，文本会到几 MB，非必要别用）。

---

## 4. 工具总览（28 个）

| 工具 | 作用 | 对应 HTTP 接口 | 标注 |
|---|---|---|---|
| `lab_info` | 握手/探活，取版本与设备 id | `GET /api/info` | 只读 |
| `lab_state` | 轻量实时状态（约 2 KB），轮询首选 | `GET /api/state` | 只读 |
| `lab_status` | 全量快照（含历史/波形/扫描点，大） | `GET /api/status` | 只读 |
| `lab_ports` | 列出本机串口 | `GET /api/ports` | 只读 |
| `lab_selftest` | 仪器通信自检（`*IDN?` 等） | `POST /api/selftest` | 写 |
| `lab_connect` | 连接设备（串口 / USB / 模拟） | `POST /api/connect` | 写 |
| `lab_disconnect` | 断开设备（先关输出/输入） | `POST /api/disconnect` | 写 |
| `lab_device_add` | 新增设备 | `POST /api/instrument/add` | 写 |
| `lab_device_remove` | 移除设备 | `POST /api/instrument/remove` | **破坏性** |
| `lab_device_reorder` | 重排设备清单 | `POST /api/instrument/reorder` | 写 |
| `lab_power_set` | 电源电压/限流设定（未连接=预置） | `POST /api/power/set` | 写 |
| `lab_power_output` | 电源输出开关（单通道或全部） | `POST /api/power/output` | **破坏性** |
| `lab_load_set` | 负载模式与值（CC/CV/CR/CW） | `POST /api/load/set` | 写 |
| `lab_load_input` | 负载输入开关 | `POST /api/load/input` | **破坏性** |
| `lab_scope_action` | 示波器 run/stop/single/auto/通道/回读频率 | `POST /api/scope/action` | 写 |
| `lab_scope_wave` | 取一帧示波器波形 | `GET /api/scope/wave` | 只读 |
| `lab_scope_capture` | 高清单次抓取（原始记录；运行中短暂停采后自动恢复 RUN） | `POST /api/scope/capture` | 写 |
| `lab_sweep_start` | 启动 IV 扫描（异步） | `POST /api/sweep/start` | 写 |
| `lab_sweep_stop` | 停止扫描 | `POST /api/sweep/stop` | **破坏性** |
| `lab_sweep_status` | 扫描进度 + 点数据 | `GET /api/status` → `sweep` | 只读 |
| `lab_record_start` | 开始记录采样（电源/负载） | `POST /api/record/start` | 写 |
| `lab_record_stop` | 停止记录（转待导出） | `POST /api/record/stop` | 写 |
| `lab_record_data` | 取记录数据 JSON（录制中/已停止） | `GET /api/record/data` | 只读 |
| `lab_record_export` | 导出 xlsx（概览/曲线可关） | `POST /api/record/export` | 写 |
| `lab_record_discard` | 丢弃待导出记录 | `POST /api/record/discard` | **破坏性** |
| `lab_estop` | 急停：关全部输出/输入、停扫描 | `POST /api/estop` | **破坏性** |
| `lab_limits_set` | 软件保护限值与自动脱扣 | `POST /api/limits` | 写 |
| `lab_shutdown` | 急停后退出 Lab Console 程序 | `POST /api/shutdown` | **破坏性** |

> 标注写在 `tools/list` 的 `annotations` 里：只读 = `readOnlyHint: true`；写 = `destructiveHint: false`；
> 破坏性 = `destructiveHint: true`；全部 `openWorldHint: false`（只操作本机设备）。
> 标「破坏性」表示会改变输出/输入状态、不可撤回或终止程序，客户端可据此要求用户确认。

---

## 5. 工具详解

> 所有工具参数均为可选对象属性，标 **必填** 的必须给；布尔参数也接受 `"true"/"false"/1/0` 字符串/数字
> （由服务端兼容转换，但按 schema 传布尔最稳妥）。省略的可选参数使用后端默认值。

### 5.1 信息 / 状态

**`lab_info`**（无参数）→ `/api/info` 原样：`ok, app_version, api_version, pid, started, uptime, host, port,
devices[{id, role, name, model, connected, sim}], docs`。不触发仪器通信。

**`lab_state`**

| 参数 | 类型 | 说明 |
|---|---|---|
| `watch` | string | 可选。示波器 id（如 `d3`）：触发后台连续采集，2.5 s 内需持续带 `watch` 才保持。只取波形请用 `lab_scope_wave` |

返回：`ts, app_version, api_version, devices[], limits, sweep{running,type,progress,total,message},
busy, buffered, recordings[], pending[], alerts[]`。devices 里：电源 `channels{"1":{vset,iset,on,v,i,p}}`、
负载 `mode/level/on/v/i/p/range`、示波器 `channels{"1":{vpp,freq,vavg,vrms,vmax,vmin,on}}/run/scope{tdiv,tpos,trig,srate,fps,frame,frame_ms,tmode,tref,trig_mode,trig_src,trig_slope,trig_sweep,trig_status,trig_holdoff,trig_nrej,trig_hf,acq_type,acq_mode,acq_points,overload,ch{"1":{vdiv,off,coupling,probe,bw,invert,imp},"2":{...}}}`（`vpp`/`freq` 仪器直读可为 null；其余本机波形计算）
（**不含 wave**）。未连接时也能用 `lab_power_set` 预置 `vset/iset`。

**`lab_status`**

| 参数 | 类型 | 说明 |
|---|---|---|
| `watch` | string | 同上 |

在 `lab_state` 基础上多 `history`（≤360 条降采样）、`recent`（最近 ≤200 条原始）、`models`、`model_specs`、
`update`、`ports`、`has_serial`，以及每台示波器的 `wave`（绘图缓存）和完整 `sweep.points`。体积大，AI 少用。

**`lab_ports`**（无参数）→ `{ports: ["COM3", …], has_serial: true}`。

**`lab_selftest`** — `{dev}` 必填 → `{ok, lines: ["*IDN? → …"], error}`。

### 5.2 设备管理

**`lab_connect`**

| 参数 | 类型 | 说明 |
|---|---|---|
| `dev` | string 必填 | 设备 id |
| `port` | string | 串口名（如 `COM3`）或示波器 `"USB"`；`sim=true` 时忽略 |
| `baud` | int | 波特率，默认 9600（示波器忽略） |
| `sim` | bool | `true` = 模拟设备，无需硬件 |
| `safe_start` | bool | 默认 `true`：连接后先关电源输出 / 负载输入 |
| `model` | string | 仅负载可改型号：`IT8511A+` / `IT8510` |

- 电源在未连接期间用 `lab_power_set` 预置的电压/限流，**连接时会自动写入仪器**（不被仪器默认值覆盖）。
- 连接失败返回 `isError` + 中文原因（端口被占、找不到 USB 设备…）。

**`lab_disconnect`** — `{dev}` 必填。断开前先关输出/输入。

**`lab_device_add`** — `{role?: "power"|"load"|"scope", model?}`；新设备 id 形如 `d4`（从返回 `devices` 里找）。

**`lab_device_remove`** — `{dev}` 必填；涉及进行中的扫描会先停掉。

**`lab_device_reorder`** — `{ids: ["d1","d2","d3"]}` 必填，必须恰好是当前全部设备 id。

### 5.3 电源

**`lab_power_set`**

| 参数 | 类型 | 说明 |
|---|---|---|
| `dev` | string 必填 | 电源 id |
| `ch` | int 必填 | 1 / 2 / 3 |
| `v` | number | 电压（V）。IT6302：CH1/CH2 0–30，CH3 0–5 |
| `i` | number | 限流（A），0 < i ≤ 3 |

`v`、`i` 至少给一个；只给一个时另一项保持不变。**已连接且输出正开启时设定立刻生效**——要安全改档先
`lab_power_output {on:false}`。未连接时仅预置（越界仍会被拒：`isError` + "超出范围"）。

**`lab_power_output`** — `{dev, ch?, on}`。`ch` 省略 = 3 路同时；`on` 必填布尔。

### 5.4 负载

**`lab_load_set`** — `{dev, mode: "CC"|"CV"|"CR"|"CW", value: number}`（`mode` 小写也接受）。
量程：CC `(0, max_i]`、CV `(0, max_v]`、CW `(0, max_p]`、CR `[0.01, max_r]`。
**输入开启时会先自动关输入**，改完需再 `lab_load_input {on:true}`。

**`lab_load_input`** — `{dev, on}`。

### 5.5 示波器

**`lab_scope_action`** — `{dev, action}`：

| action | 作用 |
|---|---|
| `run` / `stop` | 连续采集 / 停止冻结 |
| `single` | 单次触发采集（触发后自动停止） |
| `auto` | 自动设置（约 1.2 s，重置测量槽位） |
| `ch1` / `ch2` | 切换该通道显示（开↔关） |
| `rate:fast` / `rate:mid` / `rate:slow` / `rate:pause` | 后台连续回读节流（0 / 0.35 / 1.0 / 暂停）。只影响后台采集（界面与 `lab_state` 的测量值/缓存）；`lab_scope_wave fresh=true` 不受影响 |

**`lab_scope_wave`**

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `dev` | string 必填 | — | 示波器 id |
| `ch` | int | 1 | 1 或 2 |
| `fresh` | bool | true | `true` 现场向仪器抓一帧（运行中约 0.25–0.5 s）；`false` 用采集缓存（快，可能旧；无缓存时自动抓） |
| `max_points` | int | 1000 | `>0` 做 min/max 包络压缩到 ≤ 该点数；`0` = 不压缩返回全部原始点 |

返回字段：

| 字段 | 说明 |
|---|---|
| `dev, ch, fresh, ts` | 设备、通道、是否现场抓取、时间戳 |
| `x0, dx, n` | 时间轴 `t[i] = x0 + i*dx`（秒，相对触发点）；`n = len(y)`。`x0` 是记录起点：有水平延迟时 ≠ `-5×tdiv` |
| `n_original` / `t_end` | 压缩前点数 / 压缩前最后时间 |
| `y[]` | 电压数组（V）。`downsampled=true` 时相邻两元素是同一时间桶的 (min, max) 对，桶间隔为新 `dx` |
| `downsampled` | 是否压缩 |
| `vdiv, off` | 该通道 V/div 与偏置（`off` 是屏幕中心电压） |
| `tdiv, tpos, trig, srate` | 时基 s/div、水平延迟 s（触发点到屏幕中心）、触发电平 V、仪器 ADC 采样率 Sa/s |
| `run` | 是否 RUN |
| `vpp, vavg, freq` | 通道当前测量：`vpp`、`freq` 仪器测量槽位值（测不出 0.0），`vavg` 本机按本帧波形求均值 |

- RUN 中约 62 500 点 / 31 MSa/s；停采（`stop` 或 `single` 触发完成）后为原始记录最多 100 000 点 / 50 MSa/s。
- 抓取与界面采集线程互斥（同一 USB 链路），期间界面帧率略降属正常；**不需要**界面停在示波器页。

**`lab_scope_capture`** — 高清单次抓取（`POST /api/scope/capture`）。读示波器**已开启的全部通道**的原始记录（最多 10 万点 / 50 MSa/s）。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `dev` | string 必填 | — | 示波器 id |
| `max_points` | int | 1000 | 每通道点数上限；`0` = 不压缩返回全部原始点（每通道 10 万点，文本很大） |

- 运行中会短暂 `:STOP` → 读原始记录 → 自动 `:RUN` 恢复（约 0.3–0.5 s，仪器屏幕会闪一下、可能错过一次触发）；
  已停止则直接读冻结记录、不改变状态。
- 返回：`{ok, dev, was_run, run, tdiv, tpos, trig, srate, ts, channels: {"1": 帧, "2": 帧}}`，
  每帧结构与 `lab_scope_wave` 相同（`y/x0/dx/n/n_original/vdiv/off/tpos/vpp/vavg/freq/downsampled`）。

### 5.6 IV 扫描

**`lab_sweep_start`** — 异步执行；同一时间只能一个；电源与负载都必须已连接。

| 参数 | 类型 | 说明 |
|---|---|---|
| `type` | `"load"` / `"psu"` 必填 | `load` 负载电流扫描（电源恒压）；`psu` 电源电压扫描（负载恒流） |
| `pdev` / `ldev` | string 必填 | 电源 / 负载设备 id |
| `ch` | int | 电源通道，默认 1 |
| `v_fixed` | number | **type=load 必填**：电源恒定电压（V） |
| `start` / `end` / `step` | number 必填 | 扫描起点/终点/步进（load: A；psu: V），`end > start` |
| `i_load` | number | **type=psu 必填**：负载恒流（A） |
| `i_limit` | number | 电源限流（A），默认 3 |
| `dwell_ms` | number | 每点停留毫秒，默认 400，最小 50 |
| `safe_end` | bool | 默认 `true`：结束/中断后关电源输出与负载输入 |

缺少必填项会在调用时立即报 `isError`（不会让扫描线程半途失败）。启动后用 `lab_sweep_status` 轮询。

**`lab_sweep_stop`**（无参数）— 请求停止（异步，看 `running` 变 false）。

**`lab_sweep_status`**（无参数）→ `{ts, sweep: {running, type, progress, total, message, points: [{set, v, i, p, vpsu, ipsu}]}}`。

### 5.7 记录（电源 / 负载，示波器不支持）

**`lab_record_start`**

| 参数 | 类型 | 说明 |
|---|---|---|
| `dev` | string 必填 | 电源或负载 id |
| `channels` | int[] | 电源通道，如 `[1,2]`；负载忽略；省略取 `outputs` 或全部通道 |
| `path` | string | 导出 `.xlsx` 路径（目录不存在会自动建）；省略 → 当前目录默认名 |
| `outputs` | object[] | 可选组合输出定义，如 `[{"chs":[1,2],"series":true,"label":"CH1+CH2"}]` |
| `interval` | number | 采样间隔秒（钳制 0.8–3600），默认 0.8 |

返回 `{id, t0, path, interval, channels, recordings}`。每条记录只绑一台设备，多台请各开一条。

**`lab_record_stop`** — `{id}` 必填 → `{stopped: true, id, path, count, dev}`。

**`lab_record_data`** — `{id}` 必填 → `{id, dev, role, status: "recording"|"stopped", interval, t0, t1, count,
channels, outputs, path, columns[], rows[][]}`。导出/丢弃后记录消失 → `isError`（http 400）。

**`lab_record_export`** — `{id, overview?: true, chart?: true}` → `{ok, path, count, overview, chart}`；
文件被 Excel 占用会报错；导出后记录释放。

**`lab_record_discard`** — `{id}` 必填 → `{ok: true}`。

### 5.8 安全 / 收尾

**`lab_estop`**（无参数）— 立即关闭所有电源输出与负载输入，停止进行中的扫描。

**`lab_limits_set`** — `{max_v?, max_i?, max_p?, auto_trip?}` 至少一个：
`max_p` 负载功率阈值 W（默认 150）；`max_i` 电源电流阈值 A（默认 3，实测 >1.02× 脱扣）；`max_v` 仅保存；
`auto_trip: false` 关自动脱扣。脱扣 = 关全部输出/输入。返回轻量状态（含 `limits`）。

**`lab_shutdown`**（无参数）— 先急停 → 断开设备 → 删 `api.json` → 约 0.4 s 后进程退出。
**会关掉正在运行的应用窗口/无窗口服务**，只在明确收尾退出时调用。

---

## 6. 典型 AI 工作流

以下用工具名/参数展示（实际是 `tools/call`），每一步的返回值都读 `structuredContent` 或 `content[0].text`。

### 6.1 上电测负载

```
lab_info                                      → 取设备 id：d1 电源 / d2 负载 / d3 示波器
lab_connect {dev:"d1", port:"COM3", baud:9600}
lab_connect {dev:"d2", port:"COM4"}           （无硬件：加 sim:true）
lab_power_set {dev:"d1", ch:1, v:5.0, i:0.5}
lab_power_output {dev:"d1", ch:1, on:true}
lab_load_set {dev:"d2", mode:"CC", value:0.2} → 若输入已开会自动关输入
lab_load_input {dev:"d2", on:true}
lab_state                                     → 读 d1.channels["1"].v/i/p 与 d2.v/i/p（0.8 s 刷新）
...                                           （收尾）
lab_estop                                     → 关全部输出/输入
```

### 6.2 取示波器一帧波形

```
lab_connect {dev:"d3", port:"USB"}            （无硬件：sim:true）
lab_scope_action {dev:"d3", action:"run"}
lab_scope_wave {dev:"d3", ch:1, max_points:1000}
  → {n, x0, dx, y[], vdiv, off, tdiv, vpp, vavg, freq, ...}
```

想抓「单次触发」的完整记录：`lab_scope_action {action:"single"}` → 轮询 `lab_state` 直到 `d3.run=false`
→ `lab_scope_wave {dev:"d3", ch:1, max_points:0}`（最多 10 万点 / 50 MSa/s）。

随时想要一帧高分辨率原始记录（运行中也可）：`lab_scope_capture {dev:"d3", max_points:0}` ——
读完自动恢复 RUN；界面「高清截图」按钮用的是同一个接口（`max_points=0` → 3000×1800 PNG）。

### 6.3 记录 + 导出

```
lab_record_start {dev:"d1", channels:[1], interval:0.8, path:"D:/tmp/rec.xlsx"} → id
（等待或期间做别的）lab_record_data {id:1}          → columns / rows 实时取数
lab_record_stop {id:1}                              → 转入 pending
lab_record_data {id:1}                              → status:"stopped" 仍可取
lab_record_export {id:1, chart:false}               → 写 xlsx（随后记录消失）
```

### 6.4 IV 扫描

```
lab_sweep_start {type:"load", pdev:"d1", ldev:"d2", ch:1,
                 v_fixed:5.0, start:0.1, end:0.5, step:0.1, dwell_ms:400}
loop: lab_sweep_status  → sweep.running 为 false 即结束；points[] 即结果 {set, v, i, p, vpsu, ipsu}
```

---

## 7. 安全说明

- **只绑回环地址、无鉴权**：谁能连 127.0.0.1 的 Lab Console 端口，谁就能控制真实电源输出。
  不要把端口/HTTP API 暴露到局域网或公网；MCP 服务本身也只通过 stdio 与客户端交互。
- **量程校验不能替代真实保护**：后端会按型号拒绝超量程设定（`MAX_V`/`MAX_I`、负载 `range`），
  软件保护（`lab_limits_set` 的 `max_p`/`max_i` 自动脱扣）由 0.8 s 轮询触发，存在约 1 秒延迟；
  硬件层面的过压/过流保护仍应按实验要求自行设置。
- **先关后改**：输出开启时 `lab_power_set`/`lab_load_set` 会直接生效（负载设定会先自动关输入），
  不确定时先 `lab_power_output {on:false}`。
- **收尾**：会话结束或异常时调用 `lab_estop`；需要关闭程序用 `lab_shutdown`（内部也是先急停）。
- **AI 自主决策**：建议客户端对标注 `destructiveHint: true` 的工具（输出开关、急停、删除/丢弃、shutdown）
  向用户确认后再执行；并在提示词里提醒 AI 设定值不超过被测件额定值。
- 并发：全部设备操作串行（`Bench.lock`）；`lab_connect`、扫描启动可能阻塞数秒，其它调用排队属正常。

---

## 8. 与 HTTP API 的关系 / 差异

- 覆盖范围：`docs/API.md` 里除 `update/*`、`fs/*`、`history/clear`、`export.csv` 之外的控制与读数能力全部映射为工具；
  `lab_status` / `lab_sweep_status` 仍可拿到全量快照与扫描点。未映射的接口可直接用 HTTP 调（两套可并存）。
- MCP 层额外做的事：
  1. **参数校验**：缺必填项、类型不对、`mode`/`action`/`type` 非法、`sweep` 按类型缺字段，在调用时直接报可读错误；
  2. **快照裁剪**：控制类工具不再回 20 KB+ 全量快照（`lab_limits_set` 改回轻量状态，因为全量快照不含 `limits`）；
  3. **波形默认压缩** `max_points=1000`（HTTP 默认 0 = 全点）；
  4. **服务发现**：`api.json` → 默认端口兜底 / `--url`。
- 版本字段：`serverInfo.version` 目前与 `APP_VERSION` 同步（`0.0.9`），发版时两处都要改（`app.py` 与 `mcp_server.py`）。
- 不提供：事件推送（SSE/WebSocket）→ 仍是轮询；资源/提示词（resources/prompts）；多客户端共享（每个客户端各起一个
  `mcp_server.py` 进程即可，它们都转发到同一个 Lab Console）。

---

## 9. 故障排查

| 现象 | 处理 |
|---|---|
| 工具返回「无法连接 Lab Console 服务」 | 先启动 Lab Console（桌面版或 `--headless --port 8765`）；若端口不固定，确认 `%APPDATA%\LabConsole\api.json` 存在且内容 port 对应正在运行的进程；也可显式 `--url http://127.0.0.1:<port>` |
| `api.json` 存在但连不上 | 上次进程被硬杀留下的陈旧文件；重新启动 Lab Console 覆盖它，或改用 `--url`/默认端口 |
| 客户端工具列表为空 / 服务启动即退 | 在终端跑 `python mcp_server.py --debug` 看 stderr；常见原因：`args` 里的路径含空格未正确引用、Python 路径写错、把 `--debug` 写在了路径前 |
| 调用 `lab_scope_wave` / `lab_scope_capture` 报「未连接」/「该设备不是示波器」 | 用 `lab_info` 看 `role=scope` 的 id，先 `lab_connect {dev, port:"USB", sim:true}` 可无硬件联调 |
| 示波器波长 / 编码异常 | 客户端需按 UTF-8 读写 stdio；本服务直接写 UTF-8 字节、`\n` 分隔，不依赖系统代码页 |
| `lab_record_export` 报被占用 | 关掉打开该 xlsx 的 Excel；或先 `lab_record_data` 取数 |
| 调用看似"卡住" | 串口/设备操作串行：连接失败最多等串口超时（1 s）或 USB 超时（6 s）；`lab_scope_wave fresh=true` 0.25–0.5 s；扫描本身在后台不阻塞调用 |

---

## 10. 测试与扩展

- 回归：`python tools/test_mcp.py` —— 起一个进程内模拟 Lab Console（随机端口），子进程拉起 `mcp_server.py`，
  覆盖 initialize/版本协商/通知无回包/ping/tools/list（28 个 + schema + annotations）/各类工具调用
  （预置→连接→输出→急停、负载、示波器压缩波形、记录→导出、IV 扫描、限值、设备增删重排）/参数与协议错误。
- 加新工具：在 `mcp_server.py` 里照现有样式写一个 `@_tool("lab_xxx", 描述, schema, required, hints)` 函数，
  函数里用 `CLIENT.get/post` 调 HTTP 接口即可；`tools/list` 与 `tools/call` 自动包含。新接口请同步补 `docs/API.md`。
- 本机实测（2026-12-23）：默认端口 `desktop.py --headless --port 8765` 写 `api.json` → 不带 `--url` 启动
  `mcp_server.py` → `initialize` → `tools/call lab_info/lab_state/lab_shutdown` 全部成功，shutdown 后 `api.json` 已清理。
