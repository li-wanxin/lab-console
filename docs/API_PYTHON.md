# Lab Console Python API 参考（软件内 / 脚本直调）

> 适用对象：**在 Lab Console 软件内部**做自动化测试模块（同进程调用后端），或用 Python 脚本直接驱动仪器（不经 HTTP）。
> 对应版本：v0.0.9 之后源码（`scope_wave` / `state` / `record_data` 为本次新增）。
> 外部的跨进程集成请优先看 [`docs/API.md`](API.md)（HTTP API，解耦、可被任意语言调用）。

---

## 1. 架构速览（与自动化相关的部分）

```
instruments.py   驱动层: MODELS 注册表 + 传输(SerialTransport / UsbTmcTransport) + 驱动 + 模拟器
app.py           业务层: Dev（单台设备）/ Bench（设备表、轮询、记录、扫描、保护、快照）+ HTTP Handler
recording.py     记录导出: rec_columns(rec) 列定义 + write_recording_xlsx
desktop.py       桌面壳（窗口 + pywebview 原生对话框），后端与浏览器模式共用 app.py
```

```
   HTTP Handler (ThreadingHTTPServer 每请求一线程)
        │  调 Bench 方法，返回 snapshot()/dict
        ▼
   Bench ── lock (RLock) ── 保护 devices / channels / state / history / recordings / sweep
     ├── Dev: driver, channels, state, meta, io (RLock, 串口/USB 串行)
     ├── _poll_thread  → poll_once() 每 0.8s：测所有已连接设备 → 写 state → 追加 history → 记录采样
     ├── _scope_thread → _scope_poll()：示波器独立采集（被 watch_t 控制，2.5s 无 watch 即停）
     └── sweep 线程    → _run_sweep()：IV 扫描（期间 _busy=True，示波器暂停）
```

**线程与锁约定（写自动化代码必须遵守）**

| 对象 | 说明 |
|---|---|
| `Bench.lock`（`RLock`） | 所有会改 `devices/channels/state/history/recordings/sweep` 的方法内部已自行加锁；**外部不要再在持锁时做长耗时 I/O** |
| `Dev.io`（`RLock`） | 同一台仪器的驱动调用必须串行（采集线程与 `scope_action` / `scope_wave` 共用）。设备的 `measure()` 之类已由轮询线程在锁内调用；**不要在别处绕开 Bench 直接并发调 `dev.driver`** |
| 阻塞时长 | `connect()` / `disconnect()` 持 `Bench.lock` 做串口打开与 `*IDN?`（毫秒~数秒）；`scope_action("auto")` 约 1.2 s（只持 `Dev.io`，不占 `Bench.lock`）；`scope_wave(fresh=True)` 约 0.25–0.5 s |
| 异常 | 业务错误统一抛 `instruments.InstrumentError`（中文消息），调用方捕获即可；其它异常视为内部错误 |

---

## 2. 模块入口

```python
import app                     # 导入即创建模块级单例 BENCH（含轮询线程）
from instruments import MODELS, InstrumentError, list_serial_ports
import recording
```

- `app.BENCH`：全局 `Bench` 单例，HTTP 层与前端操作的都是它。**软件内自动化模块应直接用 `app.BENCH`**。
- 也可以 `b = app.Bench()` 自建（自带轮询/示波器线程），但会多一套线程和默认设备（d1 电源 / d2 负载 / d3 示波器），仅建议在测试脚本里使用。
- 进程退出前调用 `app.shutdown()`（关所有输出 + 断开全部设备 + 清 `api.json`）。

---

## 3. `Bench` 方法一览

以下方法除特别说明外**都自行加锁**，可在任意线程调用；绝大多数返回 `snapshot()`（全量快照 dict，结构见 §5）。需要轻量状态用 `state()`。

### 3.1 设备清单

