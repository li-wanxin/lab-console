# 架构说明与扩展指南

> 面向后续维护/AI 接手。改动前先读本文, 可以少走弯路。

## 模块结构

```
app.py          业务层 + HTTP 服务 (Bench: 设备/轮询/记录/扫描/更新检查)
instruments.py  仪器驱动层 (传输 + 各型号驱动 + MODELS 统一注册表 + 模拟器)
recording.py    记录导出 (xlsx 三页: 概览/数据/曲线图, 双轴图表)
sysenv.py       跨平台差异层 (数据目录/打开文件/根目录枚举 —— Mac 移植只改这里)
desktop.py      pywebview 桌面壳
web/            前端 (原生 JS, 面板按角色注册)
```

依赖方向: `app.py → recording.py / instruments.py / sysenv.py`。
驱动层与 UI 层互不引用; 前后端只通过 `/api/status` 与 `/api/*` 通信。

## 新增一台仪器 (后端)

在 `instruments.py` 的 `MODELS` 注册表加一个条目即可, 其余全部自动跟随
(添加仪器对话框、波特率下拉、量程校验、连接逻辑、模拟模式):

```python
MODELS["load"]["IT8512"] = {
    "driver": IT8512Driver,        # 必须提供 classmethod open(port, baud)
    "sim": SimLoad,                # 模拟器类 (负载类接受 model= 关键字)
    "label": "可编程直流电子负载 (…)",
    "channels": 1,                 # 电源填通道数, 负载固定 1
    "baud_rates": [9600], "baud_default": 9600,
    "ranges": {"max_v": …, "max_i": …, "max_p": …, "max_r": …},   # 负载需要
}
```

驱动类约定 (与既有 IT6302 / IT8510Legacy 同签名):

| 角色 | 必须实现 | 说明 |
|---|---|---|
| 电源 | `measure(ch) -> (v, i)`、`set_voltage/set_current/set_output`、`query_setpoints`、`raw_query`、`local`、`close`、`idn` | 构造收 `SerialTransport` |
| 负载 | `measure() -> (v, i, p)`、`set_mode/set_level/set_input`、`raw_query`、`local`、`close`、`idn` | 构造收 `(port, baud)` 自管串口 |

协议差异用 `ScpiTransportMixin` / `LegacyTransportMixin` 的 `open()` 吸收,
`Bench.connect()` 对所有型号走同一句 `entry["driver"].open(port, baud)`。

**新角色** (如万用表/示波器, 非 power/load): 除注册 MODELS 外, 还需
① `Dev`/`Bench` 的采样与快照分支; ② `recording.rec_columns` 补列定义;
③ 前端 `ROLE_PANELS` 注册面板三件套。当前三种角色的分支即模板。

### 非串口传输 (USB USBTMC, 以示波器为例)

示波器 `scope` 角色是本项目第一台**不走串口**的仪器, 已落地的做法可直接照搬:

- `MODELS["scope"]["DSOX1102G"]` 带 `"transport": "usbtmc"`, `baud_rates: [0]`;
- 传输层 `UsbTmcTransport` 与 `SerialTransport` 同构 (`write/query/query_raw/close`),
  驱动内部只认这个接口 → 换传输不影响业务层;
- `open(port, baud)` 里 `port` 复用为 `"USB"` / `"2A8D:1797"` (VID:PID), 波特率忽略;
- **Windows 前置条件**: 1000X 系列只有 USB 设备口, 系统不带 USBTMC 驱动,
  必须把设备接口绑定 WinUSB (`Zadig` 一次性操作)。绑 WinUSB 与 Keysight
  IO Libraries 互斥 —— 装了官方库的机器上 libusb 打不开设备, 二者只能选一。
- 波形读取: `:WAVeform:FORMat BYTE` + `POINts` + `:WAVeform:DATA?` (IEEE488.2 块),
  电压 = `(原始字节 - yreference) * yincrement + yorigin` (**漏掉 yreference 会整体偏移**)。
- REQUEST_DEV_DEP_MSG_IN 的 TransferSize 用 64KB; 请求 1MB 会被设备当作 0 长度空响应。
- 降采样必须按桶取 min/max 包络, 简单抽点会让高频噪声产生混叠假象。
- 设置读取: `DSOX1102G.scales()` 每帧读动态项 (时基/水平延迟/触发电平/扫描/通道 V/div·偏置·开关/Operation Status Register → `acq_running` 与 `trig_status` wait|run|stop), 静态项 (耦合/探头/带宽/反相/阻抗/触发类型·源·斜率/采集类型/记录长度/参考点) 按 `STATIC_TTL=1s` 刷新, 合计约 15ms/帧 + 30ms/s, 不拖帧率; `Bench` 在 `payload()` 里把 `scales` 展开到 `scope` 发给前端/接口。
- 测量值来源: `vpp`/`freq` 仪器自动测量槽位 (`:MEASure:RESults?`, 4 槽位 = CH1/CH2 的 Pk-Pk + Frequency; 测不出 `9.9E+37` → None); `vavg/vrms/vmax/vmin` 由 `Bench._scope_local_stats()` 按当前帧波形计算 (与界面曲线同源, 8 位量化)。`run` 状态以仪器 Run 位为准, 前面板操作与单次触发完成都能同步。

