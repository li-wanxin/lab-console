#!/usr/bin/env python3
"""
Lab Console —— 实验室仪器控制台
================================
IT6302 三路直流电源 + IT8511A+ 电子负载 (驱动层支持按型号扩展)

用法:
    python app.py                 # 启动并自动打开浏览器 (http://127.0.0.1:8765)
    python app.py --port 9000 --no-browser

无硬件时可直接选"模拟模式"体验全部功能。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
import threading
import time
import traceback
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request as _urlreq
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse

import recording
import sysenv
from instruments import (
    HAS_SERIAL,
    MODELS,
    InstrumentError,
    list_serial_ports,
)

if getattr(sys, "frozen", False):          # PyInstaller 打包后资源在临时解包目录
    BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"

POLL_INTERVAL = 0.8          # 轮询周期 (秒)
HISTORY_POINTS = 20000       # 数据缓存点数 (约 4.4 小时 @0.8s)
CHART_POINTS = 360           # 界面曲线降采样上限（全量历史均匀取点）
TABLE_POINTS = 200           # 数据表取最近这么多原始点
WAVE_VIEW_BUCKETS = 700      # 示波器运行中的绘图桶数 (min/max 包络 ≤1400 点; 轻量实时)
WAVE_VIEW_BUCKETS_HI = 2400  # 停采原始记录 (最多 10 万点 / 50 MSa/s) 的绘图桶数: 像素级细节

# 程序版本（发布用, 与 setup.iss 的 MyAppVersion 保持一致）; 界面资源版本 v84
APP_VERSION = "0.0.9"
# GitHub 发布仓库（启动时检查更新用）
GITHUB_REPO = "li-wanxin/lab-console"

# 对外 HTTP API 的契约版本（破坏性变更才 +1；增量字段不变）
API_VERSION = 1
# 进程启动时刻（/api/info 的 uptime 用）
APP_START_TS = time.time()


def list_dirs(p: str) -> dict:
    """目录选择器用：列出 p 的子目录；p 为空时列盘符。仅本机监听，无注入面。"""
    if not p:
        return {"path": "", "parent": None, "dirs": sysenv.list_roots()}
    base = Path(p)
    if not base.exists():
        raise FileNotFoundError(f"路径不存在: {base}")
    if not base.is_dir():
        raise NotADirectoryError(f"不是目录: {base}")
    dirs = []
    try:
        for child in sorted(base.iterdir(), key=lambda x: x.name.lower()):
            try:
                if child.is_dir():
                    dirs.append(child.name)
            except OSError:
                pass   # 无权限/系统保留项跳过
    except PermissionError:
        pass
    parent = str(base.parent) if base.parent != base else None
    return {"path": str(base), "parent": parent, "dirs": dirs}


# --------------------------------------------------------------------------- #
# 业务层
# --------------------------------------------------------------------------- #
class Dev:
    """一台仪器实例（电源或负载），可任意数量并存。"""
    _seq = 0

    def __init__(self, role: str, model: str, name: str):
        Dev._seq += 1
        self.id = f"d{Dev._seq}"
        self.role = role                # 'power' | 'load'
        self.model = model
        self.name = name
        self.driver = None
        self.io = threading.RLock()     # 设备 I/O 串行锁 (采集线程与界面操作共用)
        self.pending = {}               # 电源未连接时预置的设定 {ch: {v, i}}, 连接后写入仪器
        self.meta = {"connected": False, "sim": False, "port": "", "baud": 0, "idn": "", "error": ""}
        if role == "power":
            self.channels = {
                n: {"vset": 0.0, "iset": 0.1, "on": False, "v": 0.0, "i": 0.0, "p": 0.0}
                for n in (1, 2, 3)
            }
            self.range = None
            self.state = None
        elif role == "scope":
            # 示波器: 每通道一组测量读数 + 运行状态 + 最近一帧波形
            # vpp / freq 来自仪器自动测量槽位 (:MEASure:RESults? 直读, 测不出时 None);
            # vavg / vrms / vmax / vmin 由本机按当前帧波形计算
            self.channels = {n: {"vpp": None, "vavg": 0.0, "vrms": 0.0, "vmax": 0.0,
                                 "vmin": 0.0, "freq": None, "on": n == 1}
                             for n in (1, 2)}
            self.range = None
            self.state = {"run": True, "wave": {}, "wave_view": {}, "fps": 0.0, "scales": {},
                          "rot": 1, "meas_t": 0.0}
        else:
            self.channels = None
            spec = MODELS["load"].get(model) or MODELS["load"]["IT8511A+"]
            self.range = dict(spec["ranges"])
            self.state = {"mode": "CC", "level": 0.5, "on": False, "v": 0.0, "i": 0.0, "p": 0.0}

    def payload(self) -> dict:
        d = {"id": self.id, "role": self.role, "name": self.name, "model": self.model, **self.meta}
        if self.role == "power":
            d["channels"] = self.channels
        elif self.role == "scope":
            d["channels"] = self.channels
            d["run"] = self.state.get("run", True)
            d["wave"] = dict(self.state.get("wave_view") or {})
            sc = self.state.get("scales") or {}
            chsc = sc.get("ch") or {}

            def _chcfg(n: int) -> dict:
                c = chsc.get(n) or chsc.get(str(n)) or {}
                return {
                    "vdiv": float(c.get("vdiv") or 0.0),
                    "off": float(c.get("off") or 0.0),
                    "coupling": str(c.get("coupling") or ""),
                    "probe": float(c.get("probe") or 0.0),
                    "bw": float(c.get("bw") or 0.0),
                    "invert": bool(c.get("invert")),
                    "imp": str(c.get("imp") or ""),
                }

            d["scope"] = {
                "tdiv": sc.get("tdiv", 0.0),
                "tpos": sc.get("tpos", 0.0),
                "trig": sc.get("trig", 0.0),
                "srate": sc.get("srate", 0.0),
                "fps": round(float(self.state.get("fps", 0.0)), 1),
                "frame": int(self.state.get("frame") or 0),
                "frame_ms": self.state.get("frame_ms", 0),
                # ---- 仪器设置 (全部来自 SCPI 查询: 时基 / 触发 / 采集 / 通道) ----
                "tmode": str(sc.get("tmode") or ""),
                "tref": str(sc.get("tref") or ""),
                "trig_mode": str(sc.get("trig_mode") or ""),
                "trig_src": str(sc.get("trig_src") or ""),
                "trig_slope": str(sc.get("trig_slope") or ""),
                "trig_sweep": str(sc.get("trig_sweep") or ""),
                "trig_status": str(sc.get("trig_status") or ""),
                "trig_holdoff": float(sc.get("trig_holdoff") or 0.0),
                "trig_nrej": bool(sc.get("trig_nrej")),
                "trig_hf": bool(sc.get("trig_hf")),
                "acq_type": str(sc.get("acq_type") or ""),
                "acq_mode": str(sc.get("acq_mode") or ""),
                "acq_points": int(sc.get("acq_points") or 0),
                "overload": bool(sc.get("overload")),
                "ch": {"1": _chcfg(1), "2": _chcfg(2)},
            }
        else:
            d["range"] = self.range
            d.update(self.state)
        return d

    def _build_wave_view(self, ch: int, buckets: int | None = None) -> dict | None:
        """把某通道最近一帧波形降采样成绘图数据 (采集线程内调用, 每帧一次)。

        每个桶取最小/最大两点（包络），而不是简单抽点——否则高频噪声
        在抽点后会产生混叠，画出来是一堆假毛刺。

        buckets 缺省按运行状态自动选: 运行中用 WAVE_VIEW_BUCKETS (700, 轻量实时);
        已停采 (STOP / single 后读到的是原始记录, 最多 10 万点 / 50 MSa/s) 用
        WAVE_VIEW_BUCKETS_HI (2400), 把细节补出来。
        """
        w = (self.state.get("wave") or {}).get(ch)
        ys = (w or {}).get("y") or []
        if not ys:
            return None
        if buckets is None:
            running = bool(getattr(self.driver, "running", True))
            buckets = WAVE_VIEW_BUCKETS if running else WAVE_VIEW_BUCKETS_HI
        per_ch = max(1, int(buckets))
        step = max(1, -(-len(ys) // per_ch))
        pts: list[float] = []
        for i in range(0, len(ys), step):
            seg = ys[i:i + step]
            lo, hi = min(seg), max(seg)
            if seg.index(lo) <= seg.index(hi):
                pts.extend((lo, hi))
            else:
                pts.extend((hi, lo))
        meta = ((self.state.get("scales") or {}).get("ch") or {}).get(ch) or {}
        return {
            "y": [round(float(v), 4) for v in pts],
            "x0": w.get("x0", 0.0),
            # 降采样后的点间隔 (绘图用): 每个桶出 min/max 两个点, 各占半个桶宽 → step*dx0/2。
            # (之前写成 step*dx0, 两倍点数各走一个完整步长, 画出来的波形横向被拉宽 2 倍)
            "dx": w.get("dx", 0.0) * step / 2.0,
            "dx0": w.get("dx", 0.0),            # 原始点间隔 (换算采样率用)
            "n0": len(ys),                      # 原始点数
            "vdiv": meta.get("vdiv", 0.0),
            "off": meta.get("off", 0.0),
        }

    def sample(self) -> dict:
        """一条历史采样的本机数据。"""
        if self.role == "power":
            return {f"ch{n}": [self.channels[n]["v"], self.channels[n]["i"], self.channels[n]["p"]]
                    for n in (1, 2, 3)}
        if self.role == "scope":
            return {"scope": {f"ch{n}": [self.channels[n]["vpp"] or 0.0,
                                          self.channels[n]["freq"] or 0.0]
                              for n in (1, 2)}}
        return {"load": [self.state["v"], self.state["i"], self.state["p"]],
                "lset": [self.state["mode"], self.state["level"]]}


class Bench:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.devices: dict = {}                      # dev_id -> Dev
        self.limits = {"max_v": 30.0, "max_i": 3.0, "max_p": 150.0, "auto_trip": True}
        self.history: deque = deque(maxlen=HISTORY_POINTS)
        self.alerts: deque = deque(maxlen=60)
        self.recordings: dict = {}                   # id -> {id, dev, role, ...}
        self.pending_exports: dict = {}              # 已结束待导出: id -> rec
        self.update_info: dict = {"available": False}
        self._update_etag: str = ""                  # GitHub ETag: 条件请求 304 不消耗 API 配额
        self._update_cache_load()                    # 磁盘缓存: 重启不丢 ETag/上次结果, 首查即 304
        self._rec_seq = 0
        self.sweep = {
            "running": False,
            "type": "load",
            "points": [],
            "progress": 0,
            "total": 0,
            "message": "",
        }
        self._sweep_stop = threading.Event()
        self._busy = False
        self._scope_tick = 0
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        # 示波器独立采集线程: 不受 0.8s 电源/负载轮询节拍限制, 有多少抓多少
        self._scope_thread = threading.Thread(target=self._scope_loop, daemon=True)
        self._scope_thread.start()
        # 启动 3 秒后联网检查更新（失败静默, 不影响使用）
        threading.Thread(target=self._check_update_delayed, daemon=True).start()
        # 默认清单：一台电源 + 一台负载 + 一台示波器（可再增删）
        self.add_instrument("power")
        self.add_instrument("load")
        self.add_instrument("scope")

    # ---------------- 日志 ----------------
    def log(self, level: str, text: str) -> None:
        self.alerts.appendleft({"t": time.time(), "level": level, "text": text})

    # ---------------- 设备查找 ----------------
    def get_dev(self, dev_id) -> Dev:
        dev = self.devices.get(str(dev_id))
        if dev is None:
            raise InstrumentError("设备不存在（可能已被删除）")
        return dev

    # ---------------- 仪器清单：添加 / 删除 ----------------
    def add_instrument(self, role: str, model: str | None = None) -> dict:
        with self.lock:
            if role not in ("power", "load", "scope"):
                raise InstrumentError(f"未知设备角色: {role}")
            catalog = list(MODELS.get(role) or {})
            if model is None:
                model = catalog[0] if catalog else ""
            if model not in catalog:
                raise InstrumentError(f"不支持型号 {model}，可选: {', '.join(catalog)}")
            # 命名取同类设备最大序号 + 1（删除后重加不会与现存设备重名）
            mx = 0
            for d in self.devices.values():
                if d.role == role:
                    try:
                        mx = max(mx, int(d.name.rsplit(" ", 1)[1]))
                    except (ValueError, IndexError):
                        mx = max(mx, sum(1 for x in self.devices.values() if x.role == role))
            n = mx + 1
            prefix = {"power": "电源", "load": "负载", "scope": "示波器"}[role]
            dev = Dev(role, model, f"{prefix} {n}")
            self.devices[dev.id] = dev
            self.log("ok", f"已添加仪器: {dev.name} · {model}（未连接）")
            return self.snapshot()

    def reorder_instruments(self, ids: list) -> dict:
        """按前端给出的 id 顺序重排清单（拖动排序）。"""
        with self.lock:
            order = [str(i) for i in (ids or [])]
            if sorted(order) != sorted(self.devices.keys()):
                raise InstrumentError("设备清单不匹配，无法排序")
            self.devices = {i: self.devices[i] for i in order}
            return self.snapshot()

    def remove_instrument(self, dev_id: str) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            if self.sweep.get("running"):
                self._sweep_stop.set()
            self._disconnect_dev(dev, keep_log=True)
            del self.devices[dev.id]
            self.log("warn", f"已从清单删除仪器: {dev.name} · {dev.model}")
            return self.snapshot()

    # ---------------- 连接 ----------------
    def connect(self, dev_id: str, port: str, baud: int, sim: bool,
                safe_start: bool = True, model: str | None = None) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            # 负载允许在连接时改型号（未连接状态下才连得上，天然安全）
            if dev.role == "load" and model and model != dev.model:
                if model not in MODELS["load"]:
                    raise InstrumentError(f"未知负载型号: {model}")
                dev.model = model
                dev.range = dict(MODELS["load"][model]["ranges"])
            self._disconnect_dev(dev, keep_log=True)
            entry = MODELS[dev.role][dev.model]
            if dev.role == "power":
                if sim:
                    drv = entry["sim"]()
                    # 与清单里第一台模拟负载联动（CH1 拉载演示）
                    for d in self.devices.values():
                        if d.role == "load" and d.driver is not None and d.meta.get("sim"):
                            drv.load = d.driver
                            d.driver.power = drv
                            break
                else:
                    drv = entry["driver"].open(port, baud)
                dev.driver = drv
                dev.meta.update({"connected": True, "sim": bool(sim),
                                 "port": "SIM" if sim else port, "baud": baud if not sim else 0,
                                 "idn": drv.idn, "error": ""})
                self._read_power_setpoints(dev)
                self._apply_power_presets(dev)   # 未连接时的预置设定覆盖仪器默认值
                if safe_start:
                    self._power_all_off(dev)
                self.log("ok", f"{dev.name} 已连接: {dev.meta['idn']} @ {dev.meta['port']}")
            elif dev.role == "scope":
                drv = entry["sim"]() if sim else entry["driver"].open(port, baud)
                dev.driver = drv
                dev.meta.update({"connected": True, "sim": bool(sim),
                                 "port": "SIM" if sim else (port or "USB"),
                                 "baud": 0, "idn": drv.idn, "error": ""})
                dev.state["run"] = bool(getattr(drv, "running", True))
                dev.state["wave"] = {}
                dev.state["fps"] = 0.0
                dev.state["meas_t"] = 0.0
                dev.state["rot"] = 1
                dev.state["frame_gap"] = dev.state.get("frame_gap") or 0.35
                dev.state["watch_t"] = time.time()
                try:
                    dev.state["scales"] = drv.scales()
                except InstrumentError:
                    dev.state["scales"] = {}
                self.log("ok", f"{dev.name}[{dev.model}] 已连接: {dev.meta['idn']} @ {dev.meta['port']}")
            else:
                if sim:
                    drv = entry["sim"](model=dev.model)
                    for d in self.devices.values():
                        if (d.role == "power" and d.driver is not None and d.meta.get("sim")
                                and getattr(d.driver, "load", None) is None):
                            d.driver.load = drv
                            drv.power = d.driver
                            break
                else:
                    drv = entry["driver"].open(port, baud)
                dev.driver = drv
                dev.meta.update({"connected": True, "sim": bool(sim),
                                 "port": "SIM" if sim else port, "baud": baud if not sim else 0,
                                 "idn": drv.idn, "error": ""})
                if safe_start:
                    drv.set_input(False)
                    dev.state["on"] = False
                self.log("ok", f"{dev.name}[{dev.model}] 已连接: {dev.meta['idn']} @ {dev.meta['port']}")
            return self.snapshot()

    def disconnect(self, dev_id: str) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            self._disconnect_dev(dev)
            return self.snapshot()

    def _disconnect_dev(self, dev: Dev, keep_log: bool = False) -> None:
        if dev.driver is not None:
            drv = dev.driver
            try:
                if dev.role == "power":
                    self._power_all_off(dev)
                elif dev.role == "load":
                    drv.set_input(False)
                drv.local()
            except Exception:  # noqa: BLE001
                pass
            try:
                if dev.role == "scope":
                    # 示波器采集线程与界面共用 USB 链路: 必须拿 dev.io 等正在进行的
                    # 传输结束后再关句柄, 否则 dispose 失败句柄泄漏, 重连报
                    # Access denied (只能重启程序/拔插恢复)
                    with dev.io:
                        drv.close()
                        dev.driver = None
                else:
                    drv.close()
                    dev.driver = None
            except Exception:  # noqa: BLE001
                dev.driver = None
            # 解除模拟器之间的联动引用
            for d in self.devices.values():
                if d.role == "power" and d.driver is not None and getattr(d.driver, "load", None) is drv:
                    d.driver.load = None
                if d.role == "load" and d.driver is not None and getattr(d.driver, "power", None) is drv:
                    d.driver.power = None
        dev.meta.update({"connected": False, "sim": False, "port": "", "baud": 0, "idn": "", "error": ""})
        if dev.role == "power":
            for ch in dev.channels.values():
                ch.update({"v": 0.0, "i": 0.0, "p": 0.0, "on": False})
        elif dev.role == "scope":
            for ch in dev.channels.values():
                ch.update({"vpp": None, "vavg": 0.0, "vrms": 0.0, "vmax": 0.0,
                           "vmin": 0.0, "freq": None})
            dev.state["wave"] = {}
            dev.state["wave_view"] = {}
            dev.state["scales"] = {}
        else:
            dev.state.update({"v": 0.0, "i": 0.0, "p": 0.0, "on": False})
        if not keep_log:
            self.log("info", f"{dev.name} 已断开")

    def _power_all_off(self, dev: Dev) -> None:
        if dev.driver is None:
            return
        for ch in (1, 2, 3):
            try:
                dev.driver.set_output(ch, False)
                dev.channels[ch]["on"] = False
            except Exception:  # noqa: BLE001
                pass

    def _read_power_setpoints(self, dev: Dev) -> None:
        if dev.driver is None:
            return
        for ch in (1, 2, 3):
            try:
                v, i = dev.driver.query_setpoints(ch)
                dev.channels[ch]["vset"] = v
                dev.channels[ch]["iset"] = i
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _power_limits(dev: Dev) -> tuple[dict, float]:
        """未连接时的量程校验: 直接取驱动类的 MAX_V/MAX_I, 不依赖已打开的串口。"""
        entry = (MODELS.get(dev.role) or {}).get(dev.model) or {}
        cls = entry.get("driver")
        max_v = getattr(cls, "MAX_V", 30.0)
        if isinstance(max_v, dict):
            max_v = {int(k): float(v) for k, v in max_v.items()}
        else:
            max_v = {1: float(max_v), 2: float(max_v), 3: float(max_v)}
        return max_v, float(getattr(cls, "MAX_I", 3.0))

    def _apply_power_presets(self, dev: Dev) -> None:
        """把未连接时预置的设定写进仪器 (connect 内调用, 在读取仪器档位之后)。"""
        if dev.driver is None or not dev.pending:
            return
        done = []
        for ch, p in list(dev.pending.items()):
            try:
                dev.driver.set_voltage(ch, p["v"])
                dev.driver.set_current(ch, p["i"])
                dev.channels[ch]["vset"] = p["v"]
                dev.channels[ch]["iset"] = p["i"]
                done.append(f"CH{ch} {p['v']:.2f}V/{p['i']:.3f}A")
            except Exception as exc:  # noqa: BLE001
                self.log("warn", f"{dev.name} CH{ch} 预置写入失败: {exc}")
                continue
            dev.pending.pop(ch, None)
        if done:
            self.log("info", f"{dev.name} 已写入连接前预置设定: {'、'.join(done)}")

    # ---------------- 电源控制 ----------------
    def power_set(self, dev_id: str, ch: int, volts: float | None, amps: float | None) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "power":
                raise InstrumentError("该设备不是电源")
            st = dev.channels[ch]
            if dev.driver is None:
                # 未连接: 先记成预置 (按驱动类量程校验), 连接成功后由 connect 写入仪器,
                # 否则连上时读回的仪器默认档位会把用户先设好的参数覆盖掉
                max_v, max_i = self._power_limits(dev)
                vmax = max_v.get(ch, 30.0)
                if volts is not None:
                    if volts < 0 or volts > vmax:
                        raise InstrumentError(f"CH{ch} 电压超出范围 0~{vmax}V")
                    st["vset"] = volts
                if amps is not None:
                    if amps <= 0 or amps > max_i:
                        raise InstrumentError(f"CH{ch} 电流上限超出范围 0~{max_i}A")
                    st["iset"] = amps
                dev.pending[ch] = {"v": st["vset"], "i": st["iset"]}
                self.log("info", f"{dev.name} CH{ch} 预置 {st['vset']:.2f}V / {st['iset']:.3f}A（未连接，连接后自动写入）")
                return self.snapshot()
            if volts is not None:
                vmax = dev.driver.MAX_V[ch]
                if volts < 0 or volts > vmax:
                    raise InstrumentError(f"CH{ch} 电压超出范围 0~{vmax}V")
                dev.driver.set_voltage(ch, volts)
                st["vset"] = volts
            if amps is not None:
                if amps <= 0 or amps > dev.driver.MAX_I:
                    raise InstrumentError(f"CH{ch} 电流上限超出范围 0~{dev.driver.MAX_I}A")
                dev.driver.set_current(ch, amps)
                st["iset"] = amps
            dev.pending.pop(ch, None)
            return self.snapshot()

    def power_output(self, dev_id: str, ch: int | None, on: bool) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "power" or dev.driver is None:
                raise InstrumentError("电源未连接")
            targets = (1, 2, 3) if ch is None else (ch,)
            for c in targets:
                dev.driver.set_output(c, on)
                dev.channels[c]["on"] = on
            self.log("warn" if on else "info",
                     f"{dev.name} CH{','.join(map(str, targets))} 输出 {'开启' if on else '关闭'}")
            return self.snapshot()

    # ---------------- 负载控制 ----------------
    def load_set(self, dev_id: str, mode: str, value: float) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "load" or dev.driver is None:
                raise InstrumentError("负载未连接")
            mode = mode.upper()
            if mode not in ("CC", "CV", "CR", "CW"):
                raise InstrumentError(f"非法模式: {mode}")
            self._check_load_range(dev, mode, value)
            # 与电源 v54 行为一致: 输入接通时改模式/改设定, 必须先关输入,
            # 改完保持 OFF, 由用户手动再开 (避免带载切档冲击)
            was_on = bool(dev.state.get("on"))
            if was_on:
                dev.driver.set_input(False)
                dev.state["on"] = False
                self.log("warn", f"{dev.name} 改设定前已自动关闭输入, 请手动重新开启")
            dev.driver.set_mode(mode)
            dev.driver.set_level(mode, value)
            dev.state["mode"] = mode
            dev.state["level"] = value
            return self.snapshot()

    def load_input(self, dev_id: str, on: bool) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "load" or dev.driver is None:
                raise InstrumentError("负载未连接")
            dev.driver.set_input(on)
            dev.state["on"] = bool(on)
            self.log("warn" if on else "info", f"{dev.name} 输入 {'开启' if on else '关闭'}")
            return self.snapshot()

    @staticmethod
    def _check_load_range(dev: Dev, mode: str, value: float) -> None:
        r = dev.range
        if mode == "CC" and not (0 < value <= r["max_i"]):
            raise InstrumentError(f"CC 电流需在 0~{r['max_i']:g}A")
        if mode == "CV" and not (0 < value <= r["max_v"]):
            raise InstrumentError(f"CV 电压需在 0~{r['max_v']:g}V")
        if mode == "CW" and not (0 < value <= r["max_p"]):
            raise InstrumentError(f"CW 功率需在 0~{r['max_p']:g}W")
        if mode == "CR" and not (0.01 <= value <= r["max_r"]):
            raise InstrumentError(f"CR 电阻需在 0.01~{r['max_r']:g}Ω")

    def selftest(self, dev_id: str) -> dict:
        """逐条发查询, 检查串口链路与命令兼容性。"""
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.driver is None:
                raise InstrumentError("该设备尚未连接")
            driver = dev.driver
            role = dev.role
            lines: list = []
            err = ""

            def q(cmd: str) -> str:
                try:
                    r = driver.raw_query(cmd)
                except Exception as exc:  # noqa: BLE001
                    lines.append(f"{cmd} → 无响应 ({exc})")
                    raise
                lines.append(f"{cmd} → {r}")
                return r

            try:
                if hasattr(driver, "selftest_lines"):
                    # 老款二进制协议负载 (IT8510): 专用自检, 不走 SCPI 文本
                    for line in driver.selftest_lines():
                        lines.append(line)
                else:
                    q("*IDN?")
                    if role == "power":
                        q("SYST:VERS?")
                        for c in (1, 2, 3):
                            driver.select(c)
                            q("VOLT?")
                            q("CURR?")
                    elif role == "scope":
                        for c in (1, 2):
                            q(f":CHANnel{c}:DISPlay?")
                        q(":TIMebase:SCALe?")
                        q(":SYSTem:ERRor?")
                    else:
                        q("FUNC?")
                        q("INP?")
                        q("MEAS:VOLT?")
            except Exception as exc:  # noqa: BLE001
                err = str(exc)

            for line in reversed(lines):
                self.log("info", f"{dev.name}自检 · {line}")
            self.log("ok" if not err else "error",
                     f"{dev.name}自检{'通过' if not err else '未通过: ' + err}")
            return {"ok": not err, "lines": lines, "error": err}

    def estop(self) -> dict:
        self._sweep_stop.set()
        with self.lock:
            for dev in self.devices.values():
                if dev.role == "power":
                    self._power_all_off(dev)
                elif dev.role == "load" and dev.driver is not None:
                    try:
                        dev.driver.set_input(False)
                    except Exception:  # noqa: BLE001
                        pass
                    dev.state["on"] = False
            self.log("error", "紧急停止: 已关闭所有电源输出与负载输入")
            return self.snapshot()

    # ---------------- 更新检查 ----------------
    _UPDATE_CACHE = "update_cache.json"          # sysenv.app_data_dir()/ 下

    def _update_cache_path(self) -> Path:
        return sysenv.app_data_dir() / self._UPDATE_CACHE

    def _recompute_available(self, info: dict) -> None:
        """按当前 APP_VERSION 重算 available。

        磁盘缓存的结果可能是旧版本时代算出的（如从 v0.0.4 升到 v0.0.5 后
        Release 未变、304 命中旧缓存），available 必须以当前版本重新比较。
        """
        tag = str(info.get("latest") or "")
        if not tag:
            return
        try:
            info["available"] = tuple(int(x) for x in tag.split(".")) > \
                                tuple(int(x) for x in APP_VERSION.split("."))
        except ValueError:
            info["available"] = tag != APP_VERSION

    def _update_cache_load(self) -> None:
        """启动时恢复上次 ETag 与检查结果: 重启后的首次检查即可走 304 缓存。"""
        try:
            data = json.loads(self._update_cache_path().read_text("utf-8"))
            self.update_info = dict(data.get("info") or {"available": False})
            self._update_etag = str(data.get("etag") or "")
            self._recompute_available(self.update_info)
        except (OSError, ValueError):
            pass

    def _update_cache_save(self) -> None:
        try:
            p = self._update_cache_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"etag": self._update_etag,
                                     "info": self.update_info}, ensure_ascii=False), "utf-8")
        except OSError:
            pass

    def _check_via_atom(self) -> dict | None:
        """降级通道: releases.atom 订阅源不走 API 配额 (API 403 时用)。

        atom 只含 tag 名与发布链接, 不含附件清单 —— assets 为空时
        update_download 会引导用户到发布页手动下载。
        """
        try:
            import re as _re
            url = f"https://github.com/{GITHUB_REPO}/releases.atom"
            req = _urlreq.Request(url, headers={"User-Agent": f"LabConsole/{APP_VERSION}"})
            with _urlreq.urlopen(req, timeout=8) as resp:
                text = resp.read(1 << 20).decode("utf-8", "replace")
            m = _re.search(r'href="[^"]*/releases/tag/([^"]+)"', text)
            if not m:
                return None
            tag = m.group(1).split("/")[-1].lstrip("vV")
            try:
                newer = tuple(int(x) for x in tag.split(".")) > \
                        tuple(int(x) for x in APP_VERSION.split("."))
            except ValueError:
                newer = tag != APP_VERSION
            return {"latest": tag, "available": newer, "assets": [],
                    "html_url": f"https://github.com/{GITHUB_REPO}/releases/latest",
                    "checked_at": time.time(),
                    "note": "经由订阅源检查（API 限流降级），安装包请到发布页下载"}
        except (URLError, OSError, ValueError):
            return None

    def _check_update_delayed(self) -> None:
        time.sleep(3.0)
        self._check_update_once()

    def _check_update_once(self) -> None:
        """查询 GitHub 最新 Release, 结果存入 update_info; 网络失败静默。

        配额策略: 匿名 API 每 IP 每小时仅 60 次 (共享出口网络极易耗尽, 403)。
        GitHub 对带 If-None-Match 的条件请求返回 304 时**不计数** —— 首次成功
        后记住 ETag, 之后检查都走 304 缓存, 基本不再消耗配额。
        """
        with self.lock:
            prev = dict(self.update_info or {})
            etag = self._update_etag
        info: dict = {"available": False, "checked_at": time.time()}
        try:
            url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
            headers = {
                "User-Agent": f"LabConsole/{APP_VERSION}",
                "Accept": "application/vnd.github+json",
            }
            if etag:
                headers["If-None-Match"] = etag
            req = _urlreq.Request(url, headers=headers)
            try:
                with _urlreq.urlopen(req, timeout=8) as resp:
                    data = json.load(resp)
                new_etag = resp.headers.get("ETag", "")
            except HTTPError as he:
                if he.code == 304 and prev.get("latest"):
                    prev["checked_at"] = time.time()
                    prev.pop("error", None)          # 限流错误随缓存一并清除
                    self._recompute_available(prev)  # 缓存可能出自旧版本时代
                    with self.lock:
                        self.update_info = prev
                    self._update_cache_save()
                    return
                if he.code in (403, 429):
                    # API 配额耗尽 → 降级走 atom 订阅源 (不计配额)
                    alt = self._check_via_atom()
                    if alt:
                        alt["error"] = ("GitHub API 限流，已自动改用订阅源检查"
                                        "（安装包请到发布页下载）")
                        self.log("warn", "GitHub API 限流 (403)，已降级经 releases.atom 检查")
                        with self.lock:
                            self.update_info = alt
                        self._update_cache_save()
                        return
                    info = dict(prev) if prev.get("latest") else info
                    self._recompute_available(info)  # 缓存可能出自旧版本时代
                    info["checked_at"] = time.time()
                    info["error"] = ("GitHub API 限流（403 rate limit exceeded）——匿名接口每 IP 每小时 60 次。"
                                     "请几分钟后再试；也可直接到发布页下载："
                                     "https://github.com/" + GITHUB_REPO + "/releases/latest")
                    self.log("warn", "检查更新被 GitHub 限流 (403)，请稍后再试")
                    with self.lock:
                        self.update_info = info
                    return
                raise
            tag = str(data.get("tag_name", "")).lstrip("vV")
            try:
                latest = tuple(int(x) for x in tag.split("."))
                current = tuple(int(x) for x in APP_VERSION.split("."))
                newer = latest > current
            except ValueError:
                newer = tag != APP_VERSION
            assets = [{"name": a["name"], "url": a["browser_download_url"],
                       "size": a.get("size", 0)}
                      for a in data.get("assets", [])
                      if str(a.get("name", "")).lower().endswith(".exe")]
            info.update({"latest": tag, "available": newer,
                         "html_url": data.get("html_url", ""),
                         "assets": assets})
            if newer:
                self.log("info", f"发现新版本 v{tag}（当前 v{APP_VERSION}），可在界面中选择更新")
            with self.lock:
                self._update_etag = new_etag or etag
                self.update_info = info
            self._update_cache_save()
        except (URLError, OSError, ValueError, KeyError) as exc:
            info["error"] = str(exc)[:200]        # 无网络/代理不通: 静默
            with self.lock:
                self.update_info = info

    def update_check(self) -> dict:
        """手动检查更新: 同步查询 GitHub 并返回最新结果 (供界面按钮调用)。"""
        self._check_update_once()
        with self.lock:
            return dict(self.update_info or {})

    def update_download(self) -> dict:
        """下载最新版并按运行形态处理: 便携版就位替换; 安装版启动安装向导。"""
        with self.lock:
            info = dict(self.update_info or {})
        if not info.get("available"):
            raise InstrumentError("当前已是最新版本，无需更新")
        assets = info.get("assets") or []
        frozen = getattr(sys, "frozen", False)
        exe = Path(sys.executable) if frozen else None
        if exe is None:                            # 开发模式: 引导去发布页
            return {"mode": "dev", "url": info.get("html_url", ""),
                    "message": "开发模式无法自动替换，已打开发布页，请手动下载"}

        # 运行形态判定: 安装版 = Inno 卸载器文件在同目录 (最可靠, {app} 下必有
        # unins000.exe/dat), 或 exe 恰好叫 LabConsole.exe (安装器固定名)。
        # 便携版名 LabConsole-Portable.exe, 不会误判 (2026-11-07 由 ITECH测试台.exe 更名)。
        try:
            has_unins = any(exe.parent.glob("unins*"))
        except OSError:
            has_unins = False
        is_setup = has_unins or exe.name.lower() == "labconsole.exe"
        want = "LabConsole-Setup" if is_setup else "LabConsole-Portable"
        asset = next((a for a in assets if a["name"].startswith(want)), None)
        if asset is None:
            # atom 降级路径没有附件清单: 打开发布页引导手动下载
            import webbrowser
            url = info.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest"
            webbrowser.open(url)
            self.log("info", f"发现新版本 v{info.get('latest')}，已打开发布页，请手动下载 {want} 安装包")
            return {"mode": "manual", "url": url,
                    "message": f"新版本 v{info.get('latest')} 的安装包请在新打开的发布页下载"
                               f"（{want}），下载后运行即可"}

        dest = Path(os.environ.get("TEMP", str(Path.home()))) / asset["name"]
        self.log("info", f"开始下载更新: {asset['name']} ({asset['size'] // 1024 // 1024} MB)")
        try:
            req = _urlreq.Request(asset["url"], headers={"User-Agent": f"LabConsole/{APP_VERSION}"})
            with _urlreq.urlopen(req, timeout=120) as resp, open(dest, "wb") as f:
                while True:
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(f"下载失败（可能需要网络代理）: {exc}")

        if is_setup:
            sysenv.open_external(dest)             # 安装向导接管, 覆盖安装
            self.log("ok", f"更新安装向导已启动 → {dest}")
            # 安装器要覆盖本程序文件: 尽快自动退出释放 LabConsole.exe。
            # 延迟必须短于安装器初始化+AppMutex 检查的耗时, 否则安装器会
            # 弹"请先关闭程序"让用户去关一个已经自己退出的程序 (竞态)
            threading.Timer(0.5, self._exit_for_setup).start()
            return {"mode": "setup", "path": str(dest),
                    "message": "安装向导已启动，本程序将自动关闭，"
                               "按提示完成覆盖安装后重新打开即可"}

    def _exit_for_setup(self) -> None:
        """应用内更新: 启动安装向导后关断仪器输出并退出进程。"""
        try:
            shutdown()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

        # 便携版: 运行中的 exe 允许改名（不允许覆盖），三步就位替换
        new = exe.with_name(exe.stem + "_更新下载.exe")
        old = exe.with_name(exe.stem + "_旧版本.exe")
        try:
            dest.replace(new)
            try:
                old.unlink()
            except OSError:
                pass
            exe.rename(old)
            new.rename(exe)
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(
                f"自动替换失败（{exc}）。新版本已下载到 {new}，"
                f"请关闭本程序后手动将其重命名为「{exe.name}」")
        self.log("ok", "便携版更新已就位，关闭程序后重新打开即为新版本")
        return {"mode": "portable", "path": str(exe),
                "message": "更新已就位！请完全关闭本程序，然后重新打开即为新版本"}

    # ---------------- 轮询 ----------------
    def _poll_loop(self) -> None:
        while True:
            time.sleep(POLL_INTERVAL)
            if self._busy:
                continue
            self.poll_once()

    def poll_once(self) -> None:
        with self.lock:
            for dev in self.devices.values():
                if dev.driver is None:
                    continue
                if dev.role == "power":
                    for ch in (1, 2, 3):
                        try:
                            v, i = dev.driver.measure(ch)
                            st = dev.channels[ch]
                            # 全精度: 不做 round 截断, 保留仪器回读原始值
                            st["v"] = v
                            st["i"] = i
                            st["p"] = v * i
                            dev.meta["error"] = ""
                        except Exception as exc:  # noqa: BLE001
                            dev.meta["error"] = str(exc)
                elif dev.role == "scope":
                    continue          # 示波器由 _scope_loop 独立采集, 不占轮询节拍
                else:
                    try:
                        v, i, p = dev.driver.measure()
                        dev.state.update({"v": v, "i": i, "p": p})
                        dev.meta["error"] = ""
                    except Exception as exc:  # noqa: BLE001
                        dev.meta["error"] = str(exc)

            self._safety_check()
            h = {"t": time.time(), "devs": {d.id: d.sample() for d in self.devices.values()}}
            self.history.append(h)
            if self.recordings:
                for rec in self.recordings.values():
                    dev = self.devices.get(rec["dev"])
                    if dev is not None and h["t"] + 1e-9 >= rec.get("next_t", 0):
                        rec["rows"].append({"t": h["t"], "d": h["devs"][dev.id]})
                        step = rec["interval"]
                        nxt = rec["next_t"] + step
                        while nxt <= h["t"]:   # 中断后追帧，避免密集补点
                            nxt += step
                        rec["next_t"] = nxt

    def mark_watch(self, dev_id: str) -> None:
        """前端在看的设备: 只有被看的示波器才持续采集, 否则暂停以免打扰仪器屏幕。"""
        dev = self.devices.get(str(dev_id))
        if dev is not None and dev.role == "scope":
            dev.state["watch_t"] = time.time()

    def _scope_loop(self) -> None:
        """示波器采集循环: 能抓多快抓多快, 不做人为休眠。

        实测: 设置类查询 1–2ms; :WAVeform:DATA? 固定约 210ms (设备在等一次
        新采集, 与点数无关); 逐条 :MEASure:VPP? 也是 210ms/项, 但
        :MEASure:RESults? 一次取回全部测量只需 75ms。
        于是每帧 = 一次波形查询 (+ 每 0.7s 一次测量查询) ≈ 285ms,
        两通道轮转时界面约 3.5 帧/秒, 单通道约 4.5 帧/秒。
        """
        while True:
            if self._busy:
                time.sleep(0.05)
                continue
            scopes = [d for d in list(self.devices.values())
                      if d.role == "scope" and d.driver is not None]
            if not scopes:
                time.sleep(0.2)
                continue
            for dev in scopes:
                try:
                    self._scope_poll(dev)
                except Exception as exc:  # noqa: BLE001
                    with self.lock:
                        dev.meta["error"] = str(exc)
                    time.sleep(0.15)

    def _scope_poll(self, dev: Dev) -> None:
        drv = dev.driver
        now = time.time()
        # 没人在看 (示波器页未激活) → 不读, 避免频繁打断仪器自身采集导致屏幕闪烁
        if now - float(dev.state.get("watch_t") or 0) > 2.5:
            time.sleep(0.25)
            return
        t0 = time.perf_counter()
        with dev.io:
            if dev.driver is not drv:
                return                        # 等锁期间被断开/重连: 旧句柄不能再碰
            sc = drv.scales()                 # 1–2ms/项, 每帧都取, 前面板改档立刻跟上
            # 运行状态以仪器为准 (Operation Status 的 Run 位): 前面板按 RUN/STOP、
            # 单次触发完成都能同步 —— 单次触发完成 → running=False → 自动切原始记录的高清包络
            if "acq_running" in sc:
                drv.running = bool(sc["acq_running"])
            # 通道开关以仪器为准 (前面板按了也能同步过来)
            onmap = sc.get("ch") or {}
            for c in (1, 2):
                if c in onmap:
                    dev.channels[c]["on"] = bool(onmap[c].get("on"))
            enabled = [c for c in (1, 2) if dev.channels[c].get("on")]
            if not enabled:
                with self.lock:
                    dev.state["wave"] = {}
                time.sleep(0.1)
                return
            if len(enabled) == 2:             # 两通道交替, 每帧只取一路
                ch = enabled[0] if dev.state.get("rot") == 2 else enabled[1]
                dev.state["rot"] = ch
            else:
                ch = enabled[0]
            w = drv.waveform(ch)              # 约 210ms (设备等一次新采集)
            meas = {}
            if now - float(dev.state.get("meas_t") or 0) >= 1.2:
                try:
                    meas = drv.measurements()  # 约 75ms, 一次拿回全部测量
                    dev.state["meas_t"] = time.time()
                except InstrumentError:
                    meas = {}
        dt = max(1e-3, time.perf_counter() - t0)

        with self.lock:
            wave = dev.state.setdefault("wave", {})
            wave[ch] = w
            for c in (1, 2):
                if not dev.channels[c].get("on"):
                    wave.pop(c, None)
                    continue
                if not meas:                 # 非测量帧 (每 1.2s 才读一次): 保留上次的仪器直读值
                    continue
                m = meas.get(c) or meas.get(str(c)) or {}
                if "vpp" in m:
                    dev.channels[c]["vpp"] = m["vpp"]
                if "freq" in m:
                    dev.channels[c]["freq"] = m["freq"]
            # 本机按当前帧波形算的统计量 (Vavg / Vrms / Vmax / Vmin), 与画出的曲线同源
            st = self._scope_local_stats(w.get("y") or [])
            if st:
                dev.channels[ch].update(st)
                mc = (meas.get(ch) or meas.get(str(ch)) or {}) if meas else None
                # 仪器测不出该项 (None) 或还没拿到测量结果时, 用本机峰峰值兜底
                if dev.channels[ch].get("vpp") is None or (mc is not None and "vpp" not in mc):
                    dev.channels[ch]["vpp"] = st["vmax"] - st["vmin"]
            dev.state["scales"] = sc
            view = dev.state.setdefault("wave_view", {})
            for c in (1, 2):
                key = f"ch{c}"             # 前端按 ch1/ch2 取, 键名必须带前缀
                if dev.channels[c].get("on"):
                    built = dev._build_wave_view(c)
                    if built:
                        view[key] = built
                else:
                    view.pop(key, None)
            dev.state["run"] = bool(getattr(drv, "running", True))
            dev.state["frame"] = int(dev.state.get("frame") or 0) + 1
            dev.state["frame_ms"] = round(dt * 1000, 1)
            gap = float(dev.state.get("frame_gap") or 0.0)
            fps = 1.0 / dt
            prev = float(dev.state.get("fps") or 0.0)
            dev.state["fps"] = fps if prev <= 0 else prev * 0.65 + fps * 0.35
            dev.meta["error"] = ""
        # 节流: 补足到设定周期, 降低对仪器自身采集/屏幕的打扰
        # 分段睡: "暂停"档 gap 很大 (86400s), 用户切回其他档位时要立刻醒来,
        # 否则采集线程会一直睡到天亮, 界面卡在 0 帧/秒
        while gap > 0:
            if float(dev.state.get("frame_gap") or 0.0) != gap:
                break                       # 档位被改 → 立即结束等待
            remain = gap - (time.time() - now)
            if remain <= 0:
                break
            time.sleep(min(remain, 0.05))

    def scope_action(self, dev_id: str, action: str) -> dict:
        """示波器操作: run / stop / single / auto / ch1 / ch2 (通道开关)。"""
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "scope":
                raise InstrumentError("该设备不是示波器")
            if dev.driver is None:
                raise InstrumentError(f"{dev.name} 未连接")
        drv = dev.driver
        # 采集线程与界面操作共用同一条 USB 链路, 必须串行
        with dev.io:
            if action == "run":
                drv.run()
                self.log("info", f"{dev.name} 开始采集")
            elif action == "stop":
                drv.stop()
                self.log("info", f"{dev.name} 停止采集")
            elif action == "single":
                drv.single()
                self.log("info", f"{dev.name} 单次触发")
            elif action == "auto":
                self.log("info", f"{dev.name} 自动设置 (Auto Setup)…")
                drv.autoscale()
                self.log("info", f"{dev.name} 自动设置完成")
            elif action.startswith("rate:"):
                mode = action.split(":", 1)[1]
                gaps = {"fast": 0.0, "mid": 0.35, "slow": 1.0, "pause": 86400.0}
                if mode not in gaps:
                    raise InstrumentError(f"未知刷新档位: {mode}")
                dev.state["frame_gap"] = gaps[mode]
                self.log("info", f"{dev.name} 采集节流: {mode}")
            elif action in ("ch1", "ch2"):
                ch = int(action[-1])
                on = not bool(dev.channels[ch].get("on"))
                drv.set_channel(ch, on)
                dev.channels[ch]["on"] = on
                if not on:
                    dev.state.get("wave", {}).pop(ch, None)
                self.log("info", f"{dev.name} CH{ch} {'开启' if on else '关闭'}")
            else:
                raise InstrumentError(f"未知示波器操作: {action}")
            try:
                dev.state["scales"] = drv.scales()   # 立即刷新档位显示
            except InstrumentError:
                pass
        with self.lock:
            dev.state["run"] = bool(getattr(drv, "running", True))
            return self.snapshot()

    @staticmethod
    def _scope_local_stats(ys: list) -> dict:
        """本机按当前帧波形计算的统计量 (与界面画出的曲线同源)。

        仪器同时只有 4 个自动测量槽位 (已被 CH1/CH2 的 Pk-Pk 与 频率 占满), 所以
        Vavg / Vrms / Vmax / Vmin 由本机对回读波形直接算; 波形是 8 位量化值, 精度受
        垂直量化限制 (约量程的 1/256), 作补充显示; Pk-Pk / 频率 仍以仪器测量为准。
        """
        vals = [float(v) for v in (ys or []) if isinstance(v, (int, float)) and v == v]
        if not vals:
            return {}
        n = len(vals)
        return {
            "vavg": sum(vals) / n,
            "vrms": math.sqrt(sum(v * v for v in vals) / n),
            "vmax": max(vals),
            "vmin": min(vals),
        }

    @staticmethod
    def _envelope(ys: list[float], max_points: int) -> tuple[list[float], int]:
        """按 min/max 包络把 ys 压到不超过 max_points 个点; 返回 (新数组, 每桶原始点数)。"""
        n0 = len(ys)
        per = max(1, max_points // 2)          # 每对 (min,max) 两点
        step = max(1, -(-n0 // per))
        pts: list[float] = []
        for i in range(0, n0, step):
            seg = ys[i:i + step]
            lo, hi = min(seg), max(seg)
            if seg.index(lo) <= seg.index(hi):
                pts.extend((lo, hi))
            else:
                pts.extend((hi, lo))
        return pts, step

    def _pack_wave(self, dev: Dev, ch: int, w: dict, sc: dict, run_state: bool,
                   max_points: int, fresh: bool, ts: float) -> dict:
        """把一帧原始波形组装成对外统一结构 (scope_wave / scope_capture 共用)。

        调用方须持有 self.lock。
        """
        meta = dict(dev.channels[ch])
        csc = (sc.get("ch") or {}).get(ch) or (sc.get("ch") or {}).get(str(ch)) or {}
        ys = list(w.get("y") or [])
        dx0 = float(w.get("dx") or 0.0)
        x0 = float(w.get("x0") or 0.0)
        n0 = len(ys)
        out = {
            "dev": dev.id, "ch": ch, "fresh": bool(fresh), "ts": ts,
            "x0": x0, "dx": dx0, "n": n0, "n_original": n0,
            "t_end": (x0 + (n0 - 1) * dx0) if n0 else x0,   # 时间: t[i] = x0 + i*dx
            "vdiv": float(csc.get("vdiv") or 0.0),
            "off": float(csc.get("off") or 0.0),
            "tdiv": float(sc.get("tdiv") or 0.0),
            "tpos": float(sc.get("tpos") or 0.0),
            "trig": float(sc.get("trig") or 0.0),
            "srate": float(sc.get("srate") or 0.0),
            "run": bool(run_state),
            "vpp": float(meta.get("vpp") or 0.0),
            "vavg": float(meta.get("vavg") or 0.0),
            "freq": float(meta.get("freq") or 0.0),
            "downsampled": False,
        }
        if max_points > 1 and n0 > max_points:
            pts, step = self._envelope(ys, max_points)
            out["y"] = [round(float(v), 6) for v in pts]
            out["dx"] = dx0 * step / 2.0      # 每桶 min/max 两点各占半个桶宽 (否则横向拉宽 2 倍)
            out["n"] = len(pts)
            out["downsampled"] = True
        else:
            out["y"] = [round(float(v), 6) for v in ys]
        return out

    def scope_capture(self, dev_id: str, max_points: int = 0) -> dict:
        """高清单次抓取: 读每路已开启通道的原始记录 (停采后最多 10 万点 / 50 MSa/s)。

        - 运行中: 先 :STOP → 读完 → 自动 :RUN 恢复 (约 0.3~0.5 s, 仪器屏幕会闪一下);
        - 已停采 (STOP / single 后): 直接读当前冻结的记录, 不改变运行状态。
        返回 {ok, dev, was_run, run, tdiv, trig, srate, ts, channels: {"1": 帧, "2": 帧}},
        每帧结构与 scope_wave 相同; max_points=0 返回全部原始点。
        """
        try:
            max_points = int(max_points or 0)
        except (TypeError, ValueError):
            raise InstrumentError("参数需为整数: max_points")
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "scope":
                raise InstrumentError("该设备不是示波器")
            if dev.driver is None:
                raise InstrumentError(f"{dev.name} 未连接")
        drv = dev.driver
        ts = time.time()
        frames: dict[int, dict] = {}
        with dev.io:                       # 整个过程独占 USB 链路: 采集线程不会插进来读到半截
            sc = drv.scales()
            onmap = sc.get("ch") or {}
            enabled = [c for c in (1, 2)
                       if bool((onmap.get(c) or onmap.get(str(c)) or {}).get("on"))]
            if not enabled:
                raise InstrumentError("示波器没有开启的通道")
            was_run = bool(getattr(drv, "running", True))
            if was_run:
                drv.stop()
                time.sleep(0.02)           # 等 STOP 生效后再取记录
            try:
                for c in enabled:
                    frames[c] = drv.waveform(c)
                try:
                    meas = drv.measurements()
                except InstrumentError:
                    meas = {}
                try:
                    sc = drv.scales()      # 取完重新读档位, 与数据同一时刻
                except InstrumentError:
                    pass
            finally:
                if was_run:
                    drv.run()              # 无论读取是否出错都恢复 RUN
        with self.lock:
            wave = dev.state.setdefault("wave", {})
            sc_ch = sc.get("ch") or {}
            for c in (1, 2):
                om = sc_ch.get(c) or sc_ch.get(str(c)) or {}
                if "on" in om:
                    dev.channels[c]["on"] = bool(om["on"])
            for c in enabled:
                w = frames[c]
                wave[c] = w
                m = meas.get(c) or meas.get(str(c)) or {}
                if "vpp" in m:
                    dev.channels[c]["vpp"] = m["vpp"]
                if "freq" in m:
                    dev.channels[c]["freq"] = m["freq"]
                st = self._scope_local_stats(w.get("y") or [])
                if st:
                    dev.channels[c].update(st)
                    if "vpp" not in m:
                        dev.channels[c]["vpp"] = st["vmax"] - st["vmin"]
            for c in (1, 2):
                if not dev.channels[c].get("on"):
                    wave.pop(c, None)
            dev.state["scales"] = sc
            run_state = bool(getattr(drv, "running", True))
            dev.state["run"] = run_state
            view = dev.state.setdefault("wave_view", {})
            for c in (1, 2):
                key = f"ch{c}"
                if dev.channels[c].get("on"):
                    built = dev._build_wave_view(c)
                    if built:
                        view[key] = built
                else:
                    view.pop(key, None)
            chs = {str(c): self._pack_wave(dev, c, frames[c], sc, run_state,
                                           max_points, True, ts)
                   for c in enabled}
            return {
                "ok": True, "dev": dev.id, "was_run": was_run, "run": run_state, "ts": ts,
                "tdiv": float(sc.get("tdiv") or 0.0),
                "tpos": float(sc.get("tpos") or 0.0),
                "trig": float(sc.get("trig") or 0.0),
                "srate": float(sc.get("srate") or 0.0),
                "channels": chs,
            }

    def scope_wave(self, dev_id, ch: int = 1, fresh: bool = True,
                   max_points: int = 0) -> dict:
        """供自动化/外部程序取一帧示波器波形（不依赖界面是否在看示波器页）。

        fresh=True  立即向仪器要一帧（运行中约 0.25–0.5s；需已连接）
        fresh=False 直接用采集线程缓存的最近一帧（无缓存时自动改为现场抓取）
        max_points  0 = 返回全部点（MAXimum：运行中约 6.25 万点，停采 10 万点）；
                    >1 时按 min/max 包络压缩到不超过该点数（保留极值，避免混叠）
        """
        try:
            ch = int(ch)
            max_points = int(max_points or 0)
        except (TypeError, ValueError):
            raise InstrumentError("参数需为整数: ch / max_points")
        if ch not in (1, 2):
            raise InstrumentError("通道只能是 1 或 2")
        with self.lock:
            dev = self.get_dev(dev_id)
            if dev.role != "scope":
                raise InstrumentError("该设备不是示波器")
            if dev.driver is None:
                raise InstrumentError(f"{dev.name} 未连接")
            cached = (dev.state.get("wave") or {}).get(ch)
            cached_sc = dev.state.get("scales") or {}
        drv = dev.driver
        ts = time.time()
        w = None if fresh else cached
        if w is None:
            fresh = True
        sc = cached_sc
        if fresh:
            with dev.io:                     # 与采集线程共用 USB 链路, 必须串行
                w = drv.waveform(ch)
                try:
                    sc = drv.scales()
                except InstrumentError:
                    pass
                try:
                    meas = drv.measurements()   # 约 75ms, 四个测量槽位一次取回
                except InstrumentError:
                    meas = {}
            with self.lock:
                wave = dev.state.setdefault("wave", {})
                wave[ch] = w
                if sc:
                    dev.state["scales"] = sc
                for c in (1, 2):
                    m = meas.get(c) or meas.get(str(c)) or {}
                    if "vpp" in m:
                        dev.channels[c]["vpp"] = m["vpp"]
                    if "freq" in m:
                        dev.channels[c]["freq"] = m["freq"]
                st = self._scope_local_stats(w.get("y") or [])
                m = meas.get(ch) or meas.get(str(ch)) or {}
                if st:
                    dev.channels[ch].update(st)
                    if "vpp" not in m:
                        dev.channels[ch]["vpp"] = st["vmax"] - st["vmin"]
                dev.state["run"] = bool(getattr(drv, "running", True))
                built = dev._build_wave_view(ch)
                if built:
                    dev.state.setdefault("wave_view", {})[f"ch{ch}"] = built
        with self.lock:
            run_state = bool(dev.state.get("run", getattr(drv, "running", True)))
            sc = dev.state.get("scales") or sc
            return self._pack_wave(dev, ch, w, sc, run_state, max_points, fresh, ts)

    def _safety_check(self) -> None:
        """软件保护: 负载功率/电源电流越限自动脱扣。"""
        if not self.limits.get("auto_trip"):
            return
        lim_p = self.limits["max_p"]
        lim_i = self.limits["max_i"]
        trip = False
        for dev in self.devices.values():
            if dev.role == "load":
                if dev.driver is not None and dev.state["on"] and dev.state["p"] > lim_p:
                    trip = True
                    self.log("error", f"{dev.name} 功率 {dev.state['p']:.1f}W 超过上限 {lim_p}W, 已自动脱扣")
            elif dev.role == "power":
                for ch in (1, 2, 3):
                    if dev.channels[ch]["on"] and dev.channels[ch]["i"] > lim_i * 1.02:
                        trip = True
                        self.log("error", f"{dev.name} CH{ch} 电流 {dev.channels[ch]['i']:.2f}A 超过上限 {lim_i}A, 已自动脱扣")
        if trip:
            for dev in self.devices.values():
                if dev.role == "power":
                    self._power_all_off(dev)
                elif dev.driver is not None:
                    try:
                        dev.driver.set_input(False)
                    except Exception:  # noqa: BLE001
                        pass
                    dev.state["on"] = False

    # ---------------- 扫描 ----------------
    def start_sweep(self, cfg: dict) -> dict:
        with self.lock:
            if self._busy:
                raise InstrumentError("已有扫描任务在运行")
            pdev = self.get_dev(cfg.get("pdev", ""))
            ldev = self.get_dev(cfg.get("ldev", ""))
            if pdev.role != "power" or ldev.role != "load":
                raise InstrumentError("扫描需要选择一台电源与一台负载")
            if pdev.driver is None or ldev.driver is None:
                raise InstrumentError("扫描需要所选电源与负载同时连接")
            self._sweep_stop.clear()
            self._busy = True
            self.sweep = {
                "running": True,
                "type": cfg.get("type", "load"),
                "points": [],
                "progress": 0,
                "total": 0,
                "message": "准备中",
                "pdev": pdev.id,
                "ldev": ldev.id,
                "pdev_name": pdev.name,
                "ldev_name": ldev.name,
            }
            threading.Thread(target=self._run_sweep, args=(pdev.id, ldev.id, cfg), daemon=True).start()
            return self.snapshot()

    def stop_sweep(self) -> dict:
        self._sweep_stop.set()
        self.sweep["message"] = "正在停止…"
        return self.snapshot()

    def _run_sweep(self, pdev_id: str, ldev_id: str, cfg: dict) -> None:
        self._busy = True
        try:
            with self.lock:
                pdev = self.devices.get(pdev_id)
                ldev = self.devices.get(ldev_id)
                if pdev is None or ldev is None:
                    raise InstrumentError("扫描设备已被删除")
            ch = int(cfg.get("ch", 1))
            dwell = max(0.05, float(cfg.get("dwell_ms", 400)) / 1000.0)
            safe_end = bool(cfg.get("safe_end", True))
            try:
                if cfg.get("type", "load") == "load":
                    self._sweep_load(pdev, ldev, cfg, ch, dwell)
                else:
                    self._sweep_psu(pdev, ldev, cfg, ch, dwell)
            except Exception as exc:  # noqa: BLE001
                self.sweep["message"] = f"扫描中断: {exc}"
                self.log("error", f"扫描中断: {exc}")
                traceback.print_exc()
            finally:
                with self.lock:
                    if safe_end and pdev.driver is not None and ldev.driver is not None:
                        try:
                            pdev.driver.set_output(ch, False)
                            pdev.channels[ch]["on"] = False
                            ldev.driver.set_input(False)
                            ldev.state["on"] = False
                        except Exception:  # noqa: BLE001
                            pass
                    self.sweep["running"] = False
                    if not self.sweep["message"].startswith("扫描中断"):
                        self.sweep["message"] = "已完成" if not self._sweep_stop.is_set() else "已停止"
                    self.log("ok", f"扫描{self.sweep['message']}, 共 {len(self.sweep['points'])} 点")
                    self._busy = False
        except Exception as exc:  # noqa: BLE001
            self._busy = False
            self.sweep["running"] = False
            self.sweep["message"] = f"扫描中断: {exc}"
            self.log("error", f"扫描中断: {exc}")

    def _sweep_load(self, pdev: Dev, ldev: Dev, cfg: dict, ch: int, dwell: float) -> None:
        """负载电流扫描: 电源恒压, 负载 CC 从 I1 扫到 I2, 观察电源输出 V-I 特性。"""
        v_fixed = float(cfg["v_fixed"])
        i_start = float(cfg["start"])
        i_end = float(cfg["end"])
        step = abs(float(cfg["step"])) or 0.1
        i_limit = float(cfg.get("i_limit", 3.0))
        if v_fixed <= 0 or v_fixed > pdev.driver.MAX_V[ch]:
            raise InstrumentError(f"电源电压需在 0~{pdev.driver.MAX_V[ch]}V")
        if i_limit > pdev.driver.MAX_I:
            raise InstrumentError("电源限流值超出范围")
        if i_end <= i_start:
            raise InstrumentError("终止电流需大于起始电流")
        r = ldev.range
        if max(abs(i_start), abs(i_end)) > r["max_i"]:
            raise InstrumentError(f"扫描电流超过负载 {r['max_i']:g}A 上限")
        if v_fixed * min(i_end, i_limit) > r["max_p"] * 1.05:
            raise InstrumentError(f"扫描功率可能超过负载 {r['max_p']:g}W, 请降低电压或电流")

        n = max(1, min(int(round((i_end - i_start) / step)) + 1, 400))

        with self.lock:
            pdev.driver.set_voltage(ch, v_fixed)
            pdev.driver.set_current(ch, i_limit)
            pdev.driver.set_output(ch, True)
            pdev.channels[ch]["on"] = True
            pdev.channels[ch]["vset"] = v_fixed
            pdev.channels[ch]["iset"] = i_limit

            ldev.driver.set_mode("CC")
            ldev.driver.set_input(True)
            ldev.state["on"] = True
            ldev.state["mode"] = "CC"
            self.sweep["total"] = n

        time.sleep(0.3)

        for k in range(n):
            if self._sweep_stop.is_set():
                break
            target = max(0.0, min(i_start + k * step, r["max_i"]))
            with self.lock:
                ldev.driver.set_level("CC", target)
                ldev.state["level"] = target

            time.sleep(dwell)

            if self._sweep_stop.is_set():
                break
            with self.lock:
                pv, pi = pdev.driver.measure(ch)
                lv, li, lp = ldev.driver.measure()
                pdev.channels[ch].update({"v": pv, "i": pi, "p": pv * pi})
                ldev.state.update({"v": lv, "i": li, "p": lp})
                self.sweep["points"].append(
                    {
                        "set": target,
                        "v": lv,
                        "i": li,
                        "p": lp,
                        "vpsu": pv,
                        "ipsu": pi,
                    }
                )
                self.sweep["progress"] = k + 1

            if lp > self.limits["max_p"]:
                self.sweep["message"] = "触发功率保护, 扫描提前结束"
                break

    def _sweep_psu(self, pdev: Dev, ldev: Dev, cfg: dict, ch: int, dwell: float) -> None:
        """电源电压扫描: 负载恒流, 电源电压从 V1 扫到 V2, 观察被测件/回路 I-V 特性。"""
        v_start = float(cfg["start"])
        v_end = float(cfg["end"])
        step = abs(float(cfg["step"])) or 0.1
        i_load = float(cfg["i_load"])
        i_limit = float(cfg.get("i_limit", 3.0))
        if max(v_start, v_end) > pdev.driver.MAX_V[ch]:
            raise InstrumentError(f"电压超过 CH{ch} 上限 {pdev.driver.MAX_V[ch]}V")
        if i_limit > pdev.driver.MAX_I:
            raise InstrumentError("电源限流值超出范围")
        r = ldev.range
        if i_load > r["max_i"]:
            raise InstrumentError(f"负载电流超过 {r['max_i']:g}A")
        if v_end <= v_start:
            raise InstrumentError("终止电压需大于起始电压")

        n = max(1, min(int(round((v_end - v_start) / step)) + 1, 400))

        with self.lock:
            ldev.driver.set_mode("CC")
            ldev.driver.set_level("CC", i_load)
            ldev.driver.set_input(True)
            ldev.state.update({"on": True, "mode": "CC", "level": i_load})
            pdev.driver.set_current(ch, i_limit)
            pdev.channels[ch]["iset"] = i_limit

            pdev.driver.set_voltage(ch, v_start)
            pdev.driver.set_output(ch, True)
            pdev.channels[ch]["on"] = True
            self.sweep["total"] = n

        time.sleep(0.4)

        for k in range(n):
            if self._sweep_stop.is_set():
                break
            target = max(0.0, min(v_start + k * step, pdev.driver.MAX_V[ch]))
            with self.lock:
                pdev.driver.set_voltage(ch, target)
                pdev.channels[ch]["vset"] = target

            time.sleep(dwell)

            if self._sweep_stop.is_set():
                break
            with self.lock:
                pv, pi = pdev.driver.measure(ch)
                lv, li, lp = ldev.driver.measure()
                pdev.channels[ch].update({"v": pv, "i": pi, "p": pv * pi})
                ldev.state.update({"v": lv, "i": li, "p": lp})
                self.sweep["points"].append(
                    {
                        "set": target,
                        "v": lv,
                        "i": li,
                        "p": lp,
                        "vpsu": pv,
                        "ipsu": pi,
                    }
                )
                self.sweep["progress"] = k + 1

            if lp > self.limits["max_p"]:
                self.sweep["message"] = "触发功率保护, 扫描提前结束"
                break

    def sweep_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["设定值", "负载电压_V", "负载电流_A", "功率_W", "电源电压_V", "电源电流_A"])
        for p in self.sweep["points"]:
            w.writerow([p["set"], p["v"], p["i"], p["p"], p["vpsu"], p["ipsu"]])
        return buf.getvalue()

    def export(self, role: str) -> tuple:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        if role == "sweep":
            return f"IV扫描_{stamp}.csv", self.sweep_csv()
        raise InstrumentError(f"未知数据类型: {role}")

    # ---------------- 记录 ----------------
    def _rec_list(self) -> list:
        return [
            {"id": r["id"], "dev": r["dev"], "role": r["role"], "channels": r["channels"],
             "outputs": r.get("outputs") or [], "interval": r.get("interval", POLL_INTERVAL),
             "t0": r["t0"], "path": r["path"], "count": len(r["rows"])}
            for r in self.recordings.values()
        ]

    def record_start(self, dev_id: str, channels: list, path: str, outputs: list | None = None,
                     interval: float | None = None) -> dict:
        with self.lock:
            dev = self.get_dev(dev_id)
            role = dev.role
            if role == "scope":
                raise InstrumentError("示波器暂不支持记录导出（波形可截图/后续版本补充）")
            chans: list = []
            rec_outs: list = []
            if role == "power":
                if outputs:
                    for o in outputs:
                        try:
                            chs = sorted({int(c) for c in (o.get("chs") or [])})
                        except (TypeError, ValueError, AttributeError):
                            chs = []
                        chs = [c for c in chs if c in (1, 2, 3)]
                        if not chs:
                            raise InstrumentError("记录输出配置无效")
                        label = str(o.get("label") or ("CH" + "+CH".join(map(str, chs))))
                        rec_outs.append({"chs": chs, "series": bool(o.get("series")), "label": label})
                else:
                    try:
                        chans = sorted({int(c) for c in (channels or [])})
                    except (TypeError, ValueError):
                        chans = []
                    chans = [c for c in chans if c in (1, 2, 3)]
                    rec_outs = [{"chs": [c], "series": False, "label": f"CH{c}"} for c in chans]
                if not rec_outs:
                    raise InstrumentError("请至少选择一个记录通道")
                chans = sorted({c for o in rec_outs for c in o["chs"]})
            path = str(path or "").strip()
            if not path:
                path = f"{dev.name.replace(' ', '')}记录_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"
            # 统一导出为 Excel 工作簿 (.xlsx)。不用 .xlsm: Excel 要求 xlsm 内部
            # 必须携带 VBA 宏项目, 无宏的 xlsm 会被 Excel 拒绝打开 (实测 2026-11-05)。
            if not path.lower().endswith(".xlsx"):
                path = str(Path(path).with_suffix(".xlsx"))
            target = Path(path)
            try:
                if str(target.parent) not in ("", "."):
                    target.parent.mkdir(parents=True, exist_ok=True)
            except Exception as exc:  # noqa: BLE001
                raise InstrumentError(f"存储目录不可用: {exc}")
            for r in list(self.recordings.values()) + list(self.pending_exports.values()):
                if Path(r["path"]) == Path(path):
                    raise InstrumentError(f"该文件已被记录 #{r['id']} 使用，请换个文件名")
            self._rec_seq += 1
            # 记录采样间隔：最小为轮询周期 0.8s，可放宽到 1h 以降低数据量
            try:
                iv = float(interval) if interval not in (None, "", "follow") else POLL_INTERVAL
            except (TypeError, ValueError):
                iv = POLL_INTERVAL
            iv = min(max(iv, POLL_INTERVAL), 3600.0)
            t0 = time.time()
            rec = {"id": self._rec_seq, "dev": dev.id, "role": role, "channels": chans,
                   "outputs": rec_outs, "t0": t0, "path": path, "rows": [],
                   "interval": iv, "next_t": t0 + iv,
                   # 导出概览用: 开始时固化仪器信息
                   "dev_name": dev.name, "dev_model": dev.model,
                   "dev_idn": (dev.meta or {}).get("idn", "")}
            self.recordings[rec["id"]] = rec
            what = " + ".join(o["label"] for o in rec_outs) if role == "power" else dev.name
            self.log("info", f"开始记录 #{rec['id']} · {dev.name} · {what} · {iv:g}s/点 → {path}")
            return {"id": rec["id"], "t0": rec["t0"], "path": path, "interval": iv,
                    "channels": chans, "recordings": self._rec_list()}

    def record_stop(self, rid: int) -> dict:
        """结束记录: 停止采样并挂起等待导出（前端弹导出选项对话框）。"""
        with self.lock:
            rec = self.recordings.pop(int(rid), None)
            if rec is None:
                raise InstrumentError("记录不存在或已结束")
            rec["t1"] = time.time()
            self.pending_exports[int(rec["id"])] = rec
        self.log("info", f"记录 #{rec['id']} 已结束 ({len(rec['rows'])} 点), 等待导出 → {rec['path']}")
        return {"stopped": True, "id": rec["id"], "path": rec["path"],
                "count": len(rec["rows"]), "dev": rec["dev"]}

    def record_discard(self, rid: int) -> dict:
        """丢弃一条已结束未导出的记录。"""
        with self.lock:
            rec = self.pending_exports.pop(int(rid), None)
            if rec is None:
                raise InstrumentError("没有这条待导出记录")
        self.log("info", f"记录 #{rec['id']} 已丢弃 ({len(rec['rows'])} 点未导出)")
        return {"ok": True}

    def record_export(self, rid: int, overview: bool = True, chart: bool = True) -> dict:
        """导出已结束的记录为 .xlsm; 可选概览页(第一页)与曲线图页(最后一页)。"""
        if not recording.HAS_XLSX:
            raise InstrumentError("未安装 openpyxl, 无法导出 Excel; 请 pip install openpyxl")
        with self.lock:
            rec = self.pending_exports.get(int(rid))
            if rec is None:
                raise InstrumentError("没有这条待导出记录")
            rows = list(rec["rows"])
            path = rec["path"]
            overview = bool(overview)
            chart = bool(chart)
        try:
            recording.write_recording_xlsx(rec, rows, overview, chart)
        except PermissionError:
            raise InstrumentError(
                "文件正被占用，无法写出——通常是因为它已用 Excel/WPS 打开。"
                "请关闭 Excel 后，在记录条上点「导出 Excel」重试；记录数据未丢失。")
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(f"写出 Excel 失败: {exc}")
        with self.lock:
            self.pending_exports.pop(int(rid), None)
        what = "概览 + " if overview else ""
        what += "曲线图 + " if chart else ""
        self.log("ok", f"记录 #{rec['id']} 已导出 {len(rows)} 点 ({what.rstrip(' + ')}) → {path}")
        return {"ok": True, "path": path, "count": len(rows),
                "overview": overview, "chart": chart}

    def record_data(self, rid) -> dict:
        """取一条记录的采样数据（面向自动化/外部程序）。

        rid 可以是录制中的，也可以是已停止待导出的；导出/丢弃后记录即消失。
        返回 {columns, rows}，rows 第一列 t 为 epoch 秒，其余列与 columns[1:] 对应。
        """
        try:
            rid_i = int(rid)
        except (TypeError, ValueError):
            raise InstrumentError("缺少或非法的记录 id")
        with self.lock:
            rec = self.recordings.get(rid_i) or self.pending_exports.get(rid_i)
            if rec is None:
                raise InstrumentError("记录不存在（可能已导出或被丢弃）")
            status = "recording" if rid_i in self.recordings else "stopped"
            rows = list(rec["rows"])
            meta = {
                "id": rid_i, "dev": rec["dev"], "role": rec["role"],
                "channels": rec.get("channels"), "outputs": rec.get("outputs") or [],
                "interval": rec.get("interval", POLL_INTERVAL),
                "t0": rec.get("t0"),
                "t1": rec.get("t1") or (rows[-1]["t"] if rows else rec.get("t0")),
                "path": rec.get("path"), "count": len(rows), "status": status,
            }
        cols = recording.rec_columns(rec)
        names = ["t"] + [c[0] for c in cols[1:]]
        out_rows = []
        for h in rows:
            line = [h["t"]]
            for _, fn in cols[1:]:
                try:
                    line.append(fn(h))
                except Exception:  # noqa: BLE001
                    line.append(None)
            out_rows.append(line)
        meta.update({"columns": names, "rows": out_rows})
        return meta

    def state(self) -> dict:
        """轻量状态快照（面向自动化轮询）：实时值 + 状态摘要，不含历史曲线与波形载荷。

        与 snapshot() 的区别: 去掉 history/recent/models/ports 以及示波器 wave
        （波形请用 scope_wave / GET /api/scope/wave 单独取）。
        """
        with self.lock:
            devs = []
            for d in self.devices.values():
                p = d.payload()
                if d.role == "scope":
                    p.pop("wave", None)
                devs.append(p)
            return {
                "ts": time.time(),
                "app_version": APP_VERSION,
                "api_version": API_VERSION,
                "devices": devs,
                "limits": dict(self.limits),
                "sweep": {k: self.sweep.get(k) for k in
                          ("running", "type", "progress", "total", "message")},
                "busy": bool(self._busy),
                "buffered": len(self.history),
                "recordings": self._rec_list(),
                "pending": [
                    {"id": r["id"], "dev": r["dev"], "role": r["role"],
                     "t0": r["t0"], "path": r["path"], "count": len(r["rows"])}
                    for r in self.pending_exports.values()
                ],
                "alerts": list(self.alerts)[:10],
            }

    # ---------------- 快照 ----------------
    def snapshot(self) -> dict:
        with self.lock:
            raw = list(self.history)
            # 曲线数据：对全量历史均匀降采样到 CHART_POINTS → 横轴时间跨度随记录
            # 时长自动扩展（时间缩放），老数据不会被"刷掉"；表格数据另给最近原始行
            if len(raw) > CHART_POINTS:
                step = -(-len(raw) // CHART_POINTS)          # ceil 整除
                chart = raw[::step]
                if chart[-1] is not raw[-1]:
                    chart.append(raw[-1])                    # 末点保持实时
            else:
                chart = raw
            recent = raw[-TABLE_POINTS:]
            return {
                "ts": time.time(),
                "app_version": APP_VERSION,
                "update": self.update_info,
                "devices": [d.payload() for d in self.devices.values()],
                "models": {role: list(entries) for role, entries in MODELS.items()},
                # 各型号串口能力: 前端波特率下拉据此按型号渲染
                "model_specs": {
                    role: {m: {"baud_rates": e.get("baud_rates", []),
                               "baud_default": e.get("baud_default", 9600)}
                           for m, e in entries.items()}
                    for role, entries in MODELS.items()
                },
                "history": chart,
                "recent": recent,
                "buffered": len(raw),
                "alerts": list(self.alerts)[:30],
                "sweep": self.sweep,
                "recordings": self._rec_list(),
                "pending": [
                    {"id": r["id"], "dev": r["dev"], "role": r["role"],
                     "t0": r["t0"], "path": r["path"], "count": len(r["rows"])}
                    for r in self.pending_exports.values()
                ],
                "ports": list_serial_ports(),
                "has_serial": HAS_SERIAL,
            }


BENCH = Bench()


# --------------------------------------------------------------------------- #
# HTTP 层
# --------------------------------------------------------------------------- #
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "ITECHBench/1.0"

    def log_message(self, fmt, *args):  # 静音访问日志
        pass

    # ---------- 工具 ----------
    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/status":
            qs = parse_qs(urlparse(self.path).query)
            watch = (qs.get("watch") or [""])[0].strip()
            if watch:
                BENCH.mark_watch(watch)
            return self._json(BENCH.snapshot())
        if path == "/api/state":
            # 轻量状态: 自动化轮询用 (不含历史曲线/波形), ?watch=<dev> 同 /api/status
            qs = parse_qs(urlparse(self.path).query)
            watch = (qs.get("watch") or [""])[0].strip()
            if watch:
                BENCH.mark_watch(watch)
            return self._json(BENCH.state())
        if path == "/api/info":
            # 握手/探活: 版本、进程、设备清单摘要 (不触发任何仪器通信)
            with BENCH.lock:
                devs = [{"id": d.id, "role": d.role, "name": d.name, "model": d.model,
                         "connected": bool(d.meta.get("connected")) or d.driver is not None,
                         "sim": bool(d.meta.get("sim"))}
                        for d in BENCH.devices.values()]
            return self._json({
                "ok": True, "app_version": APP_VERSION, "api_version": API_VERSION,
                "pid": os.getpid(), "started": APP_START_TS,
                "uptime": round(time.time() - APP_START_TS, 3),
                "host": self.server.server_address[0],
                "port": self.server.server_address[1],
                "devices": devs,
                "docs": "docs/API.md",
            })
        if path == "/api/scope/wave":
            qs = parse_qs(urlparse(self.path).query)
            dev = (qs.get("dev") or [""])[0]
            ch = (qs.get("ch") or ["1"])[0]
            fresh = (qs.get("fresh") or ["1"])[0].strip().lower() not in ("0", "false", "no", "off")
            mp = (qs.get("max_points") or ["0"])[0]
            try:
                return self._json(BENCH.scope_wave(dev, ch, fresh, mp))
            except (InstrumentError, ValueError) as exc:
                return self._json({"error": str(exc)}, 400)
        if path == "/api/record/data":
            qs = parse_qs(urlparse(self.path).query)
            rid = (qs.get("id") or [""])[0]
            try:
                return self._json(BENCH.record_data(rid))
            except (InstrumentError, ValueError) as exc:
                return self._json({"error": str(exc)}, 400)
        if path == "/api/ports":
            return self._json({"ports": list_serial_ports(), "has_serial": HAS_SERIAL})
        if path == "/api/fs/list":
            qs = parse_qs(urlparse(self.path).query)
            p = (qs.get("path") or [""])[0].strip()
            try:
                return self._json(list_dirs(p))
            except OSError as exc:
                return self._json({"error": str(exc)}, 400)
        if path == "/api/export.csv":
            qs = parse_qs(urlparse(self.path).query)
            role = (qs.get("role") or ["sweep"])[0]
            try:
                with BENCH.lock:
                    name, text = BENCH.export(role)
            except InstrumentError as exc:
                return self._json({"error": str(exc)}, 400)
            data = text.encode("utf-8-sig")   # BOM: Excel 直接双击可正确识别中文
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{quote(name)}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return self._static(path)

    def _static(self, path: str):
        if path in ("/", ""):
            path = "/index.html"
        target = (WEB_DIR / path.lstrip("/")).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self.send_error(404)
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(target.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/connect":
                return self._json(
                    BENCH.connect(
                        body["dev"],
                        body.get("port", ""),
                        int(body.get("baud", 9600)),
                        bool(body.get("sim", False)),
                        bool(body.get("safe_start", True)),
                        body.get("model"),
                    )
                )
            if path == "/api/disconnect":
                return self._json(BENCH.disconnect(body["dev"]))
            if path == "/api/power/set":
                return self._json(
                    BENCH.power_set(
                        body["dev"],
                        int(body["ch"]),
                        body.get("v"),
                        body.get("i"),
                    )
                )
            if path == "/api/power/output":
                return self._json(BENCH.power_output(body["dev"], body.get("ch"), bool(body["on"])))
            if path == "/api/load/set":
                return self._json(BENCH.load_set(body["dev"], body["mode"], float(body["value"])))
            if path == "/api/load/input":
                return self._json(BENCH.load_input(body["dev"], bool(body["on"])))
            if path == "/api/scope/action":
                return self._json(BENCH.scope_action(body["dev"], str(body.get("action", ""))))
            if path == "/api/scope/capture":
                # 高清单次抓取: 停采读原始记录 (最多 10 万点 / 50 MSa/s), 运行中读完自动恢复 RUN
                try:
                    mp = int(body.get("max_points", 0) or 0)
                except (TypeError, ValueError):
                    return self._json({"error": "max_points 需为整数"}, 400)
                return self._json(BENCH.scope_capture(body["dev"], mp))
            if path == "/api/estop":
                return self._json(BENCH.estop())
            if path == "/api/shutdown":
                # 外部自动化收尾用: 先急停(关输出)再退出进程; 先回包, 0.4s 后真正退出
                BENCH.estop()
                clear_api_info()
                threading.Timer(0.4, _exit_now).start()
                return self._json({"ok": True, "shutting_down": True,
                                   "app_version": APP_VERSION})
            if path == "/api/instrument/add":
                return self._json(BENCH.add_instrument(body.get("role", ""), body.get("model")))
            if path == "/api/instrument/remove":
                return self._json(BENCH.remove_instrument(body.get("dev", "")))
            if path == "/api/instrument/reorder":
                return self._json(BENCH.reorder_instruments(body.get("ids")))
            if path == "/api/limits":
                with BENCH.lock:
                    for k in ("max_v", "max_i", "max_p"):
                        if k in body:
                            BENCH.limits[k] = float(body[k])
                    if "auto_trip" in body:
                        BENCH.limits["auto_trip"] = bool(body["auto_trip"])
                return self._json(BENCH.snapshot())
            if path == "/api/sweep/start":
                return self._json(BENCH.start_sweep(body))
            if path == "/api/sweep/stop":
                return self._json(BENCH.stop_sweep())
            if path == "/api/history/clear":
                with BENCH.lock:
                    BENCH.history.clear()
                return self._json(BENCH.snapshot())
            if path == "/api/selftest":
                return self._json(BENCH.selftest(body.get("dev", "")))
            if path == "/api/record/start":
                return self._json(
                    BENCH.record_start(body.get("dev", ""), body.get("channels"),
                                       body.get("path", ""), body.get("outputs"),
                                       body.get("interval"))
                )
            if path == "/api/record/stop":
                return self._json(BENCH.record_stop(body["id"]))
            if path == "/api/record/export":
                return self._json(BENCH.record_export(
                    body["id"], bool(body.get("overview", True)), bool(body.get("chart", True))))
            if path == "/api/record/discard":
                return self._json(BENCH.record_discard(body["id"]))
            if path == "/api/update/download":
                return self._json(BENCH.update_download())
            if path == "/api/update/check":
                return self._json(BENCH.update_check())
            if path == "/api/fs/mkdir":
                target = Path(body.get("path", ""))
                if not str(target).strip():
                    return self._json({"error": "路径为空"}, 400)
                target.mkdir(parents=True, exist_ok=True)
                return self._json({"ok": True, "path": str(target)})
            self.send_error(404)
        except InstrumentError as exc:
            self._json({"error": str(exc)}, 400)
        except KeyError as exc:
            self._json({"error": f"缺少参数: {exc}"}, 400)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": f"内部错误: {exc}"}, 500)


def build_server(host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    """创建本地服务（port=0 表示由系统分配空闲端口）。"""
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv


# --------------------------------------------------------------------------- #
# 服务发现: 把监听地址写到固定文件, 外部程序/脚本据此找到 API
#   Windows: %APPDATA%/LabConsole/api.json ; macOS/Linux 见 sysenv.app_data_dir()
# --------------------------------------------------------------------------- #
_API_INFO = "api.json"


def api_info_path() -> Path:
    return sysenv.app_data_dir() / _API_INFO


def write_api_info(port: int, host: str = "127.0.0.1") -> Path:
    """写 api.json（覆盖式小文件）。内容：host/port/url/pid/app_version/api_version/started。"""
    p = api_info_path()
    info = {"host": host, "port": int(port), "url": f"http://{host}:{port}/",
            "pid": os.getpid(), "app_version": APP_VERSION,
            "api_version": API_VERSION, "started": APP_START_TS}
    try:
        p.write_text(json.dumps(info, ensure_ascii=False), "utf-8")
        BENCH.log("info", f"HTTP API 就绪: http://{host}:{port}/api/ · 服务信息: {p}")
    except OSError:
        pass
    return p


def clear_api_info() -> None:
    """退出时清理 api.json（只删本进程写的那份）。"""
    try:
        p = api_info_path()
        d = json.loads(p.read_text("utf-8"))
        if int(d.get("pid") or 0) == os.getpid():
            p.unlink()
    except (OSError, ValueError):
        pass


def _exit_now() -> None:
    """立即终止进程（/api/shutdown 用）：先关输出/释放串口, 再硬退出。"""
    try:
        shutdown()
    except Exception:  # noqa: BLE001
        pass
    finally:
        clear_api_info()
        os._exit(0)


def shutdown() -> None:
    """退出前关断所有输出并释放串口。"""
    try:
        BENCH.estop()
    except Exception:  # noqa: BLE001
        pass
    for dev_id in list(BENCH.devices.keys()):
        try:
            BENCH.disconnect(dev_id)
        except Exception:  # noqa: BLE001
            pass


def main() -> None:
    """浏览器模式（开发/调试用）；桌面模式请运行 desktop.py。"""
    ap = argparse.ArgumentParser(description="Lab Console 实验室仪器控制台上位机")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    srv = build_server(args.host, args.port)
    url = f"http://{args.host}:{srv.server_address[1]}/"
    info_path = write_api_info(srv.server_address[1], args.host if args.host != "0.0.0.0" else "127.0.0.1")
    print("=" * 56)
    print("  Lab Console  |  IT6302 电源 + IT8511A+ 电子负载")
    print("=" * 56)
    print(f"  界面地址: {url}")
    print(f"  API 文档: docs/API.md · 服务信息: {info_path}")
    print(f"  pyserial: {'已安装' if HAS_SERIAL else '未安装 (仅模拟模式)'}")
    print("  按 Ctrl+C 退出")
    print("=" * 56)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n正在退出, 关闭仪器输出…")
    finally:
        shutdown()
        clear_api_info()
        srv.server_close()


if __name__ == "__main__":
    main()