| 方法 | 签名 | 说明 |
|---|---|---|
| `add_instrument` | `(role: str, model: str\|None = None) -> dict` | 新增设备：`role` ∈ `{"power","load","scope"}`，`model` 省略取该角色第一个注册型号。返回 snapshot；新设备 id 在 snapshot 的 `devices` 末尾 |
| `remove_instrument` | `(dev_id: str) -> dict` | 移除设备（若扫描正在用会被停止） |
| `reorder_instruments` | `(ids: list) -> dict` | 按给定顺序重排（必须恰好是当前全部 id） |
| `get_dev` | `(dev_id) -> Dev` | 找不到抛 `InstrumentError("设备不存在（可能已被删除）")` |

默认清单在 `Bench.__init__` 里自建：`d1` 电源（`IT6302`）、`d2` 负载（`IT8511A+`）、`d3` 示波器（`DSOX1102G`）。ID 为递增序号（`Dev._seq`），删除后不复用。

### 3.2 连接 / 断开

| 方法 | 签名 | 说明 |
|---|---|---|
| `connect` | `(dev_id, port, baud, sim, safe_start=True, model=None) -> dict` | 连接设备。`sim=True` 用模拟器（`port` 忽略）；示波器 `port` 传 `"USB"`/`"2A8D:1797"`/`""`；`safe_start=True` 连接后先关输出（电源）/关输入（负载）；负载可传 `model` 换型号。电源连接后会把 `pending` 预置写进仪器 |
| `disconnect` | `(dev_id) -> dict` | 先关电源输出/负载输入，再释放驱动；保留 `vset/iset` |
| `_apply_power_presets` / `_power_limits` | 内部 | 未连接预置的写入与量程校验（`IT6302`: CH1/2 30 V、CH3 5 V、3 A） |

### 3.3 电源 / 负载控制

| 方法 | 签名 | 说明 |
|---|---|---|
| `power_set` | `(dev_id, ch: int, volts: float\|None, amps: float\|None) -> dict` | 设电压/限流（可只给其一）。未连接 → 记为预置（`vset/iset` 立即更新，连接后写入仪器）；已连接 → 立即 `VOLT/CURR` 写入（**若输出正开着，输出立即变化**）。范围校验：`0≤V≤MAX_V[ch]`、`0<I≤MAX_I` |
| `power_output` | `(dev_id, ch: int\|None, on: bool) -> dict` | `ch=None` → 所有通道（1,2,3）同时开/关 |
| `load_set` | `(dev_id, mode: str, value: float) -> dict` | `mode` ∈ `CC/CV/CR/CW`；范围校验见 `_check_load_range`；**若负载输入已开，会先自动关输入**（`state["on"]=False`），需再调 `load_input` |
| `load_input` | `(dev_id, on: bool) -> dict` | 负载输入开关 |
| `estop` | `() -> dict` | 停扫描 + 关所有电源输出/负载输入（急停） |

### 3.4 示波器

| 方法 | 签名 | 说明 |
|---|---|---|
| `scope_action` | `(dev_id, action: str) -> dict` | `run` / `stop` / `single` / `auto` / `ch1` / `ch2`（通道开关）/ `rate:fast\|mid\|slow\|pause`（后台回读节流 0/0.35/1.0/86400 s）。`auto` 约 1.2 s；`single` 后 `state["run"]=False` |
| `scope_wave` | `(dev_id, ch=1, fresh=True, max_points=0) -> dict` **(新增)** | 取一帧波形（见下） |
| `mark_watch` | `(dev_id) -> None` | 声明「有人在看示波器」，2.5 s 内后台持续采集（界面每 100–300 ms 调一次；外部脚本如只要 `scope_wave` 不需要调它） |

`scope_wave` 返回 dict：