## 升级路径 (v0.0.8 起)

- 安装版 = **onedir** 目录式打包 (`dist\LabConsole\` → `{app}`), 启动不再解压临时目录,
  避免单文件包首次启动被杀软首扫打断 ("Failed to load Python DLL")。
- 便携版仍为 onefile 单文件。
- PyInstaller 打包示波器功能需带 `--collect-all libusb_package` (内置 libusb-1.0.dll)。

## 新增仪器 (前端)

`web/app.js` 顶部 `ROLE_PANELS` 注册表: `{html, render, curves}` 三件套。
同角色不同型号自动复用同一面板 (量程来自 `/api/status` 的 model_specs/range)。

## 记录导出 (recording.py)

- 列定义集中在 `rec_columns(rec)`, 统计表/曲线图按列定义自动适配;
- 图表绘制的 5 条经验写在模块 docstring, **勿回退** (Excel 兼容性踩坑所得);
- 新角色记录: 在 `rec_columns` 加分支 + rec 里带上 outputs/通道结构即可。

## Mac 移植 (详见 PORTING.md)

平台差异全部收敛在 `sysenv.py`; 构建用 `build.sh`。产品代码目前
**没有** Windows 专属 API (`os.startfile`/`APPDATA`/盘符枚举已全部收编)。

## 对外 API 与自动化 (v0.0.9+)

- HTTP 层 (`Handler`) 是全部能力的唯一对外门面，前端与外部脚本走同一套接口；
  文档: `docs/API.md`（HTTP）/ `docs/API_PYTHON.md`（同进程 Python 调用）。
- **服务发现**: 启动后把实际监听地址写到 `sysenv.app_data_dir()/api.json`
  (`app.write_api_info`)，正常退出/`/api/shutdown` 时清理；`desktop.py --port N`
  或环境变量 `LAB_CONSOLE_PORT` 可固定端口；`--headless` 只跑 API 不开窗口。
- **轮询分层**: `/api/status` 是界面用全量快照（含 history/wave，20KB+）；
  `/api/state` 是自动化用轻量快照（约 2KB，剔除 history/wave）；
  外接系统按需选，不要用 `/api/status` 做高频轮询。
- **示波器取数**: `Bench.scope_wave()`（`GET /api/scope/wave`）独立于界面
  `watch` 机制，同步抓一帧（`fresh=1`）或读缓存（`fresh=0`），可 `max_points`
  做 min/max 包络压缩；内部与 `_scope_poll` 共用 `Dev.io` 锁。
- **记录数据**: `Bench.record_data()`（`GET /api/record/data`）复用
  `recording.rec_columns()` 输出 JSON 行列，录制中/已停止都能取；导出后释放。
- **安全边界**: 仅绑 `127.0.0.1`、无鉴权；`/api/estop` 急停、`/api/limits`
  自动脱扣、`/api/shutdown` 先急停再退出（避免硬杀进程留下输出开启）。
- 并发语义: `Bench.lock` 串行全部设备操作（连接/扫描会阻塞其它请求数秒），
  `Dev.io` 串行单台仪器驱动调用；新增 Bench 方法须自带加锁，返回值应可被 `json.dumps`。

## MCP 服务 (mcp_server.py)

- 定位：给 AI 客户端（Claude Desktop / Cursor / WorkBuddy…）用的薄包装层；**不碰驱动**，
  全部通过本机 HTTP API 转发，因此 Lab Console 必须处于运行状态（桌面版或 `--headless`）。
- 传输：stdio，换行分隔的 JSON-RPC 2.0（UTF-8 bytes 直写 `sys.stdout.buffer`，避开 Windows 文本模式
  `\r\n` 与代码页问题）；支持 `initialize`(版本协商 2025-06-18/2025-03-26/2024-11-05)、`ping`、
  `tools/list`、`tools/call`；`notifications/*` 不回包；批量请求顺手兼容。
- 零第三方依赖（stdlib only，单文件可拷走）；工具注册用 `@_tool(name, desc, schema, required, hints)` 装饰器，
  函数内 `CLIENT.get/post` 调 HTTP；`CLIENT` 按 `--url` > `LAB_CONSOLE_URL` > api.json > `LAB_CONSOLE_PORT`
  > 8765 的顺序找服务，HTTP 400 等转成 `isError` 工具结果（非 JSON-RPC 协议错误）。
- 约定：控制类工具把全量快照裁成 `/api/state` 同级（`_compact` 去 history/recent/wave/models…）；
  `lab_limits_set` 改回读 `/api/state`（全量快照无 limits）；`lab_scope_wave` 默认 `max_points=1000`；
  缺参/类型/枚举非法在调用时本地先校验（尤其 sweep 按 type 校验必填项，避免线程内半途失败）。
- 示波器高清：`lab_scope_capture` → `POST /api/scope/capture`（`Bench.scope_capture`，停采读原始记录 10 万点 + 运行中自动恢复 RUN）。
- 版本：`SERVER_VERSION` 与 `APP_VERSION` 同步手改（当前 0.0.9）。文档 `docs/MCP.md`，测试 `tools/test_mcp.py`。
