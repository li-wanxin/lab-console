"""自动化 API 回归 (模拟设备, 不占串口/不联外网)。

覆盖: /api/info · /api/state · /api/scope/wave(全新/缓存/压缩) · /api/record/data
      · 记录→停止→导出 全流程 · estop。
运行: python tools/test_api_automation.py
"""
import json
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, ".")
import app as A  # noqa: E402

srv = A.build_server("127.0.0.1", 0)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"


def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def dev(st, did):
    return next(d for d in st["devices"] if d["id"] == did)


# 1) /api/info
code, info = get("/api/info")
assert code == 200 and info["ok"] is True and info["api_version"] == 1, info
assert info["app_version"] == A.APP_VERSION and info["port"] == port
assert [d["id"] for d in info["devices"]] == ["d1", "d2", "d3"], info["devices"]
print("info OK:", info["app_version"], info["port"])

# 2) /api/state 轻量: 不含 wave
code, st = get("/api/state")
assert code == 200 and st["app_version"] == A.APP_VERSION
scope = dev(st, "d3")
assert "wave" not in scope and "scope" in scope and "channels" in scope, scope.keys()
assert set(("devices", "limits", "sweep", "busy", "alerts")) <= set(st)
print("state OK: keys =", sorted(st.keys()))

# 3) 连模拟示波器 → /api/scope/wave
code, st = post("/api/connect", {"dev": "d3", "port": "SIM", "sim": True})
assert code == 200 and dev(st, "d3")["connected"] is True, st.get("error")
code, w = get("/api/scope/wave?dev=d3&ch=1")
assert code == 200, w
for k in ("y", "x0", "dx", "n", "n_original", "vdiv", "off", "tdiv", "trig", "srate",
          "run", "vpp", "vavg", "freq", "downsampled", "t_end"):
    assert k in w, ("缺少字段", k)
assert w["fresh"] is True and w["downsampled"] is False and w["n"] == len(w["y"]) > 100
assert w["vdiv"] == 0.5 and w["tdiv"] == 0.01 and w["n_original"] == w["n"]
print("scope/wave fresh OK: n =", w["n"], "vdiv =", w["vdiv"], "tdiv =", w["tdiv"])

# 3b) 缓存帧
code, w2 = get("/api/scope/wave?dev=d3&ch=1&fresh=0")
assert code == 200 and w2["fresh"] is False and len(w2["y"]) == len(w["y"]), w2.get("fresh")
print("scope/wave cached OK")

# 3c) 压缩: max_points 上限生效, 且保留极值
code, w3 = get("/api/scope/wave?dev=d3&ch=1&fresh=0&max_points=200")
assert code == 200 and w3["downsampled"] is True and len(w3["y"]) <= 200, w3.get("n")
assert abs(max(w3["y"]) - max(w["y"])) < 1e-6 and abs(min(w3["y"]) - min(w["y"])) < 1e-6
assert w3["dx"] > w["dx"] and w3["n_original"] == w["n"]
print("scope/wave max_points OK: n =", w3["n"], "dx =", w3["dx"])

# 3d) 参数错误 → 400
code, err = get("/api/scope/wave?dev=d3&ch=9")
assert code == 400 and "error" in err, (code, err)
print("scope/wave bad ch -> 400 OK")

# 4) 连模拟电源, 设定/开输出/记录
code, st = post("/api/connect", {"dev": "d1", "port": "SIM", "sim": True})
assert code == 200 and dev(st, "d1")["connected"] is True, st.get("error")
code, st = post("/api/power/set", {"dev": "d1", "ch": 1, "v": 5.0, "i": 1.0})
assert code == 200 and dev(st, "d1")["channels"]["1"]["vset"] == 5.0
code, st = post("/api/power/output", {"dev": "d1", "ch": 1, "on": True})
assert code == 200 and dev(st, "d1")["channels"]["1"]["on"] is True

tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
tmp.close()
code, rec = post("/api/record/start", {"dev": "d1", "channels": [1], "path": tmp.name})
assert code == 200 and "id" in rec, rec
rid = rec["id"]
time.sleep(2.6)

# 4a) 录制中取数据
code, data = get(f"/api/record/data?id={rid}")
assert code == 200 and data["status"] == "recording" and data["count"] == len(data["rows"]) >= 2, data
assert data["columns"][0] == "t" and len(data["columns"]) == len(data["rows"][0])
assert data["columns"][1:4] == ["CH1_电压_V", "CH1_电流_A", "CH1_功率_W"], data["columns"]
print("record/data (recording) OK:", data["count"], "rows,", data["columns"])

# 4b) 停止后可继续取, 再导出
code, stop = post("/api/record/stop", {"id": rid})
assert code == 200 and stop["stopped"] is True, stop
code, data = get(f"/api/record/data?id={rid}")
assert code == 200 and data["status"] == "stopped", data.get("status")
code, exp = post("/api/record/export", {"id": rid})
assert code == 200 and exp["ok"] is True, exp
import os
assert os.path.getsize(tmp.name) > 1000
code, data = get(f"/api/record/data?id={rid}")
assert code == 400 and "error" in data, (code, data)
print("record/data (stopped -> export) OK; export size =", os.path.getsize(tmp.name))
os.unlink(tmp.name)

# 5) estop
code, st = post("/api/estop", {})
assert code == 200 and dev(st, "d1")["channels"]["1"]["on"] is False
print("estop OK")

srv.shutdown()
print("ALL API AUTOMATION CHECKS OK")