```python
{
  "dev": "d3", "ch": 1, "fresh": True, "ts": 1798040100.2,
  "x0": -0.001, "dx": 3.2e-08, "n": 62500, "n_original": 62500, "t_end": 0.000999968,
  "vdiv": 1.0, "off": 0.0, "tdiv": 0.0002, "trig": 1.0875, "srate": 5e8,
  "run": True, "vpp": 0.28, "vavg": -0.0009, "freq": 81800.0,
  "y": [...], "downsampled": False,
}
```

- `fresh=True`：在 `dev.io` 锁内同步调 `drv.waveform(ch)` + `drv.scales()` + `drv.measurements()`（约 0.25–0.5 s），并同步更新 `dev.channels[ch]` 的 vpp/vavg/freq 与 `wave_view` 缓存（界面也会跟着更新）。
- `fresh=False`：直接取 `dev.state["wave"][ch]` 缓存（采集线程每帧只轮转抓**一路**，没缓存时自动退回现场抓取并把 `fresh` 置 `True`）。
- `max_points>1`：按「每桶 min/max 包络」压缩到不超过 `max_points` 点（`downsampled=True`，`dx` 变为桶间隔，`n_original` 保留原始点数）。
- 错误：设备不存在/非示波器/未连接/通道非 1|2 → `InstrumentError`。
- 与 `_scope_poll` 的关系：二者都通过 `Dev.io` 串行；抓取期间界面帧率略降属正常。

### 3.5 状态 / 快照

| 方法 | 签名 | 说明 |
|---|---|---|
| `state` | `() -> dict` **(新增)** | **轻量快照**（约 2 KB）：`{ts, app_version, api_version, devices, limits, sweep{running,type,progress,total,message}, busy, buffered, recordings, pending, alerts(最近10条)}`；示波器设备去掉 `wave` 字段。自动化轮询用这个 |
| `snapshot` | `() -> dict` | 全量快照（界面用）：在 `state` 基础上加 `history`（≤360 条降采样）、`recent`（≤200 条原始）、`update`、`models`、`model_specs`、`ports`、`has_serial`；`sweep` 含 `points`；示波器 `devices[].wave` 含绘图缓存 `{ch1:{y,x0,dx,dx0,n0,vdiv,off}, ch2:…}` |
| `poll_once` | `() -> None` | 轮询线程一次迭代（测所有已连接设备 → 写 `state` → 追加 `history` → 推进记录采样 → `_safety_check`）。**一般不要手动调** |
| `log` | `(level: str, text: str) -> None` | 写日志到 `alerts`（`level`: info/ok/warn/error），最新的在前 |

### 3.6 记录（power / load；scope 不支持）

| 方法 | 签名 | 说明 |
|---|---|---|
| `record_start` | `(dev_id, channels: list, path: str, outputs: list\|None = None, interval: float\|None = None) -> dict` | 开始记录；返回 `{id, t0, path, interval, channels, recordings}`。`channels` 如 `[1,2]`；`outputs` 用于组合记录 `[{chs:[1,2], series:true, label:"…"}]`；`path` 空 → 自动命名，非 `.xlsx` 自动补后缀；`interval` 钳制 `[0.8, 3600]`。示波器 → `InstrumentError("示波器暂不支持记录导出…")` |
| `record_stop` | `(rid: int) -> dict` | 停止采样，转入 `pending_exports` 等待导出；返回 `{stopped, id, path, count, dev}` |
| `record_export` | `(rid: int, overview=True, chart=True) -> dict` | 写 `.xlsx`（概览/数据/曲线图），成功后从 pending 移除；返回 `{ok, path, count, overview, chart}`；文件被占用会抛带说明的 `InstrumentError` |
| `record_discard` | `(rid: int) -> dict` | 丢弃 pending 记录 |
| `record_data` | `(rid) -> dict` **(新增)** | 取记录数据（录制中 / 已停止均可）：`{id, dev, role, channels, outputs, interval, t0, t1, path, count, status, columns, rows}`；`status` = `recording`/`stopped`；`columns` 由 `recording.rec_columns(rec)` 生成，`rows` 第一列是时间戳（epoch 秒） |

