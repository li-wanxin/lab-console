"""MCP 服务回归测试（模拟设备，不占串口/不联外网）。

启动一个进程内 Lab Console HTTP 服务（随机端口），以子进程方式拉起 mcp_server.py（--url 指向它），
通过 stdin/stdout 发 JSON-RPC：initialize / tools/list / tools/call 全流程。

运行: python tools/test_mcp.py
"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, ".")
import app as A  # noqa: E402

srv = A.build_server("127.0.0.1", 0)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"

proc = subprocess.Popen(
    [sys.executable, "mcp_server.py", "--url", BASE],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
)
q: "queue.Queue[dict]" = queue.Queue()
stderr_lines: list[str] = []


def _reader():
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            q.put(json.loads(line))
        except ValueError:
            stderr_lines.append("stdout 非 JSON: " + line[:200])


def _err_reader():
    for raw in proc.stderr:
        stderr_lines.append(raw.decode("utf-8", "replace").rstrip())


threading.Thread(target=_reader, daemon=True).start()
threading.Thread(target=_err_reader, daemon=True).start()

_next_id = 0


def send(obj):
    proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()


def rpc(method, params=None, timeout=60):
    global _next_id
    _next_id += 1
    mid = _next_id
    send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params if params is not None else {}})
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            msg = q.get(timeout=max(0.05, timeout - (time.time() - t0)))
        except queue.Empty:
            break
        if msg.get("id") == mid:
            return msg
    raise TimeoutError(f"RPC 超时: {method}")


def notify(method, params=None):
    send({"jsonrpc": "2.0", "method": method, "params": params or {}})


def tool(name, **args):
    r = rpc("tools/call", {"name": name, "arguments": args})
    assert "result" in r, r
    res = r["result"]
    payload = json.loads(res["content"][0]["text"])
    return res, payload


def dev(st, did):
    return next(d for d in st["devices"] if d["id"] == did)


def ch_of(d, ch):
    c = d["channels"]
    if isinstance(c, dict):
        return c.get(str(ch), c.get(ch))
    return c[ch]


try:
    # ---- 1) initialize / ping / 通知不回包 ----
    r = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "0"}})
    res = r["result"]
    assert res["protocolVersion"] == "2025-06-18", res
    assert res["serverInfo"]["name"] == "lab-console" and res["serverInfo"]["version"], res
    assert "tools" in res["capabilities"] and res.get("instructions"), res
    print("initialize OK:", res["serverInfo"], res["protocolVersion"])

    # 老协议版本协商 → 原样回显
    r = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "0"}})
    assert r["result"]["protocolVersion"] == "2024-11-05", r

    notify("notifications/initialized")
    time.sleep(0.2)
    assert q.empty(), "通知不应产生响应"

    assert rpc("ping")["result"] == {}
    print("ping OK")

    # ---- 2) tools/list ----
    tools = rpc("tools/list")["result"]["tools"]
    names = [t["name"] for t in tools]
    expected = {
        "lab_info", "lab_state", "lab_status", "lab_ports", "lab_selftest",
        "lab_connect", "lab_disconnect", "lab_device_add", "lab_device_remove", "lab_device_reorder",
        "lab_power_set", "lab_power_output", "lab_load_set", "lab_load_input",
        "lab_scope_action", "lab_scope_wave", "lab_scope_capture",
        "lab_sweep_start", "lab_sweep_stop", "lab_sweep_status",
        "lab_record_start", "lab_record_stop", "lab_record_data", "lab_record_export",
        "lab_record_discard", "lab_estop", "lab_limits_set", "lab_shutdown",
    }
    assert set(names) == expected, set(names) ^ expected
    assert len(names) == len(set(names)) == 28, len(names)
    for t in tools:
        assert t["description"], t["name"]
        sch = t["inputSchema"]
        assert sch["type"] == "object" and isinstance(sch["properties"], dict), t["name"]
        assert isinstance(sch.get("required", []), list)
        assert t.get("annotations"), t["name"]
    print("tools/list OK:", len(tools), "tools")

    # ---- 3) 只读工具 ----
    res, info = tool("lab_info")
    assert not res.get("isError") and info["ok"] is True and info["api_version"] == 1, info
    assert [d["id"] for d in info["devices"]] == ["d1", "d2", "d3"]
    assert "structuredContent" in res and res["structuredContent"] == info

    res, st = tool("lab_state")
    assert not res.get("isError") and "wave" not in dev(st, "d3"), st.get("error")
    assert "history" not in st and "devices" in st and "limits" in st

    res, st = tool("lab_state", watch="d3")
    assert not res.get("isError")

    res, ports = tool("lab_ports")
    assert not res.get("isError") and "ports" in ports

    res, st = tool("lab_status")
    assert not res.get("isError") and "history" in st

    res, st = tool("lab_scope_wave", dev="d3")
    assert res.get("isError") is True and "未连接" in st.get("error", ""), st
    print("read tools OK")

    # ---- 4) 参数校验 / 协议错误 ----
    res, p = tool("lab_power_output", dev="d1")     # 缺 on
    assert res.get("isError") is True and "on" in p["error"], p

    res, p = tool("lab_power_output", dev="d1", on="maybe")
    assert res.get("isError") is True and "布尔" in p["error"], p

    res, p = tool("lab_power_set", dev="d1", ch=1, v=99)
    assert res.get("isError") is True and "超出范围" in p["error"] and p.get("http_status") == 400, p

    res, p = tool("lab_power_set", dev="d1", ch=1)
    assert res.get("isError") is True and "至少" in p["error"], p

    res, p = tool("lab_connect", dev="nope", sim=True)
    assert res.get("isError") is True and p.get("http_status") == 400, p

    res, p = tool("lab_sweep_start", type="load", pdev="d1", ldev="d2", start=0.1, end=0.3, step=0.1)
    assert res.get("isError") is True and "v_fixed" in p["error"], p

    r = rpc("tools/call", {"name": "no_such_tool", "arguments": {}})
    assert r["error"]["code"] == -32602, r
    r = rpc("no/such/method")
    assert r["error"]["code"] == -32601, r
    print("validation / protocol errors OK")

    # ---- 5) 电源：未连接预置 → sim 连接后写入 → 输出 → estop ----
    res, st = tool("lab_power_set", dev="d1", ch=1, v=5.0, i=0.5)
    assert not res.get("isError"), st
    assert "history" not in st and "recent" not in st       # 控制类返回已裁剪
    c1 = ch_of(dev(st, "d1"), 1)
    assert c1["vset"] == 5.0 and c1["iset"] == 0.5, c1

    res, st = tool("lab_connect", dev="d1", sim=True)
    assert not res.get("isError") and dev(st, "d1")["connected"] is True
    c1 = ch_of(dev(st, "d1"), 1)
    assert c1["vset"] == 5.0 and c1["iset"] == 0.5, c1

    res, st = tool("lab_power_output", dev="d1", ch=1, on=True)
    assert not res.get("isError") and ch_of(dev(st, "d1"), 1)["on"] is True

    res, st = tool("lab_estop")
    assert not res.get("isError") and ch_of(dev(st, "d1"), 1)["on"] is False
    print("power preset/connect/output/estop OK")

    # ---- 6) 负载 ----
    res, st = tool("lab_connect", dev="d2", sim=True)
    assert not res.get("isError") and dev(st, "d2")["connected"] is True

    res, st = tool("lab_load_set", dev="d2", mode="cc", value=0.2)
    assert not res.get("isError"), st
    d2 = dev(st, "d2")
    assert d2["mode"] == "CC" and abs(d2["level"] - 0.2) < 1e-9, d2

    res, st = tool("lab_load_input", dev="d2", on=True)
    assert not res.get("isError") and dev(st, "d2")["on"] is True

    res, p = tool("lab_load_set", dev="d2", mode="CC", value=999)
    assert res.get("isError") is True, p     # 超量程/已自动关输入等都应报错或至少被拒
    res, st = tool("lab_load_input", dev="d2", on=False)
    assert not res.get("isError") and dev(st, "d2")["on"] is False
    print("load OK")

    # ---- 7) 示波器：连接 sim → 取波形（压缩 / 默认点数） ----
    res, st = tool("lab_connect", dev="d3", sim=True)
    assert not res.get("isError") and dev(st, "d3")["connected"] is True, st

    res, w = tool("lab_scope_wave", dev="d3", ch=1, max_points=200)
    assert not res.get("isError"), w
    for k in ("x0", "dx", "n", "n_original", "t_end", "y", "downsampled", "vdiv", "off",
              "tdiv", "trig", "srate", "run", "vpp", "vavg", "freq", "fresh"):
        assert k in w, ("缺少字段", k)
    assert w["downsampled"] is True and len(w["y"]) <= 200 and w["n"] == len(w["y"]), (w["n"], w["downsampled"])
    print("scope wave OK: n =", w["n"], "fresh =", w["fresh"], "vdiv =", w["vdiv"], "tdiv =", w["tdiv"])

    res, w2 = tool("lab_scope_wave", dev="d3")      # 默认 max_points=1000
    assert not res.get("isError") and w2["n"] == len(w2["y"]) <= 1000, w2.get("n")
    assert w2["downsampled"] == (w2["n_original"] > 1000), (w2["n_original"], w2["downsampled"])

    res, w3 = tool("lab_scope_wave", dev="d3", ch=2, fresh=False)
    assert not res.get("isError") and w3["ch"] == 2

    res, p = tool("lab_scope_wave", dev="d3", ch=3)
    assert res.get("isError") is True and p.get("http_status") == 400, p

    res, st = tool("lab_scope_action", dev="d3", action="run")
    assert not res.get("isError")
    res, p = tool("lab_scope_action", dev="d3", action="bogus")
    assert res.get("isError") is True and "action" in p["error"], p
    print("scope action OK")

    # 高清单次抓取: 压缩 / 全量 / 运行状态恢复
    res, cap = tool("lab_scope_capture", dev="d3", max_points=300)
    assert not res.get("isError"), cap
    assert cap["ok"] is True and isinstance(cap["was_run"], bool), cap
    assert "1" in cap["channels"], cap["channels"].keys()
    c1 = cap["channels"]["1"]
    for k in ("y", "x0", "dx", "n", "n_original", "vdiv", "off", "vpp", "vavg", "freq"):
        assert k in c1, ("capture 帧缺字段", k)
    assert len(c1["y"]) <= 300, len(c1["y"])
    res, st = tool("lab_state")
    assert dev(st, "d3")["run"] is True, ("抓取后应恢复 RUN", dev(st, "d3").get("run"))
    res, cap2 = tool("lab_scope_capture", dev="d3", max_points=0)
    assert not res.get("isError"), cap2
    c12 = cap2["channels"]["1"]
    assert c12["n"] == c12["n_original"] == len(c12["y"]) > 0
    res, p = tool("lab_scope_capture")
    assert res.get("isError") is True and "dev" in p["error"], p
    # 已 STOP 时抓取不改变状态
    tool("lab_scope_action", dev="d3", action="stop")
    res, cap3 = tool("lab_scope_capture", dev="d3", max_points=200)
    assert not res.get("isError") and cap3["was_run"] is False and cap3["run"] is False, cap3
    res, st = tool("lab_state")
    assert dev(st, "d3")["run"] is False
    tool("lab_scope_action", dev="d3", action="run")
    print("scope capture OK: was_run =", cap["was_run"], "n =", c12["n"])

    # ---- 8) 记录：开始 → 取数 → 停止 → 导出 → 记录消失 ----
    tmpdir = tempfile.mkdtemp(prefix="labconsole_mcp_")
    rec_path = os.path.join(tmpdir, "mcp_rec.xlsx")
    res, rec = tool("lab_record_start", dev="d1", channels=[1], interval=0.8, path=rec_path)
    assert not res.get("isError") and isinstance(rec.get("id"), int), rec
    rid = rec["id"]
    time.sleep(2.2)
    res, data = tool("lab_record_data", id=rid)
    assert not res.get("isError") and data["status"] == "recording" and data["count"] >= 1, data
    assert data["columns"][0] == "t" and len(data["rows"][0]) == len(data["columns"])
    res, stopped = tool("lab_record_stop", id=rid)
    assert not res.get("isError") and stopped.get("stopped") is True, stopped
    res, data2 = tool("lab_record_data", id=rid)
    assert not res.get("isError") and data2["status"] == "stopped" and data2["count"] == data["count"]
    res, exp = tool("lab_record_export", id=rid, chart=False)
    assert not res.get("isError") and exp.get("ok") is True and os.path.isfile(exp["path"]), exp
    res, err = tool("lab_record_data", id=rid)
    assert res.get("isError") is True and err.get("http_status") == 400, err
    res, err = tool("lab_record_discard", id=rid)
    assert res.get("isError") is True, err
    print("record OK: id =", rid, "rows =", data["count"], "xlsx =", os.path.basename(exp["path"]))

    # ---- 9) IV 扫描：启动 → 轮询完成 → 点数据 ----
    res, st = tool("lab_sweep_start", type="load", pdev="d1", ldev="d2", ch=1,
                   v_fixed=5.0, start=0.1, end=0.3, step=0.1, dwell_ms=50)
    assert not res.get("isError"), st
    sw = None
    t0 = time.time()
    while time.time() - t0 < 20:
        res, s = tool("lab_sweep_status")
        assert not res.get("isError"), s
        sw = s["sweep"]
        if not sw.get("running"):
            break
        time.sleep(0.2)
    assert sw and sw["running"] is False, sw
    assert len(sw["points"]) >= 2, (len(sw["points"]), sw.get("message"))
    assert {"set", "v", "i", "p"} <= set(sw["points"][0]), sw["points"][0]
    assert sw["message"] == "扫描完成" or "完成" in str(sw.get("message")), sw.get("message")
    # safe_end=true 扫描完会自动关输出
    res, st = tool("lab_state")
    assert ch_of(dev(st, "d1"), 1)["on"] is False
    print("sweep OK:", len(sw["points"]), "points, message =", sw.get("message"))

    # 已有扫描时的错误路径：再起一个 psu 扫描（此时已空闲，先用非法参数验证）
    res, p = tool("lab_sweep_start", type="psu", pdev="d1", ldev="d2", start=1.0, end=2.0, step=0.5)
    assert res.get("isError") is True and "i_load" in p["error"], p

    # ---- 10) 保护限值 ----
    res, st = tool("lab_limits_set", max_i=2.5, auto_trip=True)
    assert not res.get("isError") and st["limits"]["max_i"] == 2.5 and st["limits"]["auto_trip"] is True
    res, p = tool("lab_limits_set")
    assert res.get("isError") is True and "至少" in p["error"], p
    print("limits OK")

    # ---- 11) 设备管理：新增→重排→移除 ----
    res, st = tool("lab_device_add", role="power")
    assert not res.get("isError"), st
    ids = [d["id"] for d in st["devices"]]
    assert len(ids) == 4 and "d4" in ids, ids
    res, st = tool("lab_device_reorder", ids=[ids[3], ids[0], ids[1], ids[2]])
    assert not res.get("isError") and [d["id"] for d in st["devices"]][0] == ids[3]
    res, st = tool("lab_device_remove", dev="d4")
    assert not res.get("isError") and [d["id"] for d in st["devices"]] == ["d1", "d2", "d3"]
    print("device manage OK")

    # ---- 12) 协议层边界：坏 JSON / 批量 / 未知通知 ----
    proc.stdin.write(b"{not json\n")
    proc.stdin.flush()
    bad = q.get(timeout=5)
    assert bad.get("error", {}).get("code") == -32700, bad
    notify("notifications/some_unknown_event")
    time.sleep(0.1)
    assert q.empty()

    print("ALL MCP TESTS OK")
finally:
    try:
        proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    if stderr_lines:
        print("--- mcp_server stderr ---")
        print("\n".join(stderr_lines[-20:]))
