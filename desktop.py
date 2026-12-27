#!/usr/bin/env python3
"""
Lab Console —— 桌面版入口
==========================
用一个原生窗口（Windows WebView2）承载界面，双击即开，不经过浏览器。

    python desktop.py          # 直接从源码运行
    dist/LabConsole-Portable.exe  # 打包后的成品 (显示名 Lab Console)

界面与后端在本机回环地址通信（127.0.0.1，默认随机端口），外部无法直接访问；
实际监听的 host/port 写入用户数据目录的 api.json（见 app.api_info_path），
供本机其他程序/自动化脚本发现。可选参数:
    --port N        固定 API 端口（也可用环境变量 LAB_CONSOLE_PORT）
    --headless      不打开窗口，只运行 HTTP API 服务
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

import app as backend

APP_TITLE = "Lab Console"

# 与 setup.iss 的 AppMutex 一致: 安装器据此在开始安装前检测程序是否在运行
MUTEX_NAME = "LabConsoleAppMutex"
_MUTEX_HANDLE = None  # 持有引用防止 GC 释放互斥量


def _acquire_mutex() -> None:
    """Windows 下创建命名互斥量, 供 Inno 安装器 AppMutex 检测程序是否运行。"""
    global _MUTEX_HANDLE
    if sys.platform != "win32":
        return
    try:
        import ctypes
        _MUTEX_HANDLE = ctypes.windll.kernel32.CreateMutexW(
            None, False, MUTEX_NAME)
    except Exception:  # noqa: BLE001
        _MUTEX_HANDLE = None


class Api:
    """暴露给前端的原生能力（另存为对话框等）。"""

    def __init__(self) -> None:
        self._window = None
        self.wv = None
        self.last_dir = str(Path.home() / "Documents")

    # ---------- 导出 ----------
    def save_csv(self, role: str = "power") -> dict:
        try:
            with backend.BENCH.lock:
                name, text = backend.BENCH.export(role)
            if not text:
                return {"ok": False, "error": "暂无数据可导出"}
            if self._window is None or self.wv is None:
                return {"ok": False, "error": "当前环境不支持另存为对话框"}
            target = self._window.create_file_dialog(
                self.wv.SAVE_DIALOG,
                directory=self.last_dir,
                save_filename=name,
                file_types=("CSV 文件 (*.csv)",),
            )
            if not target:
                return {"ok": False, "cancelled": True}
            path = Path(target if isinstance(target, str) else target[0])
            if path.suffix.lower() != ".csv":
                path = path.with_suffix(".csv")
            # 用 bytes 写入：csv 生成的是 \r\n，文本模式会在 Windows 上二次转换出空行
            path.write_bytes(text.encode("utf-8-sig"))
            self.last_dir = str(path.parent)
            backend.BENCH.log("ok", f"已导出 {path.name}（{path.stat().st_size} 字节）")
            return {"ok": True, "path": str(path)}
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return {"ok": False, "error": str(exc)}

    def save_png(self, data_b64: str, default_name: str = "示波器截图.png") -> dict:
        """示波器高清截图（浏览器端 canvas 生成的 PNG base64）：另存为对话框并写文件。"""
        try:
            import base64
            raw = base64.b64decode(str(data_b64).split(",", 1)[-1] if "," in str(data_b64)[:80]
                                   else data_b64)
            if not raw:
                return {"ok": False, "error": "图片数据为空"}
            if self._window is None or self.wv is None:
                return {"ok": False, "error": "当前环境不支持另存为对话框"}
            target = self._window.create_file_dialog(
                self.wv.SAVE_DIALOG,
                directory=self.last_dir,
                save_filename=default_name or "示波器截图.png",
                file_types=("PNG 图片 (*.png)",),
            )
            if not target:
                return {"ok": False, "cancelled": True}
            path = Path(target if isinstance(target, str) else target[0])
            if path.suffix.lower() != ".png":
                path = path.with_suffix(".png")
            path.write_bytes(raw)
            self.last_dir = str(path.parent)
            backend.BENCH.log("ok", f"已保存示波器截图 {path.name}（{path.stat().st_size} 字节）")
            return {"ok": True, "path": str(path)}
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return {"ok": False, "error": str(exc)}

    def pick_save_path(self, default_name: str = "") -> dict:
        """记录功能：弹出另存为对话框，只返回所选路径，不写文件。"""
        try:
            if self._window is None or self.wv is None:
                return {"ok": False, "error": "当前环境不支持另存为对话框"}
            target = self._window.create_file_dialog(
                self.wv.SAVE_DIALOG,
                directory=self.last_dir,
                save_filename=default_name or "记录.csv",
                file_types=("CSV 文件 (*.csv)",),
            )
            if not target:
                return {"cancelled": True}
            path = Path(target if isinstance(target, str) else target[0])
            if path.suffix.lower() != ".csv":
                path = path.with_suffix(".csv")
            return {"ok": True, "path": str(path)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def pick_dir(self) -> dict:
        """记录功能：弹出系统目录选择对话框，返回所选目录路径。"""
        try:
            if self._window is None or self.wv is None:
                return {"ok": False, "error": "当前环境不支持目录选择"}
            target = self._window.create_file_dialog(
                self.wv.FOLDER_DIALOG,
                directory=self.last_dir,
            )
            if not target:
                return {"cancelled": True}
            d = target if isinstance(target, str) else target[0]
            return {"ok": True, "path": str(d)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def reveal(self, path: str) -> dict:
        """在资源管理器中定位文件。"""
        try:
            import subprocess
            subprocess.Popen(["explorer", "/select,", path])
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}


def _window_size() -> tuple[int, int]:
    """按屏幕分辨率给一个合适的初始窗口尺寸。"""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    except Exception:  # noqa: BLE001
        sw, sh = 1920, 1080
    w = max(1120, min(1580, int(sw * 0.86)))
    h = max(700, min(1000, int(sh * 0.88)))
    return w, h


def _start_server(port: int = 0) -> tuple[threading.Thread, str]:
    """启动本地 HTTP 服务, 并把实际端口写入 api.json 供外部程序发现。

    port=0 随机端口; 指定端口被占用时退回随机端口（仍可通过 api.json 找到）。
    """
    srv = None
    if port:
        try:
            srv = backend.build_server("127.0.0.1", port)
        except OSError as exc:
            print(f"端口 {port} 不可用（{exc}），改用随机端口")
    if srv is None:
        srv = backend.build_server("127.0.0.1", 0)
    real = srv.server_address[1]
    backend.write_api_info(real)
    t = threading.Thread(target=srv.serve_forever, daemon=True, name="http")
    t.start()
    return t, f"http://127.0.0.1:{real}/"


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Lab Console 桌面版")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("LAB_CONSOLE_PORT") or 0),
                    help="HTTP API 端口（默认 0=随机；也可用环境变量 LAB_CONSOLE_PORT）")
    ap.add_argument("--headless", action="store_true",
                    help="不打开窗口，只运行 HTTP API 服务（供外部自动化系统调用）")
    args, _unknown = ap.parse_known_args()   # 忽略打包器/系统可能传入的额外参数
    return args


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    args = _parse_args()
    _acquire_mutex()
    _thread, url = _start_server(args.port)
    print(f"API 就绪: {url}api/  服务信息: {backend.api_info_path()}")

    # 无窗口模式: 纯 HTTP API 服务（自动化测试系统/被其他软件调用时用）
    if args.headless:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            backend.clear_api_info()
            backend.shutdown()
            os._exit(0)
        return

    try:
        import webview
    except ImportError:
        print("未安装 pywebview，改用浏览器模式…")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            backend.clear_api_info()
            backend.shutdown()
        return

    api = Api()
    api.wv = webview

    win_w, win_h = _window_size()
    window = webview.create_window(
        APP_TITLE,
        url,
        js_api=api,
        width=win_w,
        height=win_h,
        min_size=(1120, 700),
        background_color="#0a0e13",
    )
    api._window = window

    print(f"桌面窗口已启动: {url}")

    try:
        webview.start(debug=False, private_mode=False)
    except Exception as exc:  # noqa: BLE001
        # WebView2 运行时缺失等情况下退回浏览器，保证软件仍可用
        print(f"桌面窗口启动失败({exc})，改用浏览器打开…")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    finally:
        backend.shutdown()
        backend.clear_api_info()
        print("已退出，仪器输出已关闭")
        # 强制结束进程: 不给残留线程/WebView2 子进程拖住退出的机会,
        # 避免覆盖安装时 Inno 卡在"关闭应用程序"
        os._exit(0)


if __name__ == "__main__":
    main()