### 3.7 扫描

| 方法 | 签名 | 说明 |
|---|---|---|
| `start_sweep` | `(cfg: dict) -> dict` | 异步启动（后台线程）。`cfg` 见 `docs/API.md` §5.17；要求电源/负载均已连接，且当前不在扫描（`_busy`） |
| `stop_sweep` | `() -> dict` | 置停止事件（异步生效） |
| `sweep_csv` | `() -> str` | 当前扫描结果 CSV 文本 |
| `export` | `(role: str) -> tuple[str, str]` | `role=="sweep"` → (文件名, CSV 文本)；其他抛 `InstrumentError` |

扫描期间 `_busy=True`：`_scope_loop` 暂停采集（见 `_scope_loop` 开头判断）。建议外部不要依赖扫描期间的示波器数据。

### 3.8 其他

| 方法 | 说明 |
|---|---|
| `selftest(dev_id) -> dict` | 逐条查询自检，返回 `{ok, lines, error}` |
| `update_check() -> dict` | 同步查 GitHub 最新版（`{latest, available, assets, html_url, …}`） |
| `update_download() -> dict` | 拉起更新（安装版/便携版）；自动化场景不用 |
| `shutdown()`（模块函数） | 急停 + 断开全部设备（见 `app.shutdown`） |

---

## 4. `Dev` 对象

`Bench.devices: dict[str, Dev]`，每个 `Dev`：

| 属性 | 类型 | 说明 |
|---|---|---|
| `id / role / model / name` | str | `role` ∈ `power` / `load` / `scope` |
| `driver` | 驱动实例 \| `None` | 未连接为 `None`；驱动见 `instruments.py`（IT6302 / IT8511APlus… / DSOX1102G / Sim*） |
| `io` | `RLock` | 设备 I/O 串行锁（见 §1） |
| `meta` | dict | `{connected, sim, port, baud, idn, error}` |
| `channels` | 按角色 | 电源：`{1..3: {vset, iset, on, v, i, p}}`；示波器：`{1..2: {vpp, freq, vavg, vrms, vmax, vmin, on}}`（`vpp`/`freq` 仪器直读、测不出为 `None`；其余本机按当前帧波形算）；负载：`None` |
| `range` | dict \| None | 负载量程 `{max_v, max_i, max_p, max_r}` |
| `state` | dict \| None | 电源 `None`；负载 `{mode, level, on, v, i, p}`；示波器 `{run, wave{1|2: {y,x0,dx}}, wave_view{ch1,ch2}, fps, scales{...}, rot, meas_t, frame, frame_ms, frame_gap, watch_t}`。`scales` 含 `tdiv/tpos/trig/srate/trig_sweep/acq_running/trig_status/overload/tmode/tref/trig_mode/trig_src/trig_slope/trig_holdoff/trig_nrej/trig_hf/acq_type/acq_mode/acq_points/ch{1,2:{vdiv,off,on,coupling,probe,bw,invert,imp}}`（动态项每帧读，静态项 1 s 刷新） |
| `pending` | dict | 电源未连接时的预置 `{ch: {v, i}}` |

方法：

- `payload() -> dict`：单台设备的对外状态（即 `/api/state` 里 `devices[]` 的元素结构）。
- `sample() -> dict`：历史采样点结构 —— 电源 `{ch1:[v,i,p], ch2:…, ch3:…}`；负载 `{load:[v,i,p], lset:[mode, level]}`；示波器 `{scope: {ch1:[vpp,freq], ch2:…}}`。
- `_build_wave_view(ch) -> dict | None`：把 `state["wave"][ch]` 的原始波形压成界面绘图用（700 桶 min/max 包络 + 元数据）；`scope_wave` 返回的是**原始点**，不是这个。

---

## 5. 快照 / 状态数据结构（`state()` 与 `snapshot()` 共用部分）

