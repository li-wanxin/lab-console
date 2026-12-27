"""示波器「停止后补细节 / 高清单次抓取」回归测试（模拟设备）。

验证:
- 运行中绘图缓存是 700 桶包络 (轻量实时);
- STOP 后自动切到高密度包络 (2400 桶) 且 n0 不变 (模拟器每帧 800 点 → 1600 个绘图点);
- POST /api/scope/capture: 已停状态 was_run=false 不改变状态; 运行中 was_run=true 读完自动恢复 RUN;
- max_points 压缩 / 错误参数 / 通道全关 400。

运行: python tools/test_scope_hi.py
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, ".")
import app as A  # noqa: E402

srv = A.build_server("127.0.0.1", 0)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"


def _req(path, body=None):
    req = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def get(path):
    return _req(path)


def post(path, body):
    return _req(path, body)


def scope_of(st):
    return next(d for d in st["devices"] if d["id"] == "d3")


def wait_view(pred, timeout=6.0):
    t0 = time.time()
    st = None
    while time.time() - t0 < timeout:
        _, st = get("/api/status?watch=d3")
        sc = scope_of(st)
        wave = sc.get("wave") or {}
        w = wave.get("ch1") or wave.get("ch2")
        if w and pred(w):
            return st, w
        time.sleep(0.1)
    raise AssertionError(f"等待绘图缓存超时: {st and (scope_of(st).get('wave') or {}).keys()}")


# 1) 连接模拟示波器 (SIM)
code, st = post("/api/connect", {"dev": "d3", "port": "SIM", "sim": True})
assert code == 200 and scope_of(st)["connected"] is True, st.get("error")

# 2) 运行中: 700 桶包络 → 800 点原始 → step=2 → 800 个绘图点
st, w = wait_view(lambda w: w.get("n0") == 800)
assert len(w["y"]) == 800, len(w["y"])
# 每桶 min/max 两点各占 half-bucket: step=2 → dx = dx0 (总跨度 = n0*dx0, 不横向拉宽)
assert w["dx0"] > 0 and abs(w["dx"] - w["dx0"]) < 1e-15, (w["dx"], w["dx0"])
assert abs(len(w["y"]) * w["dx"] - w["n0"] * w["dx0"]) <= 2 * w["dx0"]
print("run view OK: n0 =", w["n0"], "drawn =", len(w["y"]), "buckets = 700")

# 3) STOP → 自动切到 2400 桶包络 → 1600 个绘图点, dx = dx0
code, st = post("/api/scope/action", {"dev": "d3", "action": "stop"})
assert code == 200 and scope_of(st)["run"] is False
st, w = wait_view(lambda w: len(w.get("y") or []) == 1600)
# step=1 → 两点各占 dx0/2; 总跨度仍 = n0*dx0 (不会因 1600 点把画面拉宽 2 倍)
assert w["n0"] == 800 and abs(w["dx"] - w["dx0"] / 2) < 1e-15, (w["n0"], w["dx"], w["dx0"])
assert abs(len(w["y"]) * w["dx"] - w["n0"] * w["dx0"]) <= 2 * w["dx0"]
print("stopped view OK: n0 =", w["n0"], "drawn =", len(w["y"]), "buckets = 2400")

# 4) 已停状态高清单次抓取: 不改运行状态, 全量不压缩
code, cap = post("/api/scope/capture", {"dev": "d3", "max_points": 0})
assert code == 200 and cap["ok"] is True, cap
assert cap["was_run"] is False and cap["run"] is False, cap
assert set(cap["channels"]) >= {"1", "2"}, cap["channels"].keys()
c1 = cap["channels"]["1"]
assert c1["n"] == c1["n_original"] == len(c1["y"]) == 800 and c1["downsampled"] is False
assert c1["vdiv"] > 0 and "off" in c1 and "vpp" in c1 and "freq" in c1
print("capture (stopped) OK: channels =", sorted(cap["channels"]), "n =", c1["n"])

# 5) max_points 压缩
code, cap2 = post("/api/scope/capture", {"dev": "d3", "max_points": 200})
assert code == 200 and cap2["channels"]["1"]["downsampled"] is True
assert len(cap2["channels"]["1"]["y"]) <= 200, len(cap2["channels"]["1"]["y"])

# 6) 运行中抓取: 自动恢复 RUN
code, st = post("/api/scope/action", {"dev": "d3", "action": "run"})
assert code == 200 and scope_of(st)["run"] is True
code, cap3 = post("/api/scope/capture", {"dev": "d3", "max_points": 100})
assert code == 200 and cap3["was_run"] is True and cap3["run"] is True, cap3
_, st = get("/api/state")
assert scope_of(st)["run"] is True, "抓取后应自动恢复 RUN"
print("capture (running) OK: was_run =", cap3["was_run"], "run =", cap3["run"])

# 7) 错误路径
code, err = post("/api/scope/capture", {"dev": "d3", "max_points": "abc"})
assert code == 400 and "max_points" in err["error"], err
code, err = post("/api/scope/capture", {})
assert code == 400 and "dev" in err["error"], err

# 8) 通道全关 → 400
post("/api/scope/action", {"dev": "d3", "action": "ch1"})
post("/api/scope/action", {"dev": "d3", "action": "ch2"})
code, err = post("/api/scope/capture", {"dev": "d3"})
assert code == 400 and "通道" in err["error"], err
print("error paths OK")

print("ALL SCOPE HI TESTS OK")
