"""
ITECH 仪器驱动层
================
- IT6302   三路可编程直流电源 (CH1/CH2: 30V/3A, CH3: 5V/3A)
- IT8511A+ 可编程直流电子负载 (150V/30A/150W, SCPI)
- IT8510   可编程直流电子负载 (120V/20A/120W, 老款二进制协议)

通信: 两类仪器后面板 DB9 均为 TTL 电平, 需 IT-E121(RS232)/IT-E122(USB) 转换模块,
      在 PC 上表现为标准串口 (COMx)。
  IT6302 / IT8511A+: SCPI 文本命令, 8N1, 默认 9600bps, 以 \n 结束。
  IT8510 (老款, 非"+"机型): 26 字节二进制私有协议, 8N1, 默认 4800bps。
      2026-11-02 真机实测 (S/N 3797370020): 不响应任何波特率下的 SCPI;
      帧格式 AA <addr> <cmd> <payload> <cksum>, 校验和 = 前 25 字节累加模 256;
      设置类应答 AA <addr> 0x12 <status>..., 0x80=OK / 0xA0=参数超范围 /
      0xB0=无法执行(常见于未进远程模式); 查询类应答原样回显 cmd 字节。
      量程 (官方规格书 + 真机拒绝法验证): 120V/20A/120W(保护设定上限 130W),
      CR 最高 4000Ω, CC 分辨率 0.1mA。

命令依据:
  IT6302 Programming Guide  (SYST:REM / INST CHx / VOLT / CURR / CHAN:OUTP / MEAS:VOLT? / MEAS:CURR?)
  IT8500+ Programming Guide (SYST:REM / FUNC / CURR / VOLT / RES / POW / INP / MEAS:VOLT? / MEAS:CURR? / MEAS:POW?)
  IT8510 老款协议: 参照 Blinkinlabs/itech_usb_serial (it8500.py) 命令表, 关键命令已真机逐一验证
  (0x20 远程/本地, 0x21 输入, 0x22~0x27 保护限, 0x28/0x29 模式, 0x2A~0x31 四模式电平,
   0x5F 测量(V mV/I 0.1mA/P mW/op_state), 0x6A 识别)
"""

from __future__ import annotations

import random
import re
import struct
import threading
import time

try:
    import serial
    from serial.tools import list_ports

    HAS_SERIAL = True
except ImportError:  # 没装 pyserial 时仍可用模拟模式
    HAS_SERIAL = False

_NUM = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


class InstrumentError(RuntimeError):
    pass


def parse_float(text: str) -> float:
    m = _NUM.search(text or "")
    if not m:
        raise InstrumentError(f"无法解析仪器返回值: {text!r}")
    return float(m.group())


def list_serial_ports() -> list[dict]:
    if not HAS_SERIAL:
        return []
    out = []
    for p in list_ports.comports():
        out.append({"device": p.device, "description": p.description or "", "hwid": p.hwid or ""})
    out.sort(key=lambda x: x["device"])
    return out