```python
# /api/state 或 Bench.state()
{
  "ts": 1798040000.1,
  "app_version": "0.0.9",
  "api_version": 1,
  "devices": [ DevicePayload, ... ],
  "limits": {"max_v": 30.0, "max_i": 3.0, "max_p": 150.0, "auto_trip": True},
  "sweep": {"running": False, "type": "load", "progress": 0, "total": 0, "message": ""},
  "busy": False,
  "buffered": 1234,
  "recordings": [{"id": 1, "dev": "d1", "role": "power", "channels": [1],
                  "outputs": [...], "interval": 0.8, "t0": ..., "path": "...", "count": 12}],
  "pending":    [{"id": 0, "dev": "d1", "role": "power", "t0": ..., "path": "...", "count": 5}],
  "alerts": [{"t": 1798040000.0, "level": "info", "text": "..."}],
}

# DevicePayload（power 例）
{"id": "d1", "role": "power", "name": "电源 1", "model": "IT6302",
 "connected": True, "sim": False, "port": "COM3", "baud": 9600, "idn": "...", "error": "",
 "channels": {"1": {"vset": 5.0, "iset": 0.5, "on": True, "v": 4.998, "i": 0.201, "p": 1.004}, ...}}

# snapshot() 额外: history / recent / update / models / model_specs / ports / has_serial
#   history 元素: {"t": ts, "devs": {"d1": {"ch1": [v, i, p], ...}, "d2": {"load": [v,i,p], "lset": [mode, level]},
#                                   "d3": {"scope": {"ch1": [vpp, freq], ...}}}}
#   devices[scope].wave: {"ch1": {"y": [...], "x0":…, "dx":…, "dx0":…, "n0":…, "vdiv":…, "off":…}, "ch2": …}
```

`alerts` 上限 60 条（`deque(maxlen=60)`），`snapshot` 只给前 30，`state` 给前 10。

---

## 6. 驱动层（`instruments.py`）

```python
from instruments import MODELS, InstrumentError, list_serial_ports, HAS_SERIAL

MODELS = {
  "power": {"IT6302": {"driver": IT6302, "sim": SimPower, "label": "...", "channels": 3,
                        "baud_rates": [...], "baud_default": 9600}},
  "load":  {"IT8511A+": {...}, "IT8510": {...}},
  "scope": {"DSOX1102G": {"driver": DSOX1102G, "sim": SimScope, "channels": 2,
                           "baud_rates": [0], "baud_default": 0, "transport": "usbtmc"}},
}
```

- 统一入口：`entry["driver"].open(port, baud)`（`classmethod`），返回驱动实例。
- 驱动方法（自动化直接调用驱动时用）：
  - 电源：`measure(ch)->(v,i)`、`set_voltage(ch,v)`、`set_current(ch,i)`、`set_output(ch,on)`、`query_setpoints(ch)->(v,i)`、`raw_query(cmd)`、`local()`、`close()`、`idn`；类属性 `MAX_V`（dict）、`MAX_I`、`MAX_P`。
  - 负载：`measure()->(v,i,p)`、`set_mode(mode)`、`set_level(mode, value)`、`set_input(on)`、`raw_query`、`local`、`close`、`idn`。
  - 示波器：`run()`、`stop()`、`single()`、`autoscale()`、`set_channel(ch, on)`、`scales()->dict`（档位+触发/采集/通道设置；动态项每帧读，静态项 `STATIC_TTL=1s` 刷新）、`waveform(ch)->{y,x0,dx}`（全量原始点）、`measurements()->{1:{vpp,freq},2:{...}}`（测不出为 `None`）、`measure(ch)`、`raw_query`、`close`、`idn`、`running`（bool；采集线程按仪器 Operation Status 的 Run 位同步）。
