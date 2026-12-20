"""回归: 电源未连接时先设参数 → 连接后应写入仪器而不是被仪器默认值覆盖。

用模拟模式跑 (不占串口): 连接前先把 CH1 预置成 12V/1.5A, 连接后检查
1) 状态里 vset/iset 仍是 12/1.5; 2) 模拟器内部 set_v/set_i 已被写成 12/1.5;
3) 未预置的 CH2 仍取仪器读回值; 4) 超量程被拒; 5) 断开后同样可预置。
"""
import sys

sys.path.insert(0, ".")
import app as A  # noqa: E402

b = A.Bench()
b.add_instrument("power")               # 电源 1 (d1)
b.add_instrument("load")                # 负载 1 (d2)
d1 = next(d for d in b.devices.values() if d.role == "power")

# 1) 超量程要在未连接时就挡住
for bad in (dict(ch=1, v=31.0), dict(ch=3, v=5.5), dict(ch=1, i=0.0), dict(ch=1, i=3.1)):
    try:
        b.power_set(d1.id, bad["ch"], bad.get("v"), bad.get("i"))
        raise AssertionError(f"应被拒绝: {bad}")
    except A.InstrumentError:
        pass

# 2) 未连接预置
st = b.power_set(d1.id, 1, 12.0, 1.5)
ch1 = st["devices"][0]["channels"][1]
assert (ch1["vset"], ch1["iset"]) == (12.0, 1.5), ch1
assert d1.pending.get(1) == {"v": 12.0, "i": 1.5}, d1.pending
print("pre-set while disconnected OK:", ch1["vset"], ch1["iset"])

# 组合卡那种只改电压 (amps=None) 也要保留原限流
st = b.power_set(d1.id, 1, 9.0, None)
ch1 = st["devices"][0]["channels"][1]
assert (ch1["vset"], ch1["iset"]) == (9.0, 1.5), ch1
print("pre-set voltage only keeps iset OK")

# 3) 模拟连接 (不打开真实串口)
st = b.connect(d1.id, "SIM", 0, True, True)     # sim=True, safe_start=True
ch1 = st["devices"][0]["channels"][1]
ch2 = st["devices"][0]["channels"][2]
assert st["devices"][0]["connected"] is True
assert (ch1["vset"], ch1["iset"]) == (9.0, 1.5), ("连接后预置被覆盖", ch1)
assert d1.driver.set_v[1] == 9.0 and d1.driver.set_i[1] == 1.5, d1.driver.set_v
assert not d1.pending, ("预置应在写入后清掉", d1.pending)
assert (ch2["vset"], ch2["iset"]) == (0.0, 0.1), ("未预置通道应保留仪器读回值", ch2)
assert all(not ch["on"] for ch in st["devices"][0]["channels"].values()), "safe_start 应关闭输出"
print("connect applied preset OK: CH1", ch1["vset"], ch1["iset"], "| CH2", ch2["vset"], ch2["iset"])

# 4) 断开后再次预置/重连
b.disconnect(d1.id)
st = b.power_set(d1.id, 1, 5.0, 0.8)
assert st["devices"][0]["channels"][1]["vset"] == 5.0
st = b.connect(d1.id, "SIM", 0, True, True)
assert (d1.driver.set_v[1], d1.driver.set_i[1]) == (5.0, 0.8), (d1.driver.set_v, d1.driver.set_i)
print("reconnect applied new preset OK")
print("ALL OK")