# --------------------------------------------------------------------------- #
# 传输层
# --------------------------------------------------------------------------- #
class SerialTransport:
    """一条串口连接。所有收发串行化, 避免轮询线程与命令线程互相踩。"""

    def __init__(self, port: str, baud: int = 9600, timeout: float = 1.0):
        if not HAS_SERIAL:
            raise InstrumentError("未安装 pyserial, 无法使用真实串口 (可先用模拟模式)")
        self.port = port
        self.lock = threading.RLock()
        try:
            self.ser = serial.Serial(
                port=port,
                baudrate=baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=timeout,
                write_timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(f"打开串口 {port} 失败: {exc}") from exc
        time.sleep(0.1)
        try:
            self.ser.reset_input_buffer()
            self.ser.reset_output_buffer()
        except Exception:  # noqa: BLE001
            pass

    def write(self, cmd: str) -> None:
        with self.lock:
            try:
                self.ser.reset_input_buffer()
                self.ser.write((cmd + "\n").encode("ascii", "ignore"))
                self.ser.flush()
            except Exception as exc:  # noqa: BLE001
                raise InstrumentError(f"发送失败 [{cmd}]: {exc}") from exc

    def query(self, cmd: str) -> str:
        with self.lock:
            self.write(cmd)
            try:
                raw = self.ser.readline()
            except Exception as exc:  # noqa: BLE001
                raise InstrumentError(f"读取失败 [{cmd}]: {exc}") from exc
            if not raw:
                raise InstrumentError(f"仪器无响应 (超时): {cmd}")
            text = raw.decode("ascii", "ignore").strip()
            if not text:
                raise InstrumentError(f"仪器返回空响应: {cmd}")
            return text

    def close(self) -> None:
        with self.lock:
            try:
                self.ser.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# 真实仪器
# --------------------------------------------------------------------------- #
class IT6302:
    model = "IT6302"
    MAX_V = {1: 30.0, 2: 30.0, 3: 5.0}
    MAX_I = 3.0
    MAX_P = {1: 90.0, 2: 90.0, 3: 15.0}

    @classmethod
    def open(cls, port: str, baud: int):
        """统一构造入口: MODELS 注册表的 driver.open(port, baud) 调这里。

        注意必须写成类内 classmethod —— 若从别的类"取下" classmethod 再挂到
        本类, 它仍绑定在原类上, cls 会错成 mixin (2026-11-07 真机连接翻车)。
        """
        return cls(SerialTransport(port, baud))

    def __init__(self, transport: SerialTransport):
        self.t = transport
        self._idn = self.t.query("*IDN?")
        self.t.write("SYST:REM")

    @property
    def idn(self) -> str:
        return self._idn

    def select(self, ch: int) -> None:
        if ch not in (1, 2, 3):
            raise InstrumentError(f"非法通道: {ch}")
        self.t.write(f"INST CH{ch}")

    def set_voltage(self, ch: int, volts: float) -> None:
        self.select(ch)
        self.t.write(f"VOLT {volts:.3f}")

    def set_current(self, ch: int, amps: float) -> None:
        self.select(ch)
        self.t.write(f"CURR {amps:.3f}")

    def set_output(self, ch: int, on: bool) -> None:
        """CHANnel:OUTPut 只作用于当前通道。"""
        self.select(ch)
        self.t.write(f"CHAN:OUTP {'ON' if on else 'OFF'}")

    def measure(self, ch: int) -> tuple[float, float]:
        self.select(ch)
        v = parse_float(self.t.query("MEAS:VOLT?"))
        i = parse_float(self.t.query("MEAS:CURR?"))
        return v, i

    def query_setpoints(self, ch: int) -> tuple[float, float]:
        self.select(ch)
        v = parse_float(self.t.query("VOLT?"))
        i = parse_float(self.t.query("CURR?"))
        return v, i

    def raw_query(self, cmd: str) -> str:
        return self.t.query(cmd)

    def local(self) -> None:
        self.t.write("SYST:LOC")

    def close(self) -> None:
        self.t.close()


class IT8511A:
    model = "IT8511A+"
    MAX_V = 150.0
    MAX_I = 30.0
    MAX_P = 150.0
    MODES = {"CURR": "CC", "VOLT": "CV", "RES": "CR", "POW": "CW"}
    SET_CMD = {"CC": "CURR", "CV": "VOLT", "CR": "RES", "CW": "POW"}

    @classmethod
    def open(cls, port: str, baud: int):
        """统一构造入口 (IT8511A SCPI 驱动, 当前未注册进 MODELS, 保留备用)。"""
        return cls(SerialTransport(port, baud))

    def __init__(self, transport: SerialTransport):
        self.t = transport
        self._idn = self.t.query("*IDN?")
        self.t.write("SYST:REM")

    @property
    def idn(self) -> str:
        return self._idn

    def set_mode(self, mode: str) -> None:
        if mode not in self.SET_CMD:
            raise InstrumentError(f"非法模式: {mode}")
        self.t.write(f"FUNC {self.SET_CMD[mode]}")

    def set_level(self, mode: str, value: float) -> None:
        cmd = self.SET_CMD.get(mode)
        if not cmd:
            raise InstrumentError(f"非法模式: {mode}")
        self.t.write(f"{cmd} {value:.4f}")

    def set_input(self, on: bool) -> None:
        self.t.write(f"INP {'ON' if on else 'OFF'}")

    def measure(self) -> tuple[float, float, float]:
        v = parse_float(self.t.query("MEAS:VOLT?"))
        i = parse_float(self.t.query("MEAS:CURR?"))
        p = parse_float(self.t.query("MEAS:POW?"))
        return v, i, p

    def raw_query(self, cmd: str) -> str:
        return self.t.query(cmd)

    def local(self) -> None:
        self.t.write("SYST:LOC")

    def close(self) -> None:
        self.t.close()


# IT8510 老款机型 (非"+"): 不讲 SCPI, 用 26 字节二进制私有协议, 默认 4800bps。
class IT8510Legacy:
    """IT8510 老款电子负载, 26 字节二进制协议驱动 (2026-11-02 真机验证通过)。

    状态码: 0x80=OK, 0x90=校验和错, 0xA0=参数超范围, 0xB0=无法执行, 0xC0=非法命令。
    量程 (官方规格书 + 真机拒绝法验证): 120V/20A/120W (保护设定上限 130W), CR 4000Ω, CC 0.1mA 步进。
    """

    LEGACY_SERIAL = True  # (兼容标记, 已不用于构造; 统一走 open 类方法)
    model = "IT8510"
    MAX_V = 120.0
    MAX_I = 20.0
    MAX_P = 120.0

    @classmethod
    def open(cls, port: str, baud: int):
        """统一构造入口: 二进制协议驱动自管串口 (IT8511APlusLegacy 继承)。"""
        return cls(port, baud)

    # 模式名沿用 IT8500+ 面板叫法: CW = 恒功率 (Constant Wattage, 老手册写作 CP);
    # 帧协议命令码不变 (CW 档 = 0x02, 电平命令 0x2E/0x2F)。
    _MODE_CODE = {"CC": 0, "CV": 1, "CW": 2, "CR": 3}
    _MODE_NAME = {0: "CC", 1: "CV", 2: "CW", 3: "CR"}
    _LEVEL_SET = {"CC": 0x2A, "CV": 0x2C, "CW": 0x2E, "CR": 0x30}
    _LEVEL_GET = {"CC": 0x2B, "CV": 0x2D, "CW": 0x2F, "CR": 0x31}
    _LEVEL_SCALE = {"CC": 10000.0, "CV": 1000.0, "CW": 1000.0, "CR": 1000.0}

    _STATUS = {0x80: "OK", 0x90: "校验和错误", 0xA0: "参数超出仪器范围",
               0xB0: "命令无法执行", 0xC0: "非法命令"}

    def __init__(self, port: str, baud: int = 4800, timeout: float = 1.2):
        if not HAS_SERIAL:
            raise InstrumentError("未安装 pyserial, 无法使用真实串口 (可先用模拟模式)")
        if not baud:
            baud = 4800
        self.lock = threading.RLock()
        try:
            self.ser = serial.Serial(port=port, baudrate=baud,
                                     bytesize=serial.EIGHTBITS,
                                     parity=serial.PARITY_NONE,
                                     stopbits=serial.STOPBITS_ONE,
                                     timeout=timeout, write_timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(f"打开串口 {port} 失败: {exc}") from exc
        self._idn = ""
        try:
            self._send_raw(0x20, b"\x01")  # 远程模式 (未进远程时设置命令回 0xB0)
            ident = self._exchange(0x6A)
        except InstrumentError:
            self.close()
            raise
        model = ident[3:8].decode("ascii", "ignore").split("\x00")[0]
        sn = ident[10:20].decode("ascii", "ignore").strip("\x00 ")
        fw = f"{ident[9]:02x}.{ident[8]:02x}"
        self._idn = f"ITECH,IT{model},SN:{sn},FW:{fw}"

    # ---- 帧层 ----
    @staticmethod
    def _frame(cmd: int, payload: bytes = b"", addr: int = 0) -> bytes:
        f = bytearray([0xAA, addr, cmd])
        f.extend(payload)
        f.extend(bytes(26 - 1 - len(f)))
        f.append(sum(f) % 256)
        return bytes(f)

    def _exchange(self, cmd: int, payload: bytes = b"") -> bytearray:
        """发送一帧并接收 26 字节应答; 校验头/回显/校验和。

        应答有两种形态 (2026-11-02 真机确认):
          设置类 ACK: AA <addr> 0x12 <status> ...  (不回显原命令码)
          查询类响应: AA <addr> <cmd> <data> ...   (回显原命令码)
        """
        with self.lock:
            try:
                self.ser.reset_input_buffer()
                self.ser.write(self._frame(cmd, payload))
                self.ser.flush()
                raw = self.ser.read(26)
            except Exception as exc:  # noqa: BLE001
                raise InstrumentError(f"串口收发失败 [{cmd:#04x}]: {exc}") from exc
            if len(raw) != 26 or raw[0] != 0xAA:
                got = raw.hex() if raw else "(空)"
                raise InstrumentError(
                    f"仪器无有效应答 [{cmd:#04x}] (got {got})。"
                    f"IT8510 老款默认 4800bps, 请核对波特率/接线/地址")
            if raw[2] != cmd and not (raw[2] == 0x12 and len(payload) > 0):
                raise InstrumentError(
                    f"应答命令码不符 [{cmd:#04x}]: got {raw[2]:#04x}")
            if (sum(raw[:25]) % 256) != raw[25]:
                raise InstrumentError(f"应答校验和错误 [{cmd:#04x}]: {raw.hex()}")
            return raw

    def _send_raw(self, cmd: int, payload: bytes = b"") -> None:
        """设置类命令: 校验 ACK 状态码。"""
        r = self._exchange(cmd, payload)
        status = r[3]
        if status != 0x80:
            raise InstrumentError(
                f"仪器拒绝 [{cmd:#04x}]: {self._STATUS.get(status, hex(status))}")

    def _get_int(self, cmd: int, n: int = 4) -> int:
        r = self._exchange(cmd)
        return int.from_bytes(r[3:3 + n], "little")

    # ---- 对外接口 (与 IT8511A 保持同签名) ----
    @property
    def idn(self) -> str:
        return self._idn

    def set_mode(self, mode: str) -> None:
        if mode not in self._MODE_CODE:
            raise InstrumentError(f"非法模式: {mode}")
        self._send_raw(0x28, bytes([self._MODE_CODE[mode]]))

    def set_level(self, mode: str, value: float) -> None:
        cmd = self._LEVEL_SET.get(mode)
        if not cmd:
            raise InstrumentError(f"非法模式: {mode}")
        raw = int(round(value * self._LEVEL_SCALE[mode]))
        self._send_raw(cmd, int(raw).to_bytes(4, "little"))

    def set_input(self, on: bool) -> None:
        self._send_raw(0x21, b"\x01" if on else b"\x00")

    def measure(self) -> tuple[float, float, float]:
        r = self._exchange(0x5F)
        v_mV, i_uA, p_mW = int.from_bytes(r[3:7], "little"), \
            int.from_bytes(r[7:11], "little"), int.from_bytes(r[11:15], "little")
        return v_mV / 1000.0, i_uA / 10000.0, p_mW / 1000.0

    def selftest_lines(self) -> list[str]:
        """老协议自检: 逐项查询, SCPI 标签 + 老协议命令码对照。"""
        out = [f"*IDN?(0x6A) → {self._idn}"]
        mode = self._MODE_NAME.get(self._get_int(0x29, 1), "?")
        out.append(f"FUNC?(0x29) → {mode}")
        out.append(f"CURR?(0x2B) → {self._get_int(0x2B) / 10000.0:.4f} A")
        out.append(f"maxV?(0x23) → {self._get_int(0x23) / 1000.0:.1f} V")
        out.append(f"maxI?(0x25) → {self._get_int(0x25) / 10000.0:.1f} A")
        out.append(f"maxP?(0x27) → {self._get_int(0x27) / 1000.0:.1f} W")
        v, i, p = self.measure()
        out.append(f"MEAS(0x5F) → V={v:.4f} I={i:.4f} P={p:.4f}")
        return out

    def raw_query(self, cmd: str) -> str:
        raise InstrumentError("IT8510(老款)为二进制协议, 不支持 SCPI 文本查询, 自检请用专用流程")

    def local(self) -> None:
        try:
            self._send_raw(0x20, b"\x00")  # 交还面板控制
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            self.ser.close()
        except Exception:  # noqa: BLE001
            pass


class IT8511APlusLegacy(IT8510Legacy):
    """IT8511A+ 电子负载 —— 后面板 DB9 是 TTL 电平口, 必须通过
    IT-E121/E121A(RS-232) 或 IT-E122(USB) 通信模块连接电脑;
    直插标准 RS-232 线不仅不通, 官方手册警告可能损坏仪器。

    协议与 IT8510 老款同族 (IT8500 26 字节帧), 但默认 9600bps
    (2026-11-03 真机实测: 标识帧返回 8511A, SN 4747410185, FW 01.46;
    4800bps 无响应)。量程 150V/30A/150W, CR 最高 7500Ω。
    """

    model = "IT8511A+"
    MAX_V = 150.0
    MAX_I = 30.0
    MAX_P = 150.0




# --------------------------------------------------------------------------- #
# 模拟器 (无硬件时可用, 两台设备联动, 便于先把界面/流程跑通)
# --------------------------------------------------------------------------- #
class SimPower:
    model = "IT6302 (模拟)"
    MAX_V = {1: 30.0, 2: 30.0, 3: 5.0}
    MAX_I = 3.0
    MAX_P = {1: 90.0, 2: 90.0, 3: 15.0}

    def __init__(self, load: "SimLoad | None" = None):
        self.load = load
        self._idn = "ITECH,IT6302,SIMULATED,1.0"
        self.set_v = {1: 0.0, 2: 0.0, 3: 0.0}
        self.set_i = {1: 0.1, 2: 0.1, 3: 0.1}
        self.on = {1: False, 2: False, 3: False}
        self._rng = random.Random(7)

    @property
    def idn(self) -> str:
        return self._idn

    def select(self, ch: int) -> None:
        """模拟器无通道上下文, 保留接口一致性。"""

    def set_voltage(self, ch: int, volts: float) -> None:
        self.set_v[ch] = max(0.0, min(volts, self.MAX_V[ch]))

    def set_current(self, ch: int, amps: float) -> None:
        self.set_i[ch] = max(0.001, min(amps, self.MAX_I))

    def set_output(self, ch: int, on: bool) -> None:
        self.on[ch] = bool(on)

    def measure(self, ch: int) -> tuple[float, float]:
        if not self.on[ch] or self.set_v[ch] <= 0:
            return 0.0, 0.0
        v = self.set_v[ch]
        # 通道 1 与负载联动: 负载按自身模式拉电流
        if ch == 1 and self.load is not None and self.load.on:
            i = self.load.current_for(v)
        else:
            i = min(self.set_i[ch], v / 100.0)  # 默认接了个 100Ω 假负载
        i = min(i, self.set_i[ch])
        # 输出内阻 + 线阻造成压降
        v_load = max(0.0, v - i * 0.06)
        v_meas = v_load * (1 + self._rng.uniform(-0.0008, 0.0008))
        i_meas = i * (1 + self._rng.uniform(-0.002, 0.002))
        return round(v_meas, 4), round(i_meas, 4)

    def query_setpoints(self, ch: int) -> tuple[float, float]:
        return self.set_v[ch], self.set_i[ch]

    def raw_query(self, cmd: str) -> str:
        return "SIMULATED"

    def local(self) -> None:
        pass

    def close(self) -> None:
        pass


class SimLoad:
    model = "IT8511A+ (模拟)"

    def __init__(self, power: "SimPower | None" = None, model: str = "IT8511A+"):
        spec = LOAD_MODEL_SPECS.get(model) or LOAD_MODEL_SPECS["IT8511A+"]
        self.model = f"{model} (模拟)"
        self.model_id = model
        self.MAX_V = spec["max_v"]
        self.MAX_I = spec["max_i"]
        self.MAX_P = spec["max_p"]
        self.power = power
        self._idn = f"ITECH,{model},SIMULATED,1.0"
        self.mode = "CC"
        self.level = 0.5
        self.on = False
        self._rng = random.Random(11)
        self._v = 0.0

    @property
    def idn(self) -> str:
        return self._idn

    def current_for(self, v: float) -> float:
        if not self.on or v <= 0:
            return 0.0
        if self.mode == "CC":
            i = self.level
        elif self.mode == "CV":
            i = 30.0 if v < self.level else 0.0
        elif self.mode == "CR":
            i = v / max(self.level, 0.01)
        else:  # CW 恒功率
            i = self.level / max(v, 0.1)
        # 功率与电流上限
        i = min(i, self.MAX_I, self.MAX_P / max(v, 0.1))
        return max(0.0, i)

    def set_mode(self, mode: str) -> None:
        self.mode = mode

    def set_level(self, mode: str, value: float) -> None:
        self.mode = mode
        self.level = max(0.0, value)

    def set_input(self, on: bool) -> None:
        self.on = bool(on)

    def raw_query(self, cmd: str) -> str:
        return "SIMULATED"

    def measure(self) -> tuple[float, float, float]:
        if not self.on:
            return 0.0, 0.0, 0.0
        if self.power is not None:
            v, _ = self.power.measure(1)
            if not self.power.on[1]:
                v = 0.0
        else:
            v = 0.0
        i = self.current_for(v)
        v_meas = v * (1 + self._rng.uniform(-0.0008, 0.0008))
        i_meas = i * (1 + self._rng.uniform(-0.002, 0.002))
        return round(v_meas, 4), round(i_meas, 4), round(v_meas * i_meas, 4)

    def local(self) -> None:
        pass

    def close(self) -> None:
        pass


# --------------------------------------------------------------------------- #
# 示波器: USB (USBTMC) 传输与 Keysight InfiniiVision 1000X 驱动
# --------------------------------------------------------------------------- #
# 1000X 系列 (DSOX1102G/EDUX1002G 等) 只有 USB 设备口 (USBTMC), 无网口。
# Windows 上 USBTMC 无系统自带驱动, 需把设备接口绑定 WinUSB (Zadig 一次性操作,
# 见 docs 说明); 绑定后 libusb 才能访问, 与 Keysight IO Libraries 互斥。
try:
    import libusb_package
    import usb.backend.libusb1
    import usb.core
    import usb.util

    HAS_USB = True
except ImportError:               # 未装 pyusb: 仍可用模拟模式
    HAS_USB = False


class UsbTmcTransport:
    """一条 USBTMC 仪器会话 (与 SerialTransport 同构: write/query/close)。

    协议 (USBTMC 1.0):
      写 = Bulk OUT, 12 字节头 + 数据; 头的 TransferSize 为**不含 4 字节对齐
      填充**的实际长度, 否则设备会把填充的 0x00 当作命令内容。
      读 = 先发 REQUEST_DEV_DEP_MSG_IN (TransferSize 不能超过设备缓冲,
      1MB 会被当成 0 长度空响应, 64KB 稳妥), 再从 Bulk IN 读头+数据,
      直到 bmTransferAttributes 的 EOM 置位。
    """

    HEADER_FMT = "<BBBBI Bxxx"     # MsgID / bTag / ~bTag / rsv / size / flags / rsv
    MSG_DEV_DEP_OUT = 1
    MSG_DEV_DEP_IN = 2
    FLAG_EOM = 0x01
    FLAG_TERM = 0x02

    def __init__(self, vid: int, pid: int, timeout_ms: int = 6000):
        if not HAS_USB:
            raise InstrumentError(
                "未安装 pyusb/libusb-package, 无法使用 USB 示波器（可先用模拟模式）")
        self.lock = threading.RLock()
        self.timeout = timeout_ms
        self.tag = 0
        backend = usb.backend.libusb1.get_backend(
            find_library=libusb_package.find_library)
        dev = usb.core.find(idVendor=vid, idProduct=pid, backend=backend)
        if dev is None:
            raise InstrumentError(
                "未找到 USB 示波器: 检查线缆连接, 且设备接口需已绑定 WinUSB 驱动")
        self.dev = dev
        try:
            dev.set_configuration()
        except Exception:  # noqa: BLE001
            pass                              # 已配置 (Resource busy) 属正常
        cfg = dev.get_active_configuration()
        self.itf = cfg[(0, 0)]
        self.ep_out = self.ep_in = None
        for ep in self.itf:
            if ep.bmAttributes & 0x03 == 0x02:
                if ep.bEndpointAddress & 0x80:
                    self.ep_in = ep
                else:
                    self.ep_out = ep
        if not (self.ep_out and self.ep_in):
            raise InstrumentError("USBTMC 端点缺失: 驱动绑定可能不正确")
        self.serial = ""
        for ep in (self.ep_out, self.ep_in):
            try:
                self.dev.clear_halt(ep.bEndpointAddress)
            except Exception:  # noqa: BLE001
                pass
        self._flush()

    # ---------- 内部 ----------
    def _next_tag(self) -> int:
        self.tag = self.tag % 255 + 1
        return self.tag

    def _header(self, msg_id: int, size: int, flags: int) -> bytes:
        tag = self._next_tag()
        return struct.pack(self.HEADER_FMT, msg_id, tag, (~tag) & 0xFF,
                           0, size, flags)

    def _flush(self) -> None:
        """清掉上电/上次异常残留的响应 (读到超时为止)。"""
        for _ in range(4):
            try:
                self.dev.read(self.ep_in.bEndpointAddress, 1 << 16, 60)
            except Exception:  # noqa: BLE001
                break

    # ---------- 对外 ----------
    def write(self, cmd: str) -> None:
        data = cmd.encode("ascii", "replace")
        if not data.endswith(b"\n"):
            data += b"\n"
        header = self._header(self.MSG_DEV_DEP_OUT, len(data), self.FLAG_EOM)
        pad = (-len(data)) % 4
        with self.lock:
            try:
                self.dev.write(self.ep_out.bEndpointAddress,
                               header + data + b"\x00" * pad, self.timeout)
            except Exception as exc:  # noqa: BLE001
                raise InstrumentError(f"发送失败 [{cmd}]: {exc}") from exc

    def read_raw(self, chunk: int = 1 << 16) -> bytes:
        out: list[bytes] = []
        with self.lock:
            for _ in range(256):              # 防御上限 (16MB)
                req = self._header(self.MSG_DEV_DEP_IN, chunk, 0)
                self.dev.write(self.ep_out.bEndpointAddress, req, self.timeout)
                hdr = bytes(self.dev.read(self.ep_in.bEndpointAddress, 12,
                                          self.timeout))
                if len(hdr) < 12:
                    raise InstrumentError(f"响应头不完整 ({len(hdr)} 字节)")
                _m, _t, _ti, _r, size, flags = struct.unpack(self.HEADER_FMT, hdr)
                body = b""
                remain = size
                while remain > 0:
                    got = bytes(self.dev.read(self.ep_in.bEndpointAddress,
                                              min(remain, chunk), self.timeout))
                    if not got:
                        break
                    body += got
                    remain -= len(got)
                out.append(body)
                if flags & (self.FLAG_EOM | self.FLAG_TERM):
                    break
        return b"".join(out)

    def query(self, cmd: str) -> str:
        self.write(cmd)
        try:
            text = self.read_raw().decode("ascii", "replace").strip()
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(f"读取失败 [{cmd}]: {exc}") from exc
        if not text:
            raise InstrumentError(f"仪器返回空响应: {cmd}")
        return text

    def query_raw(self, cmd: str) -> bytes:
        self.write(cmd)
        return self.read_raw()

    def close(self) -> None:
        with self.lock:
            try:
                usb.util.dispose_resources(self.dev)
            except Exception:  # noqa: BLE001
                pass


class DSOX1102G:
    """Keysight InfiniiVision 1000X 系列示波器 (DSOX1102G / EDUX1002G 同命令集)。

    通信: USB USBTMC, VID 0x2A8D / PID 0x1797。
    SCPI: 见《InfiniiVision 1000 X-Series Programmer's Guide》
      *IDN? / :RUN / :STOP / :SINGle / :AUToscale
      :MEASure:VPP?|VAVerage?|FREQuency? CHANnel{n}
      :WAVeform:SOURce|FORMat BYTE|POINts|PREamble?|DATA?
    """

    VID = 0x2A8D
    PID = 0x1797
    MAX_POINTS = 100000               # 请求点数; 实测运行中给 62500 点, 停采给 100000 点
    PRE_TTL = 8.0                     # 波形元信息有效期 (秒), 到期或时基变化时重取
    MEAS_SLOTS = 4                    # 1000X 同时最多 4 项自动测量
    STATIC_TTL = 1.0                  # 静态设置 (耦合/探头/触发类型等) 的刷新间隔 (秒)

    @classmethod
    def parse_port(cls, port: str) -> tuple[int, int]:
        """端口串: 空 / 'USB' / 'usbtmc' / '2A8D:1797' → (vid, pid)。"""
        vid, pid = cls.VID, cls.PID
        text = (port or "").strip().lower()
        if ":" in text:
            try:
                a, b = text.split(":", 1)
                vid, pid = int(a, 16), int(b, 16)
            except ValueError:
                pass
        return vid, pid

    @classmethod
    def open(cls, port: str = "", baud: int = 0):
        """统一构造入口 (MODELS 注册表按 open(port, baud) 调用; 示波器无波特率)。"""
        return cls(port)

    def __init__(self, port: str = ""):
        vid, pid = self.parse_port(port)
        self.link = UsbTmcTransport(vid, pid)
        self.serial = self.link.serial or ""
        # 清设备输出队列: 上一次会话遗留的未读响应 (如截图/大块波形) 会被
        # 本次第一条查询误读, 必须先冲洗干净再取 *IDN?
        self.idn = self._read_idn()
        self.running = True
        self._pre: dict[int, dict] = {}   # 每通道波形元信息缓存 (元信息查询要 200ms)
        self._wave_ch = 0
        self._last_tdiv = 0.0             # 最近一次时基, 用于感知前面板改档
        self._last_tpos = None            # 最近一次水平延迟 (:TIMebase:POSition), 改延迟时记录起点 x0 也变
        self._static: dict = {}           # 静态设置缓存 (变化慢, 按 STATIC_TTL 刷新)
        self._static_t = 0.0
        self._meas_ready = False
        try:
            self.link.write(":WAVeform:FORMat BYTE")
            # 点数模式用 MAXimum: 运行中取"测量记录"(实测 62500 点),
            # 停采后取"原始采集记录"(实测 100000 点), 读取代价几乎不变。
            self.link.write(":WAVeform:POINts:MODE MAXimum")
            # MAXimum 模式下点数由仪器按当前采集状态决定 (RUN 62500 / STOP 100000)。
            # 直接写一个超过当前上限的数会被仪器拒收, 报 -222 "Data out of range"
            # 并在示波器面板上弹错 (真机实测: RUN 时写 100000 必报)。
            # 所以先问上限: 只有上限比 MAX_POINTS 大时才写 MAX_POINTS 作封顶。
            cur = int(round(parse_float(self.link.query(":WAVeform:POINts?"))))
            if cur > self.MAX_POINTS:
                self.link.write(f":WAVeform:POINts {self.MAX_POINTS}")
        except InstrumentError:
            pass
        self._drain_errors()
        try:
            self.setup_measurements()
        except InstrumentError:
            pass

    def _drain_errors(self) -> None:
        """读空设备错误队列, 避免上一次会话的旧错误干扰自检显示。"""
        for _ in range(8):
            try:
                err = self.link.query(":SYSTem:ERRor?")
            except InstrumentError:
                return
            if err.startswith("+0") or "No error" in err:
                return

    def _read_idn(self) -> str:
        """取 *IDN?, 遇到残留响应先冲洗再重试一次。"""
        for attempt in range(3):
            try:
                self.link.write("*CLS")       # 清状态, 不动输出队列
            except InstrumentError:
                pass
            self.link._flush()
            try:
                idn = self.link.query("*IDN?")
            except InstrumentError:
                idn = ""
            if "," in idn and any(k in idn.upper() for k in
                                  ("KEYSIGHT", "AGILENT", "DSO", "EDUX", "MSO")):
                return idn
            time.sleep(0.15 * (attempt + 1))
        raise InstrumentError(
            "示波器响应异常（读到的是遗留数据或设备忙），请拔插 USB 后重试")

    # ---------- 采集控制 ----------
    def run(self) -> None:
        self.link.write(":RUN")
        self.running = True
        self._pre.clear()             # 记录长度变了, 增量/点数缓存作废

    def stop(self) -> None:
        self.link.write(":STOP")
        self.running = False
        self._pre.clear()

    def single(self) -> None:
        self.link.write(":SINGle")
        self.running = False
        self._pre.clear()

    def autoscale(self) -> None:
        self.link.write(":AUToscale")
        time.sleep(1.2)               # 自动设置需要几帧稳定
        self._pre.clear()
        self._static_t = 0.0          # 自动设置会改量程/耦合/触发等, 静态设置缓存作废
        self.setup_measurements()     # 自动设置会清空原有测量项

    # ---------- 测量 ----------
    def setup_measurements(self) -> None:
        """预置 4 个自动测量槽位 (1000X 同时最多 4 项)。

        之后用 :MEASure:RESults? 一次取回全部结果 (实测约 75ms);
        而逐条 :MEASure:VPP? 每次要约 210ms —— 设备要等一次新采集。
        """
        self.link.write(":MEASure:CLEar")
        for ch in (1, 2):
            self.link.write(f":MEASure:VPP CHANnel{ch}")
            self.link.write(f":MEASure:FREQuency CHANnel{ch}")
        self._meas_ready = True

    def measurements(self) -> dict:
        """一次读回全部测量项: {1: {'vpp':…, 'freq':…}, 2: {...}}。"""
        if not self._meas_ready:
            self.setup_measurements()
        raw = self.link.query(":MEASure:RESults?")
        out: dict[int, dict] = {1: {}, 2: {}}
        items = [s.strip() for s in raw.replace("\n", ",").split(",") if s.strip()]
        for i in range(0, len(items) - 1, 2):
            name, val = items[i], items[i + 1]
            mt = re.search(r"\((\d)\)", name)
            ch = int(mt.group(1)) if mt else 1
            low = name.lower()
            key = ("vpp" if "pk-pk" in low else
                   "freq" if "frequ" in low else
                   "vavg" if "average" in low else None)
            if key is None:
                continue
            v = parse_float(val)
            if abs(v) >= 1e30:        # 9.9E+37 = 该通道测不出此项 → None (界面显示 —)
                v = None
            out.setdefault(ch, {})[key] = v
        return out

    def _read_static_settings(self) -> dict:
        """读"变化慢"的设置: 耦合/探头/带宽/触发类型/采集类型等 (合计约 30ms)。

        这些设置改频率低, 按 STATIC_TTL 刷新即可; 每帧全读会把波形帧率拉低。
        """
        q = self.link.query

        def g(cmd: str) -> str:
            try:
                return q(cmd).strip()
            except InstrumentError:
                return ""

        def num(cmd: str) -> float:
            try:
                return parse_float(g(cmd))
            except InstrumentError:
                return 0.0

        out = {
            "tmode": g(":TIMebase:MODE?"),
            "tref": g(":TIMebase:REFerence?"),
            "trig_mode": g(":TRIGger:MODE?"),
            "trig_src": g(":TRIGger:EDGE:SOURce?"),
            "trig_slope": g(":TRIGger:EDGE:SLOPe?"),
            "trig_holdoff": num(":TRIGger:HOLDoff?"),
            "trig_nrej": num(":TRIGger:NREJect?") > 0.5,
            "trig_hf": num(":TRIGger:HFReject?") > 0.5,
            "acq_type": g(":ACQuire:TYPE?"),
            "acq_mode": g(":ACQuire:MODE?"),
            "acq_points": int(round(num(":ACQuire:POINts?"))),
            "ch": {},
        }
        for ch in (1, 2):
            out["ch"][ch] = {
                "coupling": g(f":CHANnel{ch}:COUPling?"),
                "probe": num(f":CHANnel{ch}:PROBe?"),
                "bw": num(f":CHANnel{ch}:BANDwidth?"),
                "invert": num(f":CHANnel{ch}:INVert?") > 0.5,
                "imp": g(f":CHANnel{ch}:IMPedance?"),
            }
        return out

    def scales(self) -> dict:
        """读档位/触发/采集设置 (单条查询 1–2ms)。

        每帧读动态项: 时基/水平延迟、触发电平/扫描、通道 V/div、偏置、开关、运行/触发状态;
        静态项 (耦合/探头/带宽/反相/阻抗/采集类型/记录长度/参考点/触发源等) 按 STATIC_TTL
        刷新 —— 前面板改了最多滞后 1 秒显示, 换回波形帧率不降。
        """
        q = self.link.query
        tdiv = parse_float(q(":TIMebase:SCALe?"))
        self._last_tdiv = tdiv
        tpos = parse_float(q(":TIMebase:POSition?"))   # 触发点到显示参考点(屏幕中心)的时间
        if self._last_tpos is not None and abs(tpos - self._last_tpos) > 1e-12:
            self._pre.clear()             # 水平延迟变了 → 记录起点 x0 变, 元信息缓存作废
        self._last_tpos = tpos
        out = {"tdiv": tdiv, "tpos": tpos, "trig": 0.0, "srate": 0.0,
               "trig_sweep": "", "ch": {}}
        try:
            out["srate"] = parse_float(q(":ACQuire:SRATe?"))   # 仪器内部采集率
        except InstrumentError:
            pass
        try:
            out["trig"] = parse_float(q(":TRIGger:LEVel?"))
        except InstrumentError:
            pass
        try:
            out["trig_sweep"] = q(":TRIGger:SWEep?").strip()
        except InstrumentError:
            pass
        # 运行/触发状态: Operation Status Condition Register
        #   bit3 = Run (未停采) / bit5 = Wait Trig (触发已武装, 等待触发) / bit11 = 50Ω 输入过载
        try:
            cond = int(round(parse_float(q(":OPERegister:CONDition?"))))
            run_bit = bool(cond & 0x08)
            out["acq_running"] = run_bit        # 以仪器为准: 前面板 RUN/STOP、单次触发完成都会同步
            out["trig_status"] = "stop" if not run_bit else ("wait" if cond & 0x20 else "run")
            out["overload"] = bool(cond & 0x800)
        except (InstrumentError, ValueError):
            pass
        for ch in (1, 2):
            out["ch"][ch] = {
                "vdiv": parse_float(q(f":CHANnel{ch}:SCALe?")),
                "off": parse_float(q(f":CHANnel{ch}:OFFSet?")),
                "on": parse_float(q(f":CHANnel{ch}:DISPlay?")) > 0.5,
            }
        if not self._static or (time.time() - self._static_t) >= self.STATIC_TTL:
            self._static = self._read_static_settings()
            self._static_t = time.time()
        st = self._static
        for k in ("tmode", "tref", "trig_mode", "trig_src", "trig_slope", "trig_holdoff",
                  "trig_nrej", "trig_hf", "acq_type", "acq_mode", "acq_points"):
            out[k] = st.get(k, "")
        for ch in (1, 2):
            out["ch"][ch].update((st.get("ch") or {}).get(ch) or {})
        return out

    def measure(self, ch: int = 1) -> dict:
        """兼容旧接口: 逐条查询三项测量 (较慢, 约 0.6s)。"""
        cmd = (f":MEASure:VPP? CHANnel{ch};"
               f":MEASure:VAVerage? CHANnel{ch};"
               f":MEASure:FREQuency? CHANnel{ch}")
        raw = self.link.query(cmd)
        parts = [p.strip() for p in raw.replace("\n", ";").split(";") if p.strip()]
        vals = [parse_float(p) for p in parts[:3]]
        while len(vals) < 3:
            vals.append(0.0)
        return {"vpp": vals[0], "vavg": vals[1], "freq": vals[2]}

    def channel_on(self, ch: int) -> bool:
        try:
            return parse_float(self.link.query(f":CHANnel{ch}:DISPlay?")) > 0.5
        except InstrumentError:
            return False

    def set_channel(self, ch: int, on: bool) -> None:
        self.link.write(f":CHANnel{ch}:DISPlay {'ON' if on else 'OFF'}")

    # ---------- 波形 ----------
    def _fetch_preamble(self, ch: int) -> dict:
        pre = self.link.query(":WAVeform:PREamble?")
        vals = [parse_float(v) for v in pre.split(",")]
        if len(vals) < 10:
            raise InstrumentError(f"波形元信息异常: {pre[:60]!r}")
        meta = {"dx": vals[4], "x0": vals[5],
                "dy": vals[7], "y0": vals[8], "yref": vals[9],
                "points": int(vals[2]), "t": time.time(),
                "tdiv": self._last_tdiv}
        self._pre[ch] = meta
        return meta

    def waveform(self, ch: int = 1) -> dict:
        """抓一帧波形: 返回 {'y': [...], 'x0': s, 'dx': s/点}。

        元信息按通道缓存, 稳态下每帧只有一次 :WAVeform:DATA? 查询 (约 210ms,
        设备在等一次新采集), 这是 USB 通路的物理下限。
        """
        if ch != self._wave_ch:
            self.link.write(f":WAVeform:SOURce CHANnel{ch}")
            self._wave_ch = ch
        pre = self._pre.get(ch)
        # 时基被前面板/自动设置改动 → 缓存的增量失效, 重新读元信息
        if pre is not None and self._last_tdiv and \
                abs(pre["tdiv"] - self._last_tdiv) > 1e-12:
            pre = None
        if pre is None or (time.time() - pre["t"]) > self.PRE_TTL:
            pre = self._fetch_preamble(ch)
        raw = self.link.query_raw(":WAVeform:DATA?")
        if raw[:1] != b"#":
            raise InstrumentError(f"波形数据格式异常: {raw[:24]!r}")
        nd = int(raw[1:2])
        n = int(raw[2:2 + nd])
        data = raw[2 + nd:2 + nd + n]
        # BYTE 格式: 电压 = (原始值 - yreference) * yincrement + yorigin
        # 0x00 表示"空点"(该位置未采集到数据), 用相邻点线性补洞, 避免画成 0V
        ys: list[float] = []
        holes: list[int] = []
        for b in data:
            if b == 0:
                holes.append(len(ys))
                ys.append(float("nan"))
            else:
                ys.append((b - pre["yref"]) * pre["dy"] + pre["y0"])
        for i in holes:
            j = i - 1
            while j >= 0 and ys[j] != ys[j]:
                j -= 1
            k = i + 1
            while k < len(ys) and ys[k] != ys[k]:
                k += 1
            lo = ys[j] if j >= 0 else None
            hi = ys[k] if k < len(ys) else None
            if lo is None and hi is None:
                ys[i] = 0.0
            elif lo is None:
                ys[i] = hi
            elif hi is None:
                ys[i] = lo
            else:
                ys[i] = lo + (hi - lo) * (i - j) / (k - j)
        return {"y": ys, "x0": pre["x0"], "dx": pre["dx"]}

    def raw_query(self, cmd: str) -> str:
        """通用查询 (通信自检用)。"""
        return self.link.query(cmd)

    def local(self) -> None:
        pass

    def close(self) -> None:
        try:
            self.link.close()
        except Exception:  # noqa: BLE001
            pass


class SimScope:
    """示波器模拟器: 双通道正弦 (CH1 300Hz/0.6Vpp, CH2 150Hz/1.2Vpp)。"""

    POINTS = 800

    def __init__(self, model: str = "DSOX1102G"):
        self.model = model
        self.idn = f"SIMULATED,{model},SIM000000,sim"
        self.running = True
        self.t0 = time.time()
        self._rng = random.Random(7)
        self.ch = {1: {"amp": 0.3, "freq": 287.0}, 2: {"amp": 0.6, "freq": 150.0}}

    def run(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def single(self) -> None:
        self.running = False

    def autoscale(self) -> None:
        time.sleep(0.4)

    def channel_on(self, ch: int) -> bool:
        return ch in self.ch

    def set_channel(self, ch: int, on: bool) -> None:
        if on and ch not in self.ch:
            self.ch[ch] = {"amp": 0.3, "freq": 287.0}
        elif not on:
            self.ch.pop(ch, None)

    def measure(self, ch: int = 1) -> dict:
        c = self.ch.get(ch, {"amp": 0.3, "freq": 100.0})
        jitter = 1 + self._rng.uniform(-0.01, 0.01)
        return {"vpp": round(c["amp"] * 2 * jitter, 4),
                "vavg": round(self._rng.uniform(-0.01, 0.01), 4),
                "freq": round(c["freq"] * jitter, 1)}

    def measurements(self) -> dict:
        return {ch: self.measure(ch) for ch in (1, 2)}

    def scales(self) -> dict:
        """模拟 1V/div、10ms/div, 与真实面板布局一致 (字段与 DSOX1102G 对齐)。"""
        run = bool(self.running)
        return {"tdiv": 0.01, "tpos": 0.0, "trig": 0.0, "srate": 1e6,
                "trig_sweep": "AUTO",
                "acq_running": run,
                "trig_status": "wait" if run else "stop",
                "overload": False,
                "tmode": "MAIN", "tref": "CENT",
                "trig_mode": "EDGE", "trig_src": "CHAN1", "trig_slope": "POS",
                "trig_holdoff": 5e-8, "trig_nrej": False, "trig_hf": False,
                "acq_type": "NORM", "acq_mode": "RTIM", "acq_points": self.POINTS,
                "ch": {ch: {"vdiv": 0.5 if ch == 1 else 1.0,
                            "off": 0.0, "on": ch in self.ch,
                            "coupling": "DC", "probe": 10.0, "bw": 2e8,
                            "invert": False, "imp": "ONEM"}
                       for ch in (1, 2)}}

    def setup_measurements(self) -> None:
        pass

    def waveform(self, ch: int = 1) -> dict:
        import math
        c = self.ch.get(ch, {"amp": 0.3, "freq": 100.0})
        dx = 2e-4                                  # 200µs/点 → 160ms 窗
        phase = (time.time() - self.t0) * c["freq"] * 2 * math.pi
        ys = [c["amp"] * math.sin(phase + i * dx * c["freq"] * 2 * math.pi)
              + self._rng.uniform(-0.004, 0.004)
              for i in range(self.POINTS)]
        return {"y": ys, "x0": -0.05, "dx": dx}

    def raw_query(self, cmd: str) -> str:
        return "SIMULATED"

    def local(self) -> None:
        pass

    def close(self) -> None:
        pass


# --------------------------------------------------------------------------- #
# 统一型号注册表
# --------------------------------------------------------------------------- #
# 新增型号只需在 MODELS 里注册一个条目 (驱动类 + 规格 + 模拟器),
# 以下能力全部自动跟随, 不需要再改任何其他文件:
#   - 前端"添加仪器"对话框的型号列表 (MODEL_CATALOG)
#   - 连接对话框波特率下拉 (baud_rates / baud_default)
#   - 连接逻辑 (entry["driver"].open(port, baud) 统一构造)
#   - 负载量程校验 (ranges)
#   - 模拟模式 (entry["sim"])
# entry 字段:
#   driver       真实仪器驱动类, 必须提供 classmethod open(port, baud)
#   sim          模拟器类; 负载类模拟器接受 model= 关键字
#   label        中文一句话描述 (前端提示用)
#   channels     通道数 (电源); 负载固定 1
#   baud_rates / baud_default
#   ranges       负载量程字典 (max_v/max_i/max_p/max_r)

MODELS: dict[str, dict[str, dict]] = {
    "power": {
        "IT6302": {
            "driver": IT6302,
            "sim": SimPower,
            "label": "三路可编程直流电源",
            "channels": 3,
            "baud_rates": [4800, 9600, 38400],
            "baud_default": 9600,
        },
    },
    "load": {
        "IT8511A+": {
            "driver": IT8511APlusLegacy,
            "sim": SimLoad,
            "label": "可编程直流电子负载 (150V/30A/150W)",
            "channels": 1,
            "baud_rates": [9600], "baud_default": 9600,
            # IT8511A+ 串口仅支持 9600 (2026-11-03 真机实测其余速率无响应);
            # 后面板 DB9 为 TTL 电平口, 必须经 IT-E121/E122 通信模块
            "ranges": {"max_v": 150.0, "max_i": 30.0, "max_p": 150.0, "max_r": 7500.0},
        },
        "IT8510": {
            "driver": IT8510Legacy,
            "sim": SimLoad,
            "label": "可编程直流电子负载 (120V/20A/120W, 老款)",
            "channels": 1,
            "baud_rates": [4800], "baud_default": 4800,
            "ranges": {"max_v": 120.0, "max_i": 20.0, "max_p": 120.0, "max_r": 4000.0},
        },
    },
    "scope": {
        "DSOX1102G": {
            "driver": DSOX1102G,
            "sim": SimScope,
            "label": "双通道数字示波器 (100MHz, USB 直连)",
            "channels": 2,
            # 示波器走 USB (USBTMC), 无串口/无波特率
            "transport": "usbtmc",
            "baud_rates": [0], "baud_default": 0,
        },
    },
}

# 派生视图 (兼容既有引用; 新代码请直接用 MODELS)
MODEL_CATALOG = {role: list(entries) for role, entries in MODELS.items()}
POWER_MODEL_SPECS = {m: {"channels": e["channels"],
                         "baud_rates": e["baud_rates"],
                         "baud_default": e["baud_default"]}
                     for m, e in MODELS["power"].items()}
LOAD_MODEL_SPECS = {m: dict(e["ranges"], baud_rates=e["baud_rates"],
                            baud_default=e["baud_default"])
                    for m, e in MODELS["load"].items()}
POWER_DRIVERS = {m: e["driver"] for m, e in MODELS["power"].items()}
LOAD_DRIVERS = {m: e["driver"] for m, e in MODELS["load"].items()}