- 模拟器：`SimPower` / `SimLoad` / `SimScope`（见 `MODELS[*]["sim"]`），自动化联调/回归不用接硬件。
- **优先用 `Bench` 方法而不是直接调驱动**：`Bench` 负责加锁、写入 `state`/`channels`、日志与安全保护。

---

## 7. 记录导出模块（`recording.py`）

- `rec_columns(rec) -> [(表头, 取值函数 | None), ...]`：按 `rec["role"]` 生成列（`power` 按 `outputs` 展开每路 电压/电流/功率；`load` 固定 电压/电流/功率/工作模式/设定值）。现在也供 `record_data` 复用。
- `write_recording_xlsx(rec, rows, overview=True, chart=True)`：写三页 xlsx（概览 / 数据 / 曲线图）；`HAS_XLSX` 表示 openpyxl 是否可用。
- 图示绘制经验见模块 docstring 与 `ARCHITECTURE.md`，改图表前先读。

---

## 8. 软件内做自动化：最小骨架

```python
"""在软件内新增一个「联合测试」模块时的调用骨架（同进程、直接驱动 Bench）。"""
import threading, time
import app
from instruments import InstrumentError

bench = app.BENCH

def run_joint_test(power_id="d1", load_id="d2", scope_id="d3", stop_evt: threading.Event | None = None):
    stop_evt = stop_evt or threading.Event()
    log = []
    try:
        # 1) 设备就绪（假设已连接；未连接时在此 connect）
        # 2) 设电源 + 开输出；设负载 + 开输入
        bench.power_set(power_id, 1, 5.0, 0.5)
        bench.power_output(power_id, 1, True)
        bench.load_set(load_id, "CC", 0.2)
        bench.load_input(load_id, True)

        # 3) 等稳定（读 bench.state()，轻量）
        t0 = time.time()
        while time.time() - t0 < 10 and not stop_evt.is_set():
            st = bench.state()
            p = next(d for d in st["devices"] if d["id"] == power_id)["channels"]["1"]
            if p["on"] and abs(p["v"] - 5.0) < 0.05:
                break
            time.sleep(0.2)

        # 4) 取一帧示波器波形 + 测量
        w = bench.scope_wave(scope_id, ch=1, fresh=True)
        log.append({"vpp": w["vpp"], "freq": w["freq"], "n": w["n"]})

        # 5) 记录数据（也可自己轮询 bench.state() 入库）
        rec = bench.record_start(power_id, [1], "joint_test.xlsx", interval=0.8)
        time.sleep(3)
        bench.record_stop(rec["id"])
        rows = bench.record_data(rec["id"])["rows"]
        bench.record_export(rec["id"])            # 导出后 record_data 不可再取
        return {"wave": log, "rows": rows}
    finally:
        bench.estop()                                 # 无论成败先关输出
```

要点：

1. **失败路径必须 `finally: bench.estop()`**（或只关自己开的通道）。
2. 若在 GUI 线程回调里跑长流程会卡界面 —— 放到独立线程；界面刷新仍由轮询线程负责，`Bench` 方法自带锁。
3. 进度/步骤日志用 `bench.log("info", "...")` 写入软件日志，界面「运行日志」可见。
4. 需要新的原子操作（例如示波器设时基）时，在 `Bench` 加方法 + `Handler` 加路由，两边共用，避免逻辑分叉。

---

## 9. 扩展指引

- 新增仪器型号 / 角色 / 传输：见 `ARCHITECTURE.md`；新角色还需在 `Dev`/`Bench` 的 `payload()`/`sample()`/`_poll_loop` 加分支付，`recording.rec_columns` 加列定义。
- 新增 HTTP 接口：在 `Handler.do_GET` / `do_POST` 里加分支，把逻辑放 `Bench` 方法里（保持"HTTP 层只做参数提取与异常转换"）。
- 例外：`/api/scope/wave`、`/api/record/data` 直接在 GET 里 try/except `InstrumentError → 400`（GET 层没有统一异常处理）。
