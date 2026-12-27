#!/usr/bin/env python3
"""Lab Console MCP 服务（Model Context Protocol, stdio 传输）

把 Lab Console 的本机 HTTP API 包装成 MCP 工具，供 AI 客户端（Claude Desktop / Cursor /
WorkBuddy 等）直接调用。零第三方依赖：stdlib + 换行分隔的 JSON-RPC 2.0。

架构:
    AI 客户端 ──(stdio: JSON-RPC)──> mcp_server.py ──(HTTP 127.0.0.1)──> Lab Console（需已运行）

启动:
    python mcp_server.py                 # 自动读 %APPDATA%/LabConsole/api.json 找地址
    python mcp_server.py --url http://127.0.0.1:8765
    python mcp_server.py --debug         # JSON-RPC 往来日志打到 stderr

文档: docs/MCP.md
测试: python tools/test_mcp.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

SERVER_NAME = "lab-console"
SERVER_VERSION = "0.0.9"          # 随 APP_VERSION 一起升
DEFAULT_PORT = 8765
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

DEBUG = False


def app_data_dir() -> Path:
    """与 sysenv.app_data_dir() 保持一致（此处独立实现，保持单文件可拷走）。"""
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(Path.home())
        p = Path(base) / "LabConsole"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / "LabConsole"
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(base) / "LabConsole"
    return p


# =====================================================================
# 错误类型与 HTTP 客户端
# =====================================================================

class LabError(Exception):
    """业务/参数错误 → tools/call 的 isError 结果（而不是 JSON-RPC 协议错误）。"""


class LabHttpError(LabError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class LabUnreachable(LabError):
    pass


class LabClient:
    """访问 Lab Console 的 HTTP API（服务发现 + 请求）。"""

    def __init__(self, url: str | None = None):
        url = (url or os.environ.get("LAB_CONSOLE_URL") or "").strip()
        self.fixed = url.rstrip("/") or None
        self._base = self.fixed

    def _discover(self) -> str:
        p = app_data_dir() / "api.json"
        if p.is_file():
            try:
                info = json.loads(p.read_text(encoding="utf-8"))
                url = info.get("url") or f"http://{info['host']}:{info['port']}/"
                if url:
                    self._base = str(url).rstrip("/")
                    return self._base
            except Exception:  # noqa: BLE001  文件损坏/写一半 → 当不存在
                pass
        port = (os.environ.get("LAB_CONSOLE_PORT") or "").strip()
        if port.isdigit():
            self._base = f"http://127.0.0.1:{int(port)}"
        elif not self._base:
            self._base = f"http://127.0.0.1:{DEFAULT_PORT}"
        return self._base

    def _bases(self) -> list[str]:
        if self.fixed:
            return [self.fixed]
        out = [self._discover()]
        fallback = f"http://127.0.0.1:{DEFAULT_PORT}"
        if fallback not in out and not (os.environ.get("LAB_CONSOLE_PORT") or "").strip():
            out.append(fallback)
        return out

    def request(self, method: str, path: str, body: dict | None = None,
                query: dict | None = None, timeout: float = 60.0) -> Any:
        qs = ("?" + urllib.parse.urlencode(query)) if query else ""
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        last_exc: Exception | None = None
        for base in self._bases():
            req = urllib.request.Request(base + path + qs, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", "replace")
                try:
                    payload = json.loads(raw) if raw.strip() else {}
                except ValueError:
                    payload = {}
                msg = str(payload.get("error") or raw.strip() or f"HTTP {exc.code}")
                raise LabHttpError(exc.code, msg) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_exc = exc
                continue
            try:
                payload = json.loads(raw) if raw.strip() else {}
            except ValueError as exc:
                raise LabError(f"服务返回了非 JSON 响应: {raw[:200]!r}") from exc
            if isinstance(payload, dict) and payload.get("error") and "ok" not in payload \
                    and "devices" not in payload:
                raise LabHttpError(400, str(payload["error"]))
            return payload
        raise LabUnreachable(
            "无法连接 Lab Console 服务（尝试: " + ", ".join(self._bases()) + "）。"
            "请先启动 Lab Console 桌面程序，或以无窗口模式启动 API："
            "`python desktop.py --headless --port 8765` / `python app.py --port 8765 --no-browser`。"
            f" 底层错误: {last_exc}"
        )

    def get(self, path: str, query: dict | None = None, timeout: float = 30.0) -> Any:
        return self.request("GET", path, query=query, timeout=timeout)

    def post(self, path: str, body: dict | None = None, timeout: float = 90.0) -> Any:
        return self.request("POST", path, body=body or {}, timeout=timeout)


CLIENT = LabClient()


# =====================================================================
# 参数辅助
# =====================================================================

def _need(args: dict, key: str) -> Any:
    v = args.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise LabError(f"缺少必填参数: {key}")
    return v


def _s(args: dict, key: str, default: str | None = None) -> str | None:
    v = args.get(key)
    if v is None:
        return default
    s = str(v).strip()
    return s or default


def _num(args: dict, key: str, default: Any = None, cast: type = float) -> Any:
    v = args.get(key)
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        raise LabError(f"参数 {key} 需为数字")
    try:
        return cast(v)
    except (TypeError, ValueError):
        raise LabError(f"参数 {key} 需为数字: {v!r}") from None


def _need_int(args: dict, key: str) -> int:
    v = _num(args, key, None, int)
    if v is None:
        raise LabError(f"缺少必填参数: {key}")
    return v


def _bool(args: dict, key: str, default: bool | None = None) -> bool | None:
    v = args.get(key)
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", "是"):
        return True
    if s in ("0", "false", "no", "off", "否"):
        return False
    raise LabError(f"参数 {key} 需为布尔值: {v!r}")


def _need_bool(args: dict, key: str) -> bool:
    v = _bool(args, key, None)
    if v is None:
        raise LabError(f"缺少必填参数: {key}")
    return v


# 控制类接口返回全量快照(20KB+, 含历史/波形)；给 AI 的响应裁成 /api/state 同级
_HEAVY_SNAPSHOT_KEYS = ("history", "recent", "models", "model_specs", "update",
                        "ports", "has_serial")


def _compact(resp: Any) -> Any:
    if not isinstance(resp, dict) or "devices" not in resp:
        return resp
    out = {k: v for k, v in resp.items() if k not in _HEAVY_SNAPSHOT_KEYS}
    devs = []
    for d in out.get("devices") or []:
        if isinstance(d, dict) and "wave" in d:
            d = {k: v for k, v in d.items() if k != "wave"}
        devs.append(d)
    out["devices"] = devs
    return out


# =====================================================================
# 工具定义
# =====================================================================

TOOLS: list[dict] = []
HANDLERS: dict[str, Callable[[dict], Any]] = {}

RO = {"readOnlyHint": True, "openWorldHint": False}
SAFE_WRITE = {"destructiveHint": False, "openWorldHint": False}
DESTRUCTIVE = {"destructiveHint": True, "openWorldHint": False}


def _tool(name: str, description: str, props: dict | None = None,
          required: tuple = (), hints: dict | None = None):
    def deco(fn: Callable[[dict], Any]):
        item: dict[str, Any] = {
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": props or {},
                "required": list(required),
            },
        }
        if hints:
            item["annotations"] = hints
        TOOLS.append(item)
        HANDLERS[name] = fn
        return fn
    return deco


SCOPE_ACTIONS = ("run", "stop", "single", "auto", "ch1", "ch2",
                 "rate:fast", "rate:mid", "rate:slow", "rate:pause")


# ---------------- 信息 / 状态 ----------------

@_tool("lab_info",
       "握手/探活：返回 Lab Console 的版本、进程 pid、端口、运行时长与设备清单摘要"
       "（id / role / model / connected / sim）。不触发任何仪器通信。"
       "自动化开始前先调用它确认服务在跑，并从 devices 里取设备 id（默认 d1 电源、d2 负载、d3 示波器）。",
       hints=RO)
def tool_info(a: dict) -> Any:
    return CLIENT.get("/api/info")


@_tool("lab_state",
       "读取轻量实时状态（约 2 KB）：每台设备的实时值（电源 v/i/p、负载 v/i/p、示波器测量值）、"
       "输出/输入开关、扫描进度、进行中与待导出记录、最近告警、保护限值。"
       "轮询读数首选本工具，不要用 lab_status。",
       {"watch": {"type": "string",
                  "description": "可选：示波器设备 id（如 d3）。传入后触发后台连续采集，2.5 秒内需持续带 watch 才保持；"
                                 "只是取一帧波形请用 lab_scope_wave，不必依赖 watch。"}},
       hints=RO)
def tool_state(a: dict) -> Any:
    w = _s(a, "watch")
    return CLIENT.get("/api/state", query={"watch": w} if w else None)


@_tool("lab_status",
       "读取全量快照（界面用，20 KB+）：含历史曲线 history、最近原始采样 recent、示波器绘图缓存 wave、"
       "扫描点数据 sweep.points、型号表等。AI/自动化请优先用 lab_state；只在需要扫描点或历史曲线时调用本工具。",
       {"watch": {"type": "string", "description": "可选：示波器设备 id，同 lab_state"}},
       hints=RO)
def tool_status(a: dict) -> Any:
    w = _s(a, "watch")
    return CLIENT.get("/api/status", query={"watch": w} if w else None, timeout=30.0)


@_tool("lab_ports",
       "列出本机可用串口（如 COM3、/dev/ttyUSB0），供 lab_connect 连接电源/负载时使用。",
       hints=RO)
def tool_ports(a: dict) -> Any:
    return CLIENT.get("/api/ports")


@_tool("lab_selftest",
       "仪器通信自检：对指定设备发 *IDN? 等查询并返回逐行结果 {ok, lines[], error}。用于排查连接故障。",
       {"dev": {"type": "string", "description": "设备 id，如 d1"}},
       ("dev",), SAFE_WRITE)
def tool_selftest(a: dict) -> Any:
    return CLIENT.post("/api/selftest", {"dev": _need(a, "dev")})


# ---------------- 设备管理 ----------------

@_tool("lab_connect",
       "连接指定设备（设备操作会串行排队，连接期间其它调用会等待）。"
       "串口设备（电源/负载）：port 传串口名（如 COM3，可先用 lab_ports 查）或省略让用户手选；baud 默认 9600。"
       "示波器：port 传 \"USB\"（传空串则按型号 USB VID:PID 自动找）。"
       "没有硬件时可传 sim=true 使用模拟设备联调。"
       "safe_start 默认 true：连接后先关闭电源输出 / 负载输入。"
       "电源在未连接期间预置的电压/限流会在连接时写入仪器。"
       "返回裁剪后的状态快照（结构同 lab_state）。",
       {"dev": {"type": "string", "description": "设备 id，如 d1"},
        "port": {"type": "string", "description": "串口名（COM3 等）或示波器填 \"USB\"；sim=true 时忽略"},
        "baud": {"type": "integer", "description": "波特率，默认 9600"},
        "sim": {"type": "boolean", "description": "true = 模拟设备（无需硬件）"},
        "safe_start": {"type": "boolean", "description": "默认 true：连接后先关电源输出 / 负载输入"},
        "model": {"type": "string", "description": "仅负载可改型号：IT8511A+ 或 IT8510"}},
       ("dev",), SAFE_WRITE)
def tool_connect(a: dict) -> Any:
    body: dict[str, Any] = {"dev": _need(a, "dev")}
    port = _s(a, "port")
    if port is not None:
        body["port"] = port
    baud = _num(a, "baud", None, int)
    if baud is not None:
        body["baud"] = baud
    model = _s(a, "model")
    if model is not None:
        body["model"] = model
    sim = _bool(a, "sim", None)
    if sim is not None:
        body["sim"] = sim
    ss = _bool(a, "safe_start", None)
    if ss is not None:
        body["safe_start"] = ss
    return _compact(CLIENT.post("/api/connect", body))


@_tool("lab_disconnect",
       "断开设备并释放驱动；电源/负载断开前会先关闭输出/输入。返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "设备 id"}},
       ("dev",), SAFE_WRITE)
def tool_disconnect(a: dict) -> Any:
    return _compact(CLIENT.post("/api/disconnect", {"dev": _need(a, "dev")}))


@_tool("lab_device_add",
       "向设备清单新增一台仪器（可同类多台）。role: power/load/scope；model 省略取该角色默认型号。"
       "新设备 id 形如 d4，从返回快照的 devices 里找。",
       {"role": {"type": "string", "enum": ["power", "load", "scope"],
                 "description": "power 电源 / load 负载 / scope 示波器"},
        "model": {"type": "string", "description": "可选型号，省略用默认"}},
       (), SAFE_WRITE)
def tool_device_add(a: dict) -> Any:
    body: dict[str, Any] = {}
    role = _s(a, "role")
    if role is not None:
        body["role"] = role
    model = _s(a, "model")
    if model is not None:
        body["model"] = model
    return _compact(CLIENT.post("/api/instrument/add", body))


@_tool("lab_device_remove",
       "从设备清单移除一台设备（若正在扫描会先停止）。返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "设备 id"}},
       ("dev",), DESTRUCTIVE)
def tool_device_remove(a: dict) -> Any:
    return _compact(CLIENT.post("/api/instrument/remove", {"dev": _need(a, "dev")}))


@_tool("lab_device_reorder",
       "按给定顺序重排设备清单（ids 必须恰好是当前全部设备 id）。返回裁剪后的状态快照。",
       {"ids": {"type": "array", "items": {"type": "string"},
                "description": "设备 id 数组，如 [\"d1\",\"d2\",\"d3\"]"}},
       ("ids",), SAFE_WRITE)
def tool_device_reorder(a: dict) -> Any:
    ids = a.get("ids")
    if not isinstance(ids, list) or not ids:
        raise LabError("ids 必须是设备 id 数组，如 [\"d1\", \"d2\", \"d3\"]")
    return _compact(CLIENT.post("/api/instrument/reorder", {"ids": [str(x) for x in ids]}))


# ---------------- 电源 ----------------

@_tool("lab_power_set",
       "设定电源某通道的电压 / 限流（v 与 i 至少给一个；只给一个时另一项保持不变）。"
       "未连接时只记为预置，连接时自动写入仪器。"
       "注意：已连接且输出正开启时会立刻按新设定生效——要安全改档请先 lab_power_output on=false。"
       "量程：IT6302 CH1/CH2 电压 0~30V、CH3 0~5V；限流 0~3A。返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "电源设备 id"},
        "ch": {"type": "integer", "enum": [1, 2, 3], "description": "通道 1/2/3"},
        "v": {"type": "number", "description": "电压设定（V）"},
        "i": {"type": "number", "description": "限流设定（A）"}},
       ("dev", "ch"), SAFE_WRITE)
def tool_power_set(a: dict) -> Any:
    body: dict[str, Any] = {"dev": _need(a, "dev"), "ch": _need_int(a, "ch")}
    v = _num(a, "v", None, float)
    i = _num(a, "i", None, float)
    if v is None and i is None:
        raise LabError("v 与 i 至少提供一个")
    if v is not None:
        body["v"] = v
    if i is not None:
        body["i"] = i
    return _compact(CLIENT.post("/api/power/set", body))


@_tool("lab_power_output",
       "开启或关闭电源输出（ch 省略 = 同时作用于 3 路）。返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "电源设备 id"},
        "ch": {"type": "integer", "enum": [1, 2, 3], "description": "通道；省略表示全部 3 路"},
        "on": {"type": "boolean", "description": "true 开启输出 / false 关闭"}},
       ("dev", "on"), DESTRUCTIVE)
def tool_power_output(a: dict) -> Any:
    body: dict[str, Any] = {"dev": _need(a, "dev"), "on": _need_bool(a, "on")}
    ch = _num(a, "ch", None, int)
    if ch is not None:
        body["ch"] = ch
    return _compact(CLIENT.post("/api/power/output", body))


# ---------------- 负载 ----------------

@_tool("lab_load_set",
       "设定电子负载的工作模式与值。mode: CC / CV / CR / CW；value 量程取自负载规格："
       "CC (0, max_i]、CV (0, max_v]、CW (0, max_p]、CR [0.01, max_r]。"
       "注意：若负载输入当前开启，会先自动关闭输入，改完需再次 lab_load_input on=true。"
       "返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "负载设备 id"},
        "mode": {"type": "string", "enum": ["CC", "CV", "CR", "CW"],
                 "description": "工作模式：恒流/恒压/恒阻/恒功率"},
        "value": {"type": "number", "description": "设定值（A / V / Ω / W，对应模式）"}},
       ("dev", "mode", "value"), SAFE_WRITE)
def tool_load_set(a: dict) -> Any:
    mode = (_s(a, "mode") or "").upper()
    if mode not in ("CC", "CV", "CR", "CW"):
        raise LabError("mode 必须是 CC / CV / CR / CW")
    value = _num(a, "value", None, float)
    if value is None:
        raise LabError("缺少必填参数: value")
    return _compact(CLIENT.post("/api/load/set",
                                {"dev": _need(a, "dev"), "mode": mode, "value": value}))


@_tool("lab_load_input",
       "开启或关闭电子负载输入。返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "负载设备 id"},
        "on": {"type": "boolean", "description": "true 开启输入 / false 关闭"}},
       ("dev", "on"), DESTRUCTIVE)
def tool_load_input(a: dict) -> Any:
    return _compact(CLIENT.post("/api/load/input",
                                {"dev": _need(a, "dev"), "on": _need_bool(a, "on")}))


# ---------------- 示波器 ----------------

@_tool("lab_scope_action",
       "示波器操作。action:\n"
       "- run：连续采集；stop：停止（冻结）；single：单次触发采集（触发后自动停止）；auto：自动设置（约 1.2 s）\n"
       "- ch1 / ch2：切换该通道显示（开↔关）\n"
       "- rate:fast / rate:mid / rate:slow / rate:pause：后台连续回读节流（0 / 0.35 / 1.0 / 暂停），"
       "只影响后台采集（界面与 lab_state 的测量值/缓存）；lab_scope_wave fresh=true 不受影响。\n"
       "返回裁剪后的状态快照。",
       {"dev": {"type": "string", "description": "示波器设备 id"},
        "action": {"type": "string", "enum": list(SCOPE_ACTIONS), "description": "动作，见说明"}},
       ("dev", "action"), SAFE_WRITE)
def tool_scope_action(a: dict) -> Any:
    action = _s(a, "action")
    if action not in SCOPE_ACTIONS:
        raise LabError("action 必须是: " + " / ".join(SCOPE_ACTIONS))
    return _compact(CLIENT.post("/api/scope/action",
                                {"dev": _need(a, "dev"), "action": action}))


@_tool("lab_scope_wave",
       "取一帧示波器波形（独立于界面是否在看示波器页）。返回："
       "x0/dx/n（t[i]=x0+i*dx，秒；n=len(y)）、y[]（电压 V）、vdiv/off（该通道 V/div 与偏置）、"
       "tdiv/trig/srate（时基 s/div、触发电平 V、仪器采样率 Sa/s）、run、vpp/vavg/freq。"
       "fresh=true（默认）现场向仪器抓一帧，运行中约 0.25~0.5 s 且约 6.25 万点/31 MSa/s；"
       "停采后为原始记录最多 10 万点/50 MSa/s。fresh=false 直接用缓存（快，可能不是最新）。"
       "max_points>0 时做 min/max 包络压缩（downsampled=true，相邻两个 y 值是同一时间桶的 min/max），"
       "默认 1000 点保持响应精简；max_points=0 返回全部原始点（体积大，非必要别用）。",
       {"dev": {"type": "string", "description": "示波器设备 id"},
        "ch": {"type": "integer", "enum": [1, 2], "description": "通道 1/2，默认 1"},
        "fresh": {"type": "boolean", "description": "默认 true：现场抓一帧；false 用缓存"},
        "max_points": {"type": "integer",
                       "description": "点数上限，默认 1000；0 = 不压缩返回全部原始点"}},
       ("dev",), RO)
def tool_scope_wave(a: dict) -> Any:
    mp = _num(a, "max_points", 1000, int)
    if mp < 0:
        raise LabError("max_points 不能为负")
    q = {
        "dev": str(_need(a, "dev")),
        "ch": str(_num(a, "ch", 1, int)),
        "fresh": "1" if _bool(a, "fresh", True) else "0",
        "max_points": str(mp),
    }
    return CLIENT.get("/api/scope/wave", query=q, timeout=60.0)


@_tool("lab_scope_capture",
       "高清单次抓取：读示波器已开启通道的原始记录（停采后最多 10 万点 / 50 MSa/s，比实时回读约 6.25 万点 / 31 MSa/s 更细）。"
       "若示波器正在 RUN，会短暂 :STOP → 读完自动恢复 :RUN（约 0.3~0.5 秒，期间仪器屏幕会闪一下，可能错过一次触发）；"
       "已 STOP 则直接读当前冻结记录，不改变运行状态。一次返回全部已开启通道。"
       "返回 {ok, dev, was_run, run, tdiv, trig, srate, ts, channels: {\"1\": {...同 lab_scope_wave 单通道结构...}, \"2\": {...}}}。"
       "max_points>0 时每通道按 min/max 包络压缩（默认 1000 点/通道）；0 = 每通道返回全部原始点（10 万点，文本很大）。",
       {"dev": {"type": "string", "description": "示波器设备 id"},
        "max_points": {"type": "integer", "description": "每通道点数上限，默认 1000；0 = 不压缩返回全部原始点"}},
       ("dev",), SAFE_WRITE)
def tool_scope_capture(a: dict) -> Any:
    mp = _num(a, "max_points", 1000, int)
    if mp < 0:
        raise LabError("max_points 不能为负")
    return CLIENT.post("/api/scope/capture",
                       {"dev": str(_need(a, "dev")), "max_points": mp}, timeout=60.0)


# ---------------- IV 扫描 ----------------

@_tool("lab_sweep_start",
       "启动 IV 扫描（异步，后台线程执行；同一时间只能一个，需电源与负载均已连接）。\n"
       "- type=\"load\"（负载电流扫描，电源恒压）：必填 v_fixed(电源电压 V)、start / end / step（扫描电流 A）；\n"
       "- type=\"psu\"（电源电压扫描，负载恒流）：必填 start / end / step（扫描电压 V）、i_load(负载恒流 A)。\n"
       "可选：ch 电源通道(默认 1)、dwell_ms 每点停留(默认 400，最小 50)、i_limit 电源限流(默认 3A)、"
       "safe_end 结束/中断后关电源输出与负载输入(默认 true)。"
       "启动后用 lab_sweep_status 轮询进度与点数据，或 lab_status 取 sweep.points。"
       "返回裁剪后的快照（含 sweep 摘要）。",
       {"type": {"type": "string", "enum": ["load", "psu"],
                 "description": "load=负载电流扫描 / psu=电源电压扫描"},
        "pdev": {"type": "string", "description": "电源设备 id"},
        "ldev": {"type": "string", "description": "负载设备 id"},
        "ch": {"type": "integer", "enum": [1, 2, 3], "description": "电源通道，默认 1"},
        "v_fixed": {"type": "number", "description": "type=load 必填：电源恒定电压（V）"},
        "start": {"type": "number", "description": "起始值（load: 电流 A；psu: 电压 V）"},
        "end": {"type": "number", "description": "终止值（必须大于 start）"},
        "step": {"type": "number", "description": "步进"},
        "i_limit": {"type": "number", "description": "电源限流（A），默认 3"},
        "i_load": {"type": "number", "description": "type=psu 必填：负载恒流（A）"},
        "dwell_ms": {"type": "number", "description": "每点停留毫秒，默认 400，最小 50"},
        "safe_end": {"type": "boolean", "description": "默认 true：结束或中断后关输出/输入"}},
       ("type", "pdev", "ldev", "start", "end", "step"), SAFE_WRITE)
def tool_sweep_start(a: dict) -> Any:
    typ = (_s(a, "type") or "").lower()
    if typ not in ("load", "psu"):
        raise LabError("type 必须是 \"load\" 或 \"psu\"")
    body: dict[str, Any] = {"type": typ, "pdev": _need(a, "pdev"), "ldev": _need(a, "ldev")}
    ch = _num(a, "ch", None, int)
    if ch is not None:
        body["ch"] = ch
    for k in ("v_fixed", "start", "end", "step", "i_limit", "i_load"):
        val = _num(a, k, None, float)
        if val is not None:
            body[k] = val
    need = ("v_fixed", "start", "end", "step") if typ == "load" else ("start", "end", "step", "i_load")
    missing = [k for k in need if k not in body]
    if missing:
        raise LabError(f"type={typ} 缺少必填参数: " + ", ".join(missing))
    dwell = _num(a, "dwell_ms", None, float)
    if dwell is not None:
        body["dwell_ms"] = dwell
    se = _bool(a, "safe_end", None)
    if se is not None:
        body["safe_end"] = se
    return _compact(CLIENT.post("/api/sweep/start", body))


@_tool("lab_sweep_stop",
       "请求停止正在进行的 IV 扫描（异步，停止后 safe_end 会关电源输出与负载输入）。返回裁剪后的状态快照。",
       hints=DESTRUCTIVE)
def tool_sweep_stop(a: dict) -> Any:
    return _compact(CLIENT.post("/api/sweep/stop", {}))


@_tool("lab_sweep_status",
       "读取 IV 扫描进度与已采到的点数据：{ts, sweep:{running, type, progress, total, message, "
       "points:[{set, v, i, p, vpsu, ipsu}, ...]}}。扫描在后台线程执行，轮询本工具直到 running=false。",
       hints=RO)
def tool_sweep_status(a: dict) -> Any:
    resp = CLIENT.get("/api/status", timeout=30.0)
    return {"ts": resp.get("ts"), "sweep": resp.get("sweep")}


# ---------------- 记录（电源 / 负载） ----------------

@_tool("lab_record_start",
       "开始记录采样（仅电源或负载，示波器不支持）。采样点来自 0.8 s 轮询线程，interval 钳制在 0.8~3600 秒。"
       "返回 {id, t0, path, interval, channels, recordings}；随后可用 lab_record_data 取 JSON 数据，"
       "lab_record_stop 停止后 lab_record_export 导出 xlsx。每条记录只绑一台设备，多台设备请各开一条。",
       {"dev": {"type": "string", "description": "电源或负载设备 id"},
        "channels": {"type": "array", "items": {"type": "integer"},
                     "description": "电源通道数组，如 [1,2]；负载忽略；省略时取 outputs 或全部通道"},
        "path": {"type": "string", "description": "导出用 .xlsx 路径（可省略，默认当前目录）"},
        "outputs": {"type": "array", "items": {"type": "object"},
                    "description": "可选，组合输出定义，如 [{\"chs\":[1,2],\"series\":true,\"label\":\"CH1+CH2\"}]"},
        "interval": {"type": "number", "description": "采样间隔秒，0.8~3600，默认 0.8"}},
       ("dev",), SAFE_WRITE)
def tool_record_start(a: dict) -> Any:
    body: dict[str, Any] = {"dev": _need(a, "dev")}
    chs = a.get("channels")
    if chs is not None:
        if not isinstance(chs, list):
            raise LabError("channels 必须是通道数组，如 [1, 2]")
        try:
            body["channels"] = [int(x) for x in chs]
        except (TypeError, ValueError):
            raise LabError("channels 必须是整数数组") from None
    p = _s(a, "path")
    if p is not None:
        body["path"] = p
    if a.get("outputs") is not None:
        body["outputs"] = a["outputs"]
    iv = _num(a, "interval", None, float)
    if iv is not None:
        body["interval"] = iv
    return CLIENT.post("/api/record/start", body)


@_tool("lab_record_stop",
       "停止一条记录（转入待导出，数据保留）。返回 {stopped, id, path, count, dev}。",
       {"id": {"type": "integer", "description": "记录 id（lab_record_start 返回）"}},
       ("id",), SAFE_WRITE)
def tool_record_stop(a: dict) -> Any:
    return CLIENT.post("/api/record/stop", {"id": _need_int(a, "id")})


@_tool("lab_record_data",
       "取一条记录（录制中或已停止）的采样数据 JSON：{id, dev, role, status, interval, t0, t1, count, "
       "columns[], rows[][]}。导出或丢弃后记录消失，会返回错误。",
       {"id": {"type": "integer", "description": "记录 id"}},
       ("id",), RO)
def tool_record_data(a: dict) -> Any:
    return CLIENT.get("/api/record/data", query={"id": str(_need_int(a, "id"))}, timeout=30.0)


@_tool("lab_record_export",
       "把已停止的记录导出为 .xlsx（含概览页/曲线图页可关）。返回 {ok, path, count, overview, chart}。"
       "输出文件被 Excel 占用时会报错。导出后记录释放，不能再 lab_record_data。",
       {"id": {"type": "integer", "description": "记录 id"},
        "overview": {"type": "boolean", "description": "是否含概览页，默认 true"},
        "chart": {"type": "boolean", "description": "是否含曲线图页，默认 true"}},
       ("id",), SAFE_WRITE)
def tool_record_export(a: dict) -> Any:
    return CLIENT.post("/api/record/export", {
        "id": _need_int(a, "id"),
        "overview": _bool(a, "overview", True),
        "chart": _bool(a, "chart", True),
    }, timeout=120.0)


@_tool("lab_record_discard",
       "丢弃一条已停止的记录（不导出，数据直接删掉）。返回 {ok: true}。",
       {"id": {"type": "integer", "description": "记录 id"}},
       ("id",), DESTRUCTIVE)
def tool_record_discard(a: dict) -> Any:
    return CLIENT.post("/api/record/discard", {"id": _need_int(a, "id")})


# ---------------- 安全 / 收尾 ----------------

@_tool("lab_estop",
       "紧急停止：立即关闭所有电源输出与负载输入，并停止正在进行的扫描。异常/收尾时随时可调用。返回裁剪后的状态快照。",
       hints=DESTRUCTIVE)
def tool_estop(a: dict) -> Any:
    return _compact(CLIENT.post("/api/estop", {}))


@_tool("lab_limits_set",
       "设置软件保护限值（0.8 s 轮询线程检查）：max_p 负载功率上限(W，默认 150)；"
       "max_i 电源电流上限(A，默认 3，实测超过 1.02 倍脱扣)；max_v 仅保存不参与自动脱扣；"
       "auto_trip=false 可关闭自动脱扣。脱扣动作 = 关闭所有输出/输入。返回裁剪后的状态快照。",
       {"max_v": {"type": "number", "description": "电压限值（仅保存）"},
        "max_i": {"type": "number", "description": "电源电流保护阈值（A）"},
        "max_p": {"type": "number", "description": "负载功率保护阈值（W）"},
        "auto_trip": {"type": "boolean", "description": "是否自动脱扣，默认 true"}},
       (), SAFE_WRITE)
def tool_limits_set(a: dict) -> Any:
    body: dict[str, Any] = {}
    for k in ("max_v", "max_i", "max_p"):
        val = _num(a, k, None, float)
        if val is not None:
            body[k] = val
    at = _bool(a, "auto_trip", None)
    if at is not None:
        body["auto_trip"] = at
    if not body:
        raise LabError("至少提供一个字段: max_v / max_i / max_p / auto_trip")
    CLIENT.post("/api/limits", body)
    # 全量快照不含 limits 字段，改回轻量状态（与 lab_state 同结构，含 limits）
    return CLIENT.get("/api/state")


@_tool("lab_shutdown",
       "关闭 Lab Console 程序：先急停（关全部输出/输入）→ 断开设备 → 删除 api.json → 进程退出。"
       "【会终止正在运行的应用窗口/服务，仅在明确需要收尾退出时调用】。返回 {ok, shutting_down, app_version}。",
       hints=DESTRUCTIVE)
def tool_shutdown(a: dict) -> Any:
    return CLIENT.post("/api/shutdown", {}, timeout=15.0)


# =====================================================================
# MCP / JSON-RPC 主体
# =====================================================================

INSTRUCTIONS = (
    "Lab Console 是本机实验台控制软件（IT6302 电源 / IT8511A+ 电子负载 / Keysight DSOX1102G 示波器）。"
    "本服务架构：AI 客户端 ↔ stdio MCP ↔ 本脚本 ↔ 本机 HTTP API ↔ Lab Console（Lab Console 需已运行）。"
    "典型流程：lab_info 取设备 id（默认 d1 电源 / d2 负载 / d3 示波器）→ lab_connect 连接"
    "（无硬件用 sim=true）→ lab_power_set / lab_power_output / lab_load_set / lab_load_input 控制 → "
    "lab_state 轮询读数。示波器用 lab_scope_wave 取一帧波形；长时间采样用 lab_record_start → "
    "lab_record_stop → lab_record_data 或 lab_record_export；IV 扫描用 lab_sweep_start → 轮询 "
    "lab_sweep_status。结束或异常时调用 lab_estop 关闭全部输出。"
    "注意：设备操作串行执行，连接/扫描进行中其它调用会排队；控制类工具返回的快照已裁剪掉 history/wave 等大字段；"
    "所有量程/通道校验由后端完成，出错会以 isError 结果返回说明。"
)


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class McpServer:
    def __init__(self, debug: bool = False):
        self.debug = debug
        self._wlock = threading.Lock()

    # ---- 输出（直接写 UTF-8 bytes，避免 Windows 文本模式 \r\n 与编码问题）----
    def _write_line(self, obj: Any) -> None:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
        data = text.encode("utf-8")
        with self._wlock:
            buf = getattr(sys.stdout, "buffer", None)
            if buf is not None:
                buf.write(data)
                buf.flush()
            else:  # 极端情况（如被替换成 StringIO）
                sys.stdout.write(text)
                sys.stdout.flush()

    def log(self, *parts: Any) -> None:
        if self.debug:
            try:
                print("[lab-console-mcp]", *parts, file=sys.stderr, flush=True)
            except Exception:  # noqa: BLE001
                pass

    # ---- 初始化协商 ----
    @staticmethod
    def _initialize(params: dict) -> dict:
        pv = params.get("protocolVersion")
        version = pv if pv in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    # ---- 工具调用 ----
    @staticmethod
    def _call_tool(name: str, arguments: Any) -> dict:
        fn = HANDLERS.get(name)
        if fn is None:
            raise RpcError(-32602, f"未知工具: {name}")
        args = arguments if isinstance(arguments, dict) else {}
        is_err = False
        try:
            out = fn(args)
        except LabHttpError as exc:
            out, is_err = {"ok": False, "error": str(exc), "http_status": exc.status}, True
        except LabError as exc:
            out, is_err = {"ok": False, "error": str(exc)}, True
        except Exception as exc:  # noqa: BLE001
            if DEBUG:
                traceback.print_exc(file=sys.stderr)
            out, is_err = {"ok": False, "error": f"内部错误: {type(exc).__name__}: {exc}"}, True
        if not isinstance(out, dict):
            out = {"result": out}
        res: dict[str, Any] = {
            "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
            "structuredContent": out,
        }
        if is_err:
            res["isError"] = True
        return res

    # ---- 方法分发 ----
    def dispatch(self, method: str, params: Any) -> Any:
        if params is None:
            params = {}
        if method == "initialize":
            return self._initialize(params if isinstance(params, dict) else {})
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            if not isinstance(params, dict):
                raise RpcError(-32602, "Invalid params")
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise RpcError(-32602, "Invalid params: 缺少工具名 name")
            return self._call_tool(name, params.get("arguments"))
        if method == "resources/list":
            return {"resources": []}
        if method == "prompts/list":
            return {"prompts": []}
        if method == "logging/setLevel":
            return {}
        raise RpcError(-32601, f"Method not found: {method}")

    # ---- 单条消息 ----
    def handle_message(self, msg: Any) -> Any:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            mid = msg.get("id") if isinstance(msg, dict) else None
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32600, "message": "Invalid Request"}}
        if "id" not in msg:
            # 通知（notifications/initialized、notifications/cancelled …）→ 不回复
            return None
        mid = msg["id"]
        method = msg.get("method")
        try:
            if not isinstance(method, str):
                raise RpcError(-32600, "Invalid Request: 缺少 method")
            result = self.dispatch(method, msg.get("params"))
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except RpcError as exc:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # noqa: BLE001
            if self.debug:
                traceback.print_exc(file=sys.stderr)
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32603, "message": f"Internal error: {exc}"}}

    # ---- stdio 主循环（按行读取；顺序处理，长调用期间后续请求排队）----
    def serve(self) -> int:
        for raw in sys.stdin.buffer:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            self.log("recv:", line[:300])
            try:
                msg = json.loads(line)
            except ValueError as exc:
                self._write_line({"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32700, "message": f"Parse error: {exc}"}})
                continue
            if isinstance(msg, list):
                # 批量请求（旧协议兼容）；2025-06-18 已移除批量，但顺手支持
                if not msg:
                    self._write_line({"jsonrpc": "2.0", "id": None,
                                      "error": {"code": -32600, "message": "Invalid Request"}})
                    continue
                resps = [r for r in (self.handle_message(m) for m in msg) if r is not None]
                if resps:
                    self._write_line(resps)
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                self.log("send:", json.dumps(resp, ensure_ascii=False)[:300])
                self._write_line(resp)
        return 0


def main(argv: list[str] | None = None) -> int:
    global DEBUG, CLIENT
    ap = argparse.ArgumentParser(description="Lab Console MCP 服务（stdio 传输，零第三方依赖）")
    ap.add_argument("--url", default=None,
                    help="Lab Console 服务地址，如 http://127.0.0.1:8765；"
                         "默认依次用 LAB_CONSOLE_URL / %%APPDATA%%/LabConsole/api.json / 8765 端口")
    ap.add_argument("--debug", action="store_true", help="JSON-RPC 往来日志打到 stderr")
    args = ap.parse_args(argv)
    DEBUG = args.debug
    CLIENT = LabClient(args.url)
    for stream in (sys.stderr,):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    try:
        return McpServer(debug=DEBUG).serve()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
