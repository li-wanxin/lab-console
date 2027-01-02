# DEVLOG · 开发与变更记录

> **给接手者（人或 AI）的话**：本文档是项目的"进度记忆"。开始任何改动前，请先读完本文和 `README.md`；
> 完成改动后，请在「版本时间线」追加一行，并同步更新「当前状态」「待办」。
> 记录时写清：改了什么、为什么（用户需求原话可摘要）、怎么验证的。

---

## 一、项目快照

- **是什么**：实验室仪器控制台（上位机）。当前驱动 ITECH IT6302 三路电源、IT8511A+/IT8510 电子负载；架构支持注册更多型号，未来接其他厂家仪器。
- **技术栈**：Python 标准库 `ThreadingHTTPServer`（后端/轮询/扫描/记录） + `pyserial`（SCPI） + `pywebview`（桌面壳） + 原生 HTML/CSS/JS（前端，Canvas 手绘曲线，无任何前端框架）。
- **仓库**：`github.com/li-wanxin/lab-console`，日常开发在 **`dev`** 分支，`master` 留给稳定发布。
- **本地目录**：`C:/Users/liwanxin/WorkBuddy/2026-10-28-22-40-24/itech-bench/`（仓库名已定为 lab-console，目录改名待做，改名后需检查 启动.bat/打包.bat 的路径引用）。

## 二、运行与验证方法

```bash
python app.py --port 8799 --no-browser   # 开发预览（后台常驻）
python desktop.py                        # 桌面壳（pywebview 原生窗口）
```

- **截图验收**：`python tools/shot.py <url> <out.png> <宽> <高> [等待秒] [要执行的JS]`——固定尺寸无边框窗口截屏。截前先移开真实鼠标（`ctypes.windll.user32.SetCursorPos(1350,870)`），否则 hover 态会污染截图。
- **DOM 探针**：临时脚本用 `webview.create_window(..., hidden=True)` + `evaluate_js` 直接驱动界面（点按钮、读状态），适合自动化回归；同一会话内 `location.reload()` 可测 localStorage 恢复。
- **模拟模式**：无硬件时勾选"模拟模式"连接，电源带输出内阻模型、负载按 CC/CV/CR/CP 计算，可跑通全部交互。
- **界面版本号**：改了 web/ 下文件必须递增 `web/index.html` 里的 `?v=N`（防缓存）。当前 **v55**。

## 三、架构地图（改哪里找哪里）

| 文件 | 职责与关键点 |
|---|---|
| `app.py` | `Bench` 类：设备字典 `devices`（`Dev`：id=d1..、role、model、channels/state）；`poll_once()` 每 **0.8s** 轮询全部设备并写 history/recordings；扫描 `start_sweep`；记录 `record_start/record_stop`（`interval` 可配、`next_t` 调度）；estop/自动脱扣 `_safety_check`；所有 API 按 `dev` 寻址（`/api/power/set {dev,ch,v,i}` 等）。`POLL_INTERVAL=0.8`。注意 app.py 是 **LF** 行尾，批量替换前先确认 |
| `instruments.py` | 驱动层：`MODEL_CATALOG` 注册型号；IT6302（3 通道 SCPI）、IT8511A+/IT8510（IT8500+ 系列同协议）；`SimPSU/SimLoad` 模拟器。SCPI 均对照官方编程手册（见 README 第五节） |
| `web/index.html` | 静态骨架 + 对话框（`#wire-mask` 接线指引、`#add-mask` 添加仪器、`#rec-mask` 记录、`#combooff-mask` 组合占用提示）；`?v=N` 版本号 |
| `web/app.js` | 全部交互。全局状态 `S`：`S.view`（设备id）、`S.combo{}`（结构选择）、`S.comboLive{}`（**正按组合接通的组合键**）、`S.loadMode{}`、`S.axis`、`S.powerCells`。渲染：`renderPowerPanel`（卡片+占用角标）、`renderPowerCurves`（Canvas+数据表）。事件委托到 document（`data-act`/`data-out`/`data-set`/`data-wire-off`）。`logicalOutputs(devId)` 生成逻辑输出列表（单路3路 或 组合卡+剩余路） |

## 四、关键业务规则（勿破坏）

1. **组合占用/接通语义（v51-v52 重构）**：切换单路/组合视图**绝不改变输出状态**。`S.comboLive[devId]` 记录正按组合方式接通的组合键：组合卡 ON 要求 `comboLive === 当前结构`；单路视图下成员通道被接通组合占用 → 显示橙色「占用」+ OFF；尝试单独开启 → `#combooff-mask` 弹窗，确认后关闭组合输出**并继续按单路开启用户请求的通道**。组合接通须过接线指引（`#wire-mask`，警示条可逐通道手动关闭输出）。
2. **输出 ON 时修改设定（v54）**：先关闭该卡通道输出（组合卡=成员两路，清 comboLive）再写新值，toast 提示"输出已关闭，请确认后重新开启"。
3. **estop 是 POST**（曾有 GET 不生效的坑）；急停/全部 OFF/成员单独关闭 都要清 `comboLive` 并 `saveComboState()`。
4. **comboLive/combo 持久化**：localStorage `itech.combo` + `itech.combolive`，启动时恢复（校验键有效性）；主题 `itech.theme`、记录目录 `itech.recdir`、记录间隔 `itech.reciv`。
5. **设备命名**：删除后再添加，序号取**最大序号+1**（不是数量+1，曾修过此 bug）。
6. **样式变量**：`:root` 的暗色组件变量必须是**真实色值**，禁止 `--x: var(--x)` 自引用（循环引用会使背景透明，v54 修过）。浅色主题在 `html.light` 下整体覆盖。
7. **数据表默认 10 行**（223px = 表头23 + 10×20），`.cell-drag` 拖拽调高/低；表格行缓存 40。

## 五、版本时间线

- **2026-10 下旬（~v28-v40）**：项目成型。三通道曲线分条+游标、电压常用值弹层、轴设置、负载四模式、IT8510 支持、多设备添加/删除/排序、联动 I-V 扫描、CSV 导出、深浅主题。过程截图在 `preview/`。
- **2026-10-31（v41-v48）**：删除交互（悬停×→确认删除两步）、单路/组合独立段式按钮、记录功能（单路/多路、独立存储目录、时间列系统时钟）、目录系统选择、负载视图左侧栏修复、负载 UI 统一、提示词/图表字体放大、**多设备重构**（任意数量电源/负载，全 API 按 dev 寻址）、接线指引弹窗（端子竖放示意图）。
- **2026-10-31（v49）**：组合「占用≠接通」语义确立：成员独立输出时组合卡不显示 ON，显示占用角标；开启组合需过接线指引并可取消。
- **2026-11-01 上午（v50）**：接线指引警示条逐通道显示实时 V/A + 手动「关闭」按钮；本地同步 STATUS 免闪。
- **2026-11-01 下午（v51）**：**组合/单路切换状态语义重构**：`S.comboOn`→`S.comboLive`，切视图不动输出；单路下占用显示；新增组合占用弹窗（关组合输出保留接线）；comboLive 持久化恢复。
- **2026-11-01 下午（v52）**：占用弹窗确认后**自动按单路开启用户请求的通道**；关闭/开启后本地同步 STATUS 消除开关闪绿。
- **2026-11-01 傍晚（v53）**：「开始记录」按钮样式统一为实底；数据表默认 10 行（可拖拽）。
- **2026-11-01 傍晚（v54）**：**修复暗色主题约 27 个 CSS 变量循环自引用导致背景透明**（根因修复，补全真实色值）；预设弹层改实底浮层；**输出 ON 时改设定先自动关输出**。
- **2026-11-01 晚（v55）**：**记录间隔可配置**（0.8s~60s，后端 next_t 调度防追帧）；IT6302 原始能力调研（MEAS/FETCH 支持 ALL 一次回三通道，串口 0.2~0.3s/轮可行）；**git 初始化**（dev 分支）并推送 GitHub `lab-console`。
- **2026-11-02（v56）**：**IT8510 真机接入，发现是老款非"+"机型，重写驱动**。用户接上 IT8510（IT-E122/CH343 → COM19）后 SCPI 全波特率无响应；用 Blinkinlabs/itech_usb_serial 参考实现探测确认：26 字节二进制私有协议、默认 4800bps（S/N 3797370020, FW 01.90）。**量程同步修正**：原界面 120V/30A/300W 是错的（那是 IT8512 的规格），官方规格书 + 真机拒绝法实测为 **120V/20A/120W**（保护设定上限 130W，CR 最高 4000Ω，CC 分辨率 0.1mA；maxI=30A/maxP=300W 被仪器 ERR-param 拒绝）。改动：instruments.py 新增 `IT8510Legacy`（帧 AA+addr+cmd+payload+cksum，设置类 ACK 回 0x12+状态码 0x80/0xA0/0xB0，查询类回显命令码，必须先发 0x20=1 远程模式）；app.py 连接分支按 `LEGACY_SERIAL` 标志直接 (port,baud) 构造、自检走 `selftest_lines()` 专用流程；连接后 meta 记录实际 baud 并同步前端 `S.cfg` 回显（修复连接设置面板不回显实际端口/波特率）；`?v=56`。验证：通信自检 PASS（IDN/模式/设定/保护限/测量全查询成功）、CC 设定 1.5A 仪器回读确认、输入 ON/OFF 正常、轮询无错误。空载测量 V/I/P=0 为正确现象（输入端未接电源）。
- **2026-11-02（v57~v63）**：**波特率按型号限制 + 侧栏仪器条目改版**。用户要求把 8510 用不到的波特率档删掉，并排查其他型号同类坑。查证：三台仪器**都不支持 115200**（原下拉第一项，最易踩）；IT8510 老款仅 4800；IT8511A+ 4800/9600/19200/38400（IT8500+ 手册）；IT6302 4800/9600/38400（无 19200）。改动：instruments.py 注册表加 `baud_rates`/`baud_default`；app.py snapshot 暴露 `model_specs`；前端 `fillBaudSelect()` 按当前型号渲染下拉、型号切换自动带默认值、移除全部硬编码 9600。随后按用户要求侧栏改版：`devEntryHtml` 名称同行右侧加**型号徽章**（`.dev-model`），副行完整规格（电源"3通道 · 30V/3A"，负载"120V 20A 120W"），悬停 tooltip 详述（CH3 5V/3A、CC/CV/CR/CP）。CSS 迭代多轮：名称被 flex 压竖排（裸文本节点包 `.dev-name` span 禁收缩）、徽章被压成"IT…"（两条 .dev-model 规则冲突，flex-shrink:1 覆盖 0，合并为 0）、规格单行截断改 `-webkit-line-clamp:2` 折行。截图验收通过；`?v=63`。提交 0683d30。

- **2026-11-02 晚（v64）**：**修复组合模式下非成员通道误走组合分支的 bug**（用户反馈：CH1+CH2 串联输出时开 CH3 也弹"需先关闭 CH1/CH2"）。根因：change 委托里 `comboMeta(devId)` 按**视图**判断而非按**被点卡片**判断——组合视图里 CH3 是单路卡却被当组合卡，导致：①开 CH3 误弹接线指引；②**改 CH3 设定会被错误分解写到 CH1/CH2**（更严重的隐藏 bug）；③关 CH3 会误清 comboLive。修复：`m = card.classList.contains('combo') ? comboMeta(devId) : null`（按卡片 .combo class 判断）。验证：探针拦截 api（放行 /api/status 保页面状态机）——组合接通后开 CH3 无弹窗直达 output{ch:3}、改 CH3 设定仅下发 set{ch:3}、CH3 开关不清 comboLive、组合卡自身开启仍正常弹接线指引。`?v=64`。

- **2026-11-02 深夜（v65/v66/v67）**：**回读精度 + 电流轴修复**（用户连续反馈：表格功率全 0 与曲线 0.003 对不上→精度不损失→CH2 仍 3 位小数→电流曲线无纵轴）。①后端 poll 舍入放宽：v/i/p 由 round(4/4/3) 改 round(6/6/6)，不再丢仪器有效位；②前端 fmtI/fmtP：小值保留 3 位有效数字去尾零（0.0002A/0.00288W），卡片读数、数据表、总功率统一；③**电流 series 丢失 axis:'right'（v55 基线就有的老 bug）**——电流画在 0~12V 电压轴上贴底恒为 0、青色电流轴从未创建；电源/负载两视图补上 axis:'right'；④轴刻度 fmt 支持小步长（按量级给位去尾零）；⑤plot 双右轴 padR 68→108（电流刻度外移 pw+54，修标签被画布裁剪）。验证：页面内 getImageData 扫描三张 canvas 标签区均有青色刻度像素；截图人工复核三列刻度（V 蓝/W 橙/A 青）齐全。`?v=67`。注意：hidden 窗口 getBoundingClientRect 不可靠（三 canvas 重叠 125px 高），量测必须用可见窗口。

- **2026-11-02 深夜（v68）**：数据表对齐 + 游标精度 + 右轴对齐格线（用户 5 点反馈）。①数据表 U/I/P 统一 toFixed(6) 补零、左对齐（用户要求按位数在后边补 0）；CSV 确认保留 round6 全精度，时间列加毫秒（_csv_time，0.8s 间隔不再同秒重复）；②游标读数框按量纲走 fmtV/fmtI/fmtP 高精度（不再统一 3~4 位丢位）；③右轴刻度改为与左轴格线 y 严格对齐：每条格线上方标功率值（橙）、下方标电流值（青），值由各自轴量程反算，数字、格线、曲线三者可对读；④数据表历史 40 行扩到 200 行（原来约 32s 就滚没了）；⑤验证：DOM 读单元格文本（P 列 0.000001 共 6 位）+ 可见窗口截图（橙/青交错紧贴格线）。?v=68。

- **2026-11-03 凌晨（v69）**：轴布局修正 + 曲线时间缩放（用户 3 点反馈）。①轴单位标签（V/A/W）移到绘图区上缘之外（padT 2→16，单位画在 padT-4），不再与最上面的刻度值（原与 W 重合的顶部功率值）重叠；②右侧功率（橙）/电流（青）刻度合并为**同一列左对齐**（格线上方功率、下方电流），padR 108→64；单位合并显示为 A/W；③**曲线数据改为全量历史均匀降采样**：后端 snapshot 对 history（20000 点≈4.4h）ceil 步长取点≤360、末点保持实时 → 横轴时间跨度随记录时长自动扩展，老数据不再被截断丢弃（原来只回最近 360 点≈4.8min，之后旧曲线点被刷掉）；数据表另走新增的 recent 字段（最近 200 个原始点），不受降采样影响；④修数据表 P 列被裁：单元格 padding 10→5px（表 305px>容器 287px 裁掉尾 2 位，实际文本一直是 6 位补零）。验证：可见窗口截图（A/W 独立行、单列橙上青下、表格 6 位完整）+ DOM 读宽（table 275≤287）。?v=69。

- **2026-11-03（v70）**：右轴标签重复与间隔不均修复（用户问"为啥两个 0.004"）。根因：右轴标签按格线高度反算，值不是轴刻度步长的整数倍，而小数位按步长取——相邻格线的实际间隔比步长细时两个不同值舍入成同一标签。修复：①新 fmtPrec(v, step)：位数=ceil(-log10(相邻格线实际数值间隔))+1（上限 7），相邻标签至少差 1 位、永不重字；②标签固定位数不去尾零（与表格补零偏好一致），列内对齐。实测功率 0.0050/0.0033/0.0017/0.0000、电流 0.00040/0.00027/0.00013/0.00000，间隔均匀。?v=70。

- **2026-11-03（v70）**：右轴标签重复与间隔不均修复（用户问"为啥两个 0.004"）。根因：右轴标签按格线高度反算，值不是轴刻度步长的整数倍，而小数位按步长取——相邻格线的实际间隔比步长细时两个不同值舍入成同一标签。修复：①新 fmtPrec(v, step)：位数=ceil(-log10(相邻格线实际数值间隔))+1（上限 7），相邻标签至少差 1 位、永不重字；②标签固定位数不去尾零（与表格补零偏好一致），列内对齐。实测功率 0.0050/0.0033/0.0017/0.0000、电流 0.00040/0.00027/0.00013/0.00000，间隔均匀。?v=70。

- **2026-11-03（v71）**：右轴刻度改为整数间隔（用户拍板：格线对齐方案产生 0.00027 这类零散尾数，不如取整好看——"根据就近间隔取整数作为纵轴，比如 0.001 0.002"）。回到各自轴独立 nice 刻度（fitTicks 的 1/2/2.5/5x10n 步长）画在真实高度，同列左对齐（功率橙/电流青），两组标签相距 <11px 时功率让位防重叠。实测电流 0.00000~0.00040 步进 0.0001、功率 0.002/0.003。fmtPrec 保留备用。?v=71。

- **2026-11-03（v71）**：右轴刻度改为整数间隔（用户拍板：格线对齐方案产生 0.00027 这类零散尾数，不如取整好看——"根据就近间隔取整数作为纵轴，比如 0.001 0.002"）。回到各自轴独立 nice 刻度（fitTicks 的 1/2/2.5/5x10n 步长）画在真实高度，同列左对齐（功率橙/电流青），两组标签相距 <11px 时功率让位防重叠。实测电流 0.00000~0.00040 步进 0.0001、功率 0.002/0.003。fmtPrec 保留备用。?v=71。

- **2026-11-03（v72）**：修 v71 引入的两个问题。①右轴标签悬空无数值锚点→右缘画 4px 同色短刻度线（电流青/功率橙各在自己 y）；②CH2/CH3 功率标签全部消失→全 0 时电流/功率轴都回退同一备选量程，两组标签 y 完全重合，让位逻辑把功率全跳过——改为重叠时上下错开（功率 y-9/电流 y+9）而非单侧让位。实测三通道功率轴均显示。?v=72。

- **2026-11-03（v72）**：修 v71 引入的两个问题。①右轴标签悬空无数值锚点→右缘画 4px 同色短刻度线（电流青/功率橙各在自己 y）；②CH2/CH3 功率标签全部消失→全 0 时电流/功率轴都回退同一备选量程，两组标签 y 完全重合，让位逻辑把功率全跳过——改为重叠时上下错开（功率 y-9/电流 y+9）而非单侧让位。实测三通道功率轴均显示。?v=72。

- **2026-11-03（v73）**：实时读数位数统一（用户问 CH2 精度为何与 CH1/CH3 不同——CH2 是真 0，旧 fmtI/fmtP 对 0 只给 3 位、非零小值给 4~5 位）。fmtV/fmtI/fmtP 改为统一 toFixed(6) 补零：卡片大读数、游标读数框、总输出功率、负载读数全部与数据表/CSV 同为 6 位，任何通道任何位置位数恒一致。?v=73。

- **2026-11-03（v73）**：实时读数位数统一（用户问 CH2 精度为何与 CH1/CH3 不同——CH2 是真 0，旧 fmtI/fmtP 对 0 只给 3 位、非零小值给 4~5 位）。fmtV/fmtI/fmtP 改为统一 toFixed(6) 补零：卡片大读数、游标读数框、总输出功率、负载读数全部与数据表/CSV 同为 6 位，任何通道任何位置位数恒一致。?v=73。

- **2026-11-03（v74）**：统一格线系统（用户要求右轴数值按格线对齐、格线怼到整齐小数值上）。三轴共用 N 段格线（N=spanY/30，2~6），各轴量程=N×整数步长（1/2/2.5/5x10n，niceStep），电压/电流/功率刻度全部是整齐值且精确落在同一条格线上；同格线功率标签在上(-9)/电流在下(+9)，右缘同色短刻度线锚点保留。左轴电压也随之变整齐（如 0/5/10...）。实测 CH1 0~0.005W/0.00000~0.00050A、CH2 0.0~0.5W/0.0~1.0A、CH3 全部对齐。?v=74。

- **2026-11-03（v74）**：统一格线系统（用户要求右轴数值按格线对齐、格线怼到整齐小数值上）。三轴共用 N 段格线（N=spanY/30，2~6），各轴量程=N×整数步长（1/2/2.5/5x10n，niceStep），电压/电流/功率刻度全部是整齐值且精确落在同一条格线上；同格线功率标签在上(-9)/电流在下(+9)，右缘同色短刻度线锚点保留。左轴电压也随之变整齐（如 0/5/10...）。实测 CH1 0~0.005W/0.00000~0.00050A、CH2 0.0~0.5W/0.0~1.0A、CH3 全部对齐。?v=74。

- **2026-11-03（v75）**：轴刻度统一不补零（用户指出功率 0.005 没补 0 但电流 0.00050 补了）。fmt 小步长分支恢复去尾零（保留至少 3 位）：电流 0.0005/0.0004/...，与功率风格一致；仍与格线对齐。卡片/表格/CSV 的 6 位补零不变（fmtV/fmtI/fmtP 独立）。?v=75。

- **2026-11-03（v75）**：轴刻度统一不补零（用户指出功率 0.005 没补 0 但电流 0.00050 补了）。fmt 小步长分支恢复去尾零（保留至少 3 位）：电流 0.0005/0.0004/...，与功率风格一致；仍与格线对齐。卡片/表格/CSV 的 6 位补零不变（fmtV/fmtI/fmtP 独立）。?v=75。

- **2026-11-03（v76）**：①右缘短刻度线跟随各自标签行错开（功率橙杠在上/电流青杠在下）——统一格线系统下两组刻度都落在格线 y 上，原来两条杠完全重叠无法分辨颜色归属；②浏览器模式补上存储目录选择：后端新增 /api/fs/list（列盘符/子目录，模块级 list_dirs）与 /api/fs/mkdir（新建文件夹），前端新增 #dir-mask 目录浏览弹窗（路径栏+上一级+目录列表+新建文件夹+选择此目录），记录对话框的「选择目录」按钮始终显示：桌面版走 pywebview 系统对话框，浏览器模式走自制选择器；「选择目录」按钮也从文件名行挪到存储目录行。DOM 探针全流程验证（盘符→进目录→新建→回填 rec-dir）。?v=76。

- **2026-11-03（v76）**：①右缘短刻度线跟随各自标签行错开（功率橙杠在上/电流青杠在下）——统一格线系统下两组刻度都落在格线 y 上，原来两条杠完全重叠无法分辨颜色归属；②浏览器模式补上存储目录选择：后端新增 /api/fs/list（列盘符/子目录，模块级 list_dirs）与 /api/fs/mkdir（新建文件夹），前端新增 #dir-mask 目录浏览弹窗（路径栏+上一级+目录列表+新建文件夹+选择此目录），记录对话框的「选择目录」按钮始终显示：桌面版走 pywebview 系统对话框，浏览器模式走自制选择器；「选择目录」按钮也从文件名行挪到存储目录行。DOM 探针全流程验证（盘符→进目录→新建→回填 rec-dir）。?v=76。

- **2026-11-03（v77）**：右缘指示杠改回格线正位（用户反馈双杠分行后位置脱离虚线）。每条格线右端一根中性灰白短杠（非橙非青），正对格线 y；功率(上)/电流(下)数值围绕它对读。?v=77。

- **2026-11-03（v77）**：右缘指示杠改回格线正位（用户反馈双杠分行后位置脱离虚线）。每条格线右端一根中性灰白短杠（非橙非青），正对格线 y；功率(上)/电流(下)数值围绕它对读。?v=77。

- **2026-11-03（v78）**：修目录选择弹窗两个 UI 问题（用户反馈）。①弹窗被「开始记录」盖住——dir-mask 在 DOM 中排在 rec-mask 之前、同为 z-index:200，后者覆盖前者 → #dir-mask z-index 提到 220；②「选择目录」按钮文字溢出——tiny 按钮在 .row flex 里被压缩 → button.tiny 加 flex:0 0 auto + white-space:nowrap。另向用户说明：浏览器模式因安全模型无法调用系统原生目录对话框（拿不到本地完整路径），桌面版走 pywebview 原生对话框，浏览器模式只能用自制目录浏览弹窗。?v=78。

- **2026-11-03（v78）**：修目录选择弹窗两个 UI 问题（用户反馈）。①弹窗被「开始记录」盖住——dir-mask 在 DOM 中排在 rec-mask 之前、同为 z-index:200，后者覆盖前者 → #dir-mask z-index 提到 220；②「选择目录」按钮文字溢出——tiny 按钮在 .row flex 里被压缩 → button.tiny 加 flex:0 0 auto + white-space:nowrap。另向用户说明：浏览器模式因安全模型无法调用系统原生目录对话框（拿不到本地完整路径），桌面版走 pywebview 原生对话框，浏览器模式只能用自制目录浏览弹窗。?v=78。

- **2026-11-03（v78 打包）**：重新打包 dist/ITECH测试台.exe（PyInstaller onefile，13.2MB，内嵌 web v78 界面），含 v56~v78 全部更新（IT8510 老协议、真机精度链路、统一格线系统、目录选择器、按钮/弹窗修复）。启动冒烟通过（进程存活、窗口正常）。exe 不入库（.gitignore 排除 dist/）。

- **2026-11-03（v0.0.1 发布）**：首个 GitHub Release。新增 Inno Setup 脚本 setup.iss（AppVersion 0.0.1，安装 LabConsole.exe 到 Program Files，开始菜单/桌面快捷方式/卸载，随装 README/DEVLOG），编译 Output/LabConsole-Setup-v0.0.1.exe（15MB）。Release: https://github.com/li-wanxin/lab-console/releases/tag/v0.0.1 附件 LabConsole-Setup-v0.0.1.exe（安装包）+ LabConsole-Portable-v0.0.1.exe（便携=原 ITECH测试台.exe）。工具链：winget 装 Inno Setup 6（本机 %LOCALAPPDATA%\Programs）与 gh CLI；gh 走系统代理 127.0.0.1:7890（GitHub HTTPS 直连被墙，SSH 22 直连可用）；gh auth login --web 设备码授权登录 li-wanxin。中文文件名附件 gh 上传会改名，用英文副本名上传。

- **2026-11-03（v0.0.1 发布）**：首个 GitHub Release。新增 Inno Setup 脚本 setup.iss（AppVersion 0.0.1，安装 LabConsole.exe 到 Program Files，开始菜单/桌面快捷方式/卸载，随装 README/DEVLOG），编译 Output/LabConsole-Setup-v0.0.1.exe（15MB）。Release: https://github.com/li-wanxin/lab-console/releases/tag/v0.0.1 附件 LabConsole-Setup-v0.0.1.exe（安装包）+ LabConsole-Portable-v0.0.1.exe（便携=原 ITECH测试台.exe）。工具链：winget 装 Inno Setup 6（本机 %LOCALAPPDATA%\Programs）与 gh CLI；gh 走系统代理 127.0.0.1:7890（GitHub HTTPS 直连被墙，SSH 22 直连可用）；gh auth login --web 设备码授权登录 li-wanxin。中文文件名附件 gh 上传会改名，用英文副本名上传。

- **2026-11-03 晚（v79）**：**IT8511A+ 真机接入**（用户配了兼容 IT-E122 模块）。重要认知：IT8511A+ 后面板 DB9 是 **TTL 电平**口（官方 CAUTION：直插标准 RS-232 线可能损坏仪器），必须经 IT-E121/E122 通信模块连电脑；协议与 IT8510 老款同族（IT8500 26 字节帧），但**默认 9600bps**（IT8510 是 4800——这就是之前按型号连不上的根因，地址遍历 0~31 x 波特率扫描定位）。程序改动：新增 IT8511APlusLegacy(IT8510Legacy 子类，model/量程 150V/30A/150W 覆盖)，LOAD_DRIVERS[IT8511A+] 从 SCPI 类改指向 Legacy 子类（TTL 口不讲 SCPI）。真机验证：9600 连接成功，IDN=ITECH,IT8511A,SN:4747410185,FW:01.46。另：gh CLI 已设备码授权（走代理 127.0.0.1:7890），后续 Release 直接可用。

- **2026-11-03 晚（v79）**：**IT8511A+ 真机接入**（用户配了兼容 IT-E122 模块）。重要认知：IT8511A+ 后面板 DB9 是 **TTL 电平**口（官方 CAUTION：直插标准 RS-232 线可能损坏仪器），必须经 IT-E121/E122 通信模块连电脑；协议与 IT8510 老款同族（IT8500 26 字节帧），但**默认 9600bps**（IT8510 是 4800——这就是之前按型号连不上的根因，地址遍历 0~31 x 波特率扫描定位）。程序改动：新增 IT8511APlusLegacy(IT8510Legacy 子类，model/量程 150V/30A/150W 覆盖)，LOAD_DRIVERS[IT8511A+] 从 SCPI 类改指向 Legacy 子类（TTL 口不讲 SCPI）。真机验证：9600 连接成功，IDN=ITECH,IT8511A,SN:4747410185,FW:01.46。另：gh CLI 已设备码授权（走代理 127.0.0.1:7890），后续 Release 直接可用。


- **2026-11-03 深夜：IT8511A+ SCPI 实机验证（应雪验证，结论：不支持）**。用户提供《IT8500plus Programming Guide-CN - SCPI.pdf》要求再试 SCPI。实测（COM8=CH343 IT-E122，负载 TTL 单线半双工，RX 有 TX 回环，响应偶发 ~2/6）：\*IDN? 在 9600/4800/19200/38400 x {\n,\r,\r\n} x 多轮重试全部无响应；同链路帧协议 0x20 0x5F 读版本帧有响应（AA 00 12 90 00 01 5F 2A 0D，响应 cmd=0x12）。SYST:REM 前置也无效。手册无协议切换菜单说明；EEVblog 同机型用户证实 TTL 口只有私有帧协议。结论：该机（FW 01.46）串口仅支持 IT8500 帧协议，SCPI 手册适用于带原生 USB/RS232 的新机型（IT8513B+/IT8514+/IT8516C+ 等）或需升级固件。v79 Legacy 驱动路线正确，不改代码。探测脚本存于工作区根 scpi_probe*.py。
- **2026-11-04 凌晨（v80）**：四项调整。① **CP 改名 CW**：恒功率档全链路（前端按钮/MODE_META/maxFor 映射、后端 load_set 校验、_check_load_range、IT8510Legacy._MODE_CODE/_LEVEL_*、SimLoad、死代码 IT8511A SCPI 类）统一叫 CW（IT8500+ 面板官方叫法 Constant Wattage），帧协议命令码不变（CW=0x02、电平 0x2E/0x2F）。② **负载改设定先关输入**：load_set 在 state.on 为真时先 set_input(False) 并保持 OFF（与电源 v54 行为对齐），日志+toast 提示手动重开；模式切换与数值修改两条前端路径都覆盖。③ **IT8511A+ 波特率只留 9600**：LOAD_MODEL_SPECS.baud_rates=[9600]（真机实测其他速率无响应），前端 fillBaudSelect 自动跟随。④ **全精度显示**：后端删除所有测量/设定值 round（poll_once、_read_power_setpoints、power_set、load_set、sweep 两处），前端 fmtV/fmtI/fmtP 统一走 fmtFull（10 位有效数字去尾零），卡片实测值/状态标签/曲线游标/数据表/组合摘要全部生效；轴刻度 niceStep 系统不变。index.html v=80。模拟模式冒烟：CW 设定、ON 时改 level 自动 OFF、CP 拒绝，全部通过；截图 tools/shot_v80_load.png 验收。

- **2026-11-04 凌晨（v81）**：应用户反馈回退 v80 第④项的前端部分——显示格式恢复为**固定 6 位小数补零**（fmtV/fmtI/fmtP 恢复 toFixed(6)，删 fmtFull；卡片实测 3 位、数据表 6 位、摘要行 2/3 位，全同 v79 样式）。保留：CW 命名、改设定自动关输入、IT8511A+ 波特率仅 9600、**后端数据不 round（全精度落库/CSV）**——只动显示层。index.html v=81。已提交 338c48c 推送。教训：用户对"显示 0 而非 0.000"很敏感，全精度≠去补零，显示格式变更必须先问。

- **2026-11-04 凌晨（v0.0.2 发布）**：① 顶部标题旁新增**程序版本徽章**——app.py 新增 APP_VERSION="0.0.2" 常量并随 /api/status 下发 app_version 字段，前端 render() 渲染 #app-ver（样式 .app-ver 与徽章一致）。② setup.iss 升 0.0.2（MyAppVersion/VersionInfo*），PyInstaller 重打包 dist/ITECH测试台.exe（13.2MB，内嵌 v82 界面），ISCC 编译 Output/LabConsole-Setup-v0.0.2.exe（15MB）。③ GitHub Release v0.0.2：附件 LabConsole-Setup-v0.0.2.exe + LabConsole-Portable-v0.0.2.exe（便携版英文副本，中文文件名上传会被改名）。界面资源 v82。发布后注意：APP_VERSION 以后每次发版要同步改（与 setup.iss 一致）。

- **2026-11-05 上午（界面 v83，记录导出改版）**：**记录导出从 CSV 改为 Excel (.xlsm) + 导出选项对话框**。流程：结束记录 → 停止采样并挂起（recordings→pending_exports，快照新增 pending 列表）→ 前端弹 #export-mask 对话框勾选「测试概览」「U/I/W 曲线图」（默认都勾）→ POST /api/record/export{id,overview,chart} 生成 xlsm；取消可关窗，rec-bar 留"待导出"条目（导出 Excel/丢弃按钮，/api/record/discard）。xlsm 结构：[概览(可选,第一页)] + 数据 + [曲线图(可选,最后页)]；概览含仪器名/型号/IDN、记录对象、起止时间、点数、间隔、各数值列 min/max/avg；曲线为 openpyxl LineChart（数据源引用数据表，时间类别轴）。数据表时间列为 datetime（格式 yyyy-mm-dd hh:mm:ss.000），record_start 文件名强制 .xlsm，重名检查涵盖 pending。依赖 openpyxl>=3.1（requirements + PyInstaller --collect-all openpyxl，dist exe 已重打包 20.2MB）。验证：模拟端到端（负载单路/电源双输出）、无概览分支、读回 sheet 顺序与统计、对话框截图。IV 扫描导出仍为 CSV（未在本次范围）。APP_VERSION 仍为 0.0.2（未发版；下次发版记得同步）。

- **2026-11-05 上午（界面 v83，记录导出改版）**：**记录导出从 CSV 改为 Excel (.xlsm) + 导出选项对话框**。流程：结束记录 → 停止采样并挂起（recordings→pending_exports，快照新增 pending 列表）→ 前端弹 #export-mask 对话框勾选「测试概览」「U/I/W 曲线图」（默认都勾）→ POST /api/record/export{id,overview,chart} 生成 xlsm；取消可关窗，rec-bar 留"待导出"条目（导出 Excel/丢弃按钮，/api/record/discard）。xlsm 结构：[概览(可选,第一页)] + 数据 + [曲线图(可选,最后页)]；概览含仪器名/型号/IDN、记录对象、起止时间、点数、间隔、各数值列 min/max/avg；曲线为 openpyxl LineChart（数据源引用数据表，时间类别轴）。数据表时间列为 datetime（格式 yyyy-mm-dd hh:mm:ss.000），record_start 文件名强制 .xlsm，重名检查涵盖 pending。依赖 openpyxl>=3.1（requirements + PyInstaller --collect-all openpyxl，dist exe 已重打包 20.2MB）。验证：模拟端到端（负载单路/电源双输出）、无概览分支、读回 sheet 顺序与统计、对话框截图。IV 扫描导出仍为 CSV（未在本次范围）。APP_VERSION 仍为 0.0.2（未发版；下次发版记得同步）。

- **2026-11-05 上午（导出报错处理）**：用户真机导出报 "Error 13 Permission denied"。复现确认根因：**目标 .xlsm 文件被 Excel/WPS 独占占用**（Windows 打开 Excel 即锁文件），wb.save 写不进。数据安全设计验证：record_export 中 pending pop 在成功之后，失败不丢数据，可重试。改进：PermissionError 单独捕获，错误提示改为中文指引（"关闭 Excel 后在记录条上点「导出 Excel」重试；数据未丢失"）。dist 便携版重打包（运行中无法覆盖 → 打包到 dist_new 后成功替换，08:36 版 20.2MB）。复现脚本 repro_err13.py（工作区根，FileShare.None 独占锁模拟 Excel；注意 python os.open 句柄不锁文件，不能用来模拟）。

- **2026-11-05 上午（导出报错处理）**：用户真机导出报 "Error 13 Permission denied"。复现确认根因：**目标 .xlsm 文件被 Excel/WPS 独占占用**（Windows 打开 Excel 即锁文件），wb.save 写不进。数据安全设计验证：record_export 中 pending pop 在成功之后，失败不丢数据，可重试。改进：PermissionError 单独捕获，错误提示改为中文指引（"关闭 Excel 后在记录条上点「导出 Excel」重试；数据未丢失"）。dist 便携版重打包（运行中无法覆盖 → 打包到 dist_new 后成功替换，08:36 版 20.2MB）。复现脚本 repro_err13.py（工作区根，FileShare.None 独占锁模拟 Excel；注意 python os.open 句柄不锁文件，不能用来模拟）。

- **2026-11-05 上午（导出格式修复：xlsm→xlsx）**：用户真机导出的 .xlsm 用 Excel 打不开（"文件格式或扩展名无效"）。排查：文件 zip 结构完整、openpyxl 可读、sheet 齐全——坏在 **Excel 对 .xlsm 硬性要求内部携带 vbaProject.bin（VBA 宏项目）**，openpyxl 从零创建的工作簿没有宏项目，产出的 .xlsm 不合法（上次只验证了 zip 结构，教训）。修复：导出格式全面改 **.xlsx**（无宏要求，Excel 100% 兼容；三页结构/概览统计/图表全部不变），record_start 强制后缀 .xlsx（填 .xlsm 也自动转），前端默认名与文案同步。已验证 content type 为标准 xlsx main+xml、三页齐全。用户桌面已有的坏文件：直接把扩展名改成 .xlsx 即可打开（内容是好的）。dist exe 重打包（08:46 版 20.2MB）。若用户将来确需带宏的 .xlsm：方案是内置一个带空宏项目的 xlsm 模板 + load_workbook(keep_vba=True)，待用户确认再做。

- **2026-11-05 上午（导出格式修复：xlsm→xlsx）**：用户真机导出的 .xlsm 用 Excel 打不开（"文件格式或扩展名无效"）。排查：文件 zip 结构完整、openpyxl 可读、sheet 齐全——坏在 **Excel 对 .xlsm 硬性要求内部携带 vbaProject.bin（VBA 宏项目）**，openpyxl 从零创建的工作簿没有宏项目，产出的 .xlsm 不合法（上次只验证了 zip 结构，教训）。修复：导出格式全面改 **.xlsx**（无宏要求，Excel 100% 兼容；三页结构/概览统计/图表全部不变），record_start 强制后缀 .xlsx（填 .xlsm 也自动转），前端默认名与文案同步。已验证 content type 为标准 xlsx main+xml、三页齐全。用户桌面已有的坏文件：直接把扩展名改成 .xlsx 即可打开（内容是好的）。dist exe 重打包（08:46 版 20.2MB）。若用户将来确需带宏的 .xlsm：方案是内置一个带空宏项目的 xlsm 模板 + load_workbook(keep_vba=True)，待用户确认再做。

- **2026-11-05 上午（时间列宽修复）**：用户反馈导出 Excel 时间列太窄显示 ####（"yyyy-mm-dd hh:mm:ss.000" 共 23 字符，原宽 21 不够）。数据表 A 列宽 21→24，验证通过。dist exe 重打包（08:51 版）。

- **2026-11-05 上午（时间列宽修复）**：用户反馈导出 Excel 时间列太窄显示 ####（"yyyy-mm-dd hh:mm:ss.000" 共 23 字符，原宽 21 不够）。数据表 A 列宽 21→24，验证通过。dist exe 重打包（08:51 版）。

- **2026-11-05 上午（v0.0.3 发布：自动更新功能）**：**启动联网检查更新**。后端：Bench 启动 3s 后 daemon 线程查 GitHub API releases/latest（UA 必带，timeout 8s，失败静默），tag 三段数字比较判断 available，结果随 /api/status 的 update 字段下发（含 assets 列表）。POST /api/update/download：按 exe 名判断形态——LabConsole*（Inno 安装版）→ 下载 Setup 到 %TEMP% 并 os.startfile 启动安装向导覆盖安装；ITECH测试台.exe（便携版）→ 下载 Portable 到 %TEMP%，利用 Windows 允许改名运行中 exe 的特性三步就位替换（新包→stem_更新下载.exe，当前 exe→stem_旧版本.exe，新包改名回原名），失败回滚提示手动替换；开发模式只打开发布页。前端 #update-mask 弹窗（非强制：立即更新 / 查看看板 / 忽略此版本，忽略版本号存 localStorage，render 里 maybeShowUpdateDialog 防重弹）。真实验证：8799 服务正确查到 latest v0.0.2 与两个 asset，本地 0.0.3 > 0.0.2 判断不弹。APP_VERSION=0.0.3，setup.iss 同步，界面 v84，dist 便携版 20.2MB + Output 安装包 22MB 均已产出，发 Release v0.0.3。

- **2026-11-05 上午（v0.0.3 发布：自动更新功能）**：**启动联网检查更新**。后端：Bench 启动 3s 后 daemon 线程查 GitHub API releases/latest（UA 必带，timeout 8s，失败静默），tag 三段数字比较判断 available，结果随 /api/status 的 update 字段下发（含 assets 列表）。POST /api/update/download：按 exe 名判断形态——LabConsole*（Inno 安装版）→ 下载 Setup 到 %TEMP% 并 os.startfile 启动安装向导覆盖安装；ITECH测试台.exe（便携版）→ 下载 Portable 到 %TEMP%，利用 Windows 允许改名运行中 exe 的特性三步就位替换（新包→stem_更新下载.exe，当前 exe→stem_旧版本.exe，新包改名回原名），失败回滚提示手动替换；开发模式只打开发布页。前端 #update-mask 弹窗（非强制：立即更新 / 查看看板 / 忽略此版本，忽略版本号存 localStorage，render 里 maybeShowUpdateDialog 防重弹）。真实验证：8799 服务正确查到 latest v0.0.2 与两个 asset，本地 0.0.3 > 0.0.2 判断不弹。APP_VERSION=0.0.3，setup.iss 同步，界面 v84，dist 便携版 20.2MB + Output 安装包 22MB 均已产出，发 Release v0.0.3。

- **2026-11-07 上午（曲线图美化，应用户真机反馈）**：用户真机导出文件（负载 377 点）三大问题逐一排查修复：① **没曲线**——旧实现把 6 列全部丢进一个折线图，"工作模式"文本列混入导致 Excel 渲染异常；② **轴刻度/单位缺失**——openpyxl 默认 x_axis.axPos='l'（左侧！应为底部）、缺 tickLblPos 与 delete=False 显式设置，且类别轴 numRef 引用 datetime 列显示内部序列号而非时间；③ **只画 U/I/W**。新实现：「曲线图」页改为**三张独立图**（电压/V、电流/A、功率/W 各自 Y 轴标题带单位、x 轴时间、axPos/tickLblPos/delete 全部显式修正、单系列无图例），数据表尾部加灰色辅助列"时间(曲线用)"（字符串 hh:mm:ss）作类别源（datetime numRef 坑），电源多路时每图多系列（逐系列单独 add_data 兼容不连续列）。用用户真实文件（377 点）重导验证：3 图结构、引用列仅 B/C/D+G、轴属性全部正确，产出 桌面/负载1记录_20261107_085425_美化验证.xlsx 供用户 Excel 实机确认。已提交推送（界面未变版仍 v84）。

- **2026-11-07 上午（曲线图美化，应用户真机反馈）**：用户真机导出文件（负载 377 点）三大问题逐一排查修复：① **没曲线**——旧实现把 6 列全部丢进一个折线图，"工作模式"文本列混入导致 Excel 渲染异常；② **轴刻度/单位缺失**——openpyxl 默认 x_axis.axPos='l'（左侧！应为底部）、缺 tickLblPos 与 delete=False 显式设置，且类别轴 numRef 引用 datetime 列显示内部序列号而非时间；③ **只画 U/I/W**。新实现：「曲线图」页改为**三张独立图**（电压/V、电流/A、功率/W 各自 Y 轴标题带单位、x 轴时间、axPos/tickLblPos/delete 全部显式修正、单系列无图例），数据表尾部加灰色辅助列"时间(曲线用)"（字符串 hh:mm:ss）作类别源（datetime numRef 坑），电源多路时每图多系列（逐系列单独 add_data 兼容不连续列）。用用户真实文件（377 点）重导验证：3 图结构、引用列仅 B/C/D+G、轴属性全部正确，产出 桌面/负载1记录_20261107_085425_美化验证.xlsx 供用户 Excel 实机确认。已提交推送（界面未变版仍 v84）。

- **2026-11-07 上午（曲线图合并单图）**：应用户反馈"三张图颜色繁多、要合并成一张"。IT8511A+ 三量纲数值范围同为 0~150（V/A/W），共轴可读——「曲线图」页改回**单张图**：三条曲线固定三色（电压蓝 2E75B6 / 电流红 C00000 / 功率绿 548235，电源多路时扩展调色板循环），Y 轴标题"数值 (V / A / W)"，图例底部，单系列无图例，线宽 1.4pt。轴属性修正保持（axPos/tickLblPos/delete/时间文本辅助列）。用用户真实数据（377 点）重导验证：1 图 3 系列固定色、引用列 B/C/D+G，产出桌面 ..._单图三色.xlsx。dist exe 重打包（09:4x 版，含本轮全部图表修复）。

- **2026-11-07 上午（曲线图合并单图）**：应用户反馈"三张图颜色繁多、要合并成一张"。IT8511A+ 三量纲数值范围同为 0~150（V/A/W），共轴可读——「曲线图」页改回**单张图**：三条曲线固定三色（电压蓝 2E75B6 / 电流红 C00000 / 功率绿 548235，电源多路时扩展调色板循环），Y 轴标题"数值 (V / A / W)"，图例底部，单系列无图例，线宽 1.4pt。轴属性修正保持（axPos/tickLblPos/delete/时间文本辅助列）。用用户真实数据（377 点）重导验证：1 图 3 系列固定色、引用列 B/C/D+G，产出桌面 ..._单图三色.xlsx。dist exe 重打包（09:4x 版，含本轮全部图表修复）。

- **2026-11-07 上午（双 Y 轴曲线）**：应用户要求改左右双数轴。「曲线图」单图改为**双轴组**：主 lineChart 组（电压蓝 2E75B6 + 功率绿 548235）→ 左轴"电压 / V · 功率 / W"（crosses=autoZero，带网格线）；次 lineChart 组（电流红 C00000）→ 右轴"电流 / A"（axId=200、crosses=max、majorGridlines=None 防两套网格交叉）。两 lineChart 组共享 catAx（axId=10）。openpyxl 用 `主图 += 次图` 合并，次图只需 y_axis.axId=200 + crosses=max。XML 核验：2 组/2 valAx/1 catAx/axId 10+100+200/三色固定/引用列 B/C/D+G，全部正确。产出桌面 ..._双轴.xlsx 供用户确认。dist exe 重打包（09:5x 版）。

- **2026-11-07 上午（双 Y 轴曲线）**：应用户要求改左右双数轴。「曲线图」单图改为**双轴组**：主 lineChart 组（电压蓝 2E75B6 + 功率绿 548235）→ 左轴"电压 / V · 功率 / W"（crosses=autoZero，带网格线）；次 lineChart 组（电流红 C00000）→ 右轴"电流 / A"（axId=200、crosses=max、majorGridlines=None 防两套网格交叉）。两 lineChart 组共享 catAx（axId=10）。openpyxl 用 `主图 += 次图` 合并，次图只需 y_axis.axId=200 + crosses=max。XML 核验：2 组/2 valAx/1 catAx/axId 10+100+200/三色固定/引用列 B/C/D+G，全部正确。产出桌面 ..._双轴.xlsx 供用户确认。dist exe 重打包（09:5x 版）。

- **2026-11-07 上午（轴标题重叠美化）**：用户截图反馈轴标题与轴数字/刻度重叠。原因：左轴长中文标题"电压 / V · 功率 / W"竖排超高挤压绘图区，x 轴标题"时间"与底部图例/时间刻度三方挤压。修复：轴标题只留短单位（左"V / W"、右"A"），删除 x 轴标题"时间"（时间刻度自明）；完整量纲中文名在图例系列名（电压_V/功率_W/电流_A）里保留。XML 核验图表文字仅剩 [标题, V/W, A]。dist exe 重打包（10:0x 版）。

- **2026-11-07 上午（轴标题重叠美化）**：用户截图反馈轴标题与轴数字/刻度重叠。原因：左轴长中文标题"电压 / V · 功率 / W"竖排超高挤压绘图区，x 轴标题"时间"与底部图例/时间刻度三方挤压。修复：轴标题只留短单位（左"V / W"、右"A"），删除 x 轴标题"时间"（时间刻度自明）；完整量纲中文名在图例系列名（电压_V/功率_W/电流_A）里保留。XML 核验图表文字仅剩 [标题, V/W, A]。dist exe 重打包（10:0x 版）。

- **2026-11-07 上午（轴标注零重叠方案）**：用户二次截图反馈仍重叠。根因确认：① x 轴 tickLblPos 用了 "low"——该值把标签放绘图区内侧低端，与底部图例直接叠字（主因）；② y 轴标题竖排无论长短都紧贴轴数字（WPS/Excel 渲染不给 openpyxl 无 layout 标题让位）。终版方案：**取消全部轴标题**，单位写进刻度数字格式（左轴 0.000" V/W"、右轴 0.000" A"——单位贴在每个刻度数字旁）；中文量纲字样保留在图例（电压_V/功率_W/电流_A）；x 轴 tickLblPos 改 nextTo（外侧标准位），三轴 majorTickMark=out 显示刻度短线。XML 核验：文字元素仅剩图表标题一个、formatCode 两条、tickLblPos 全 nextTo。用户要求"功率什么的字样保留"由图例满足。dist exe 重打包（10:2x 版）。

- **2026-11-07 上午（轴标注零重叠方案）**：用户二次截图反馈仍重叠。根因确认：① x 轴 tickLblPos 用了 "low"——该值把标签放绘图区内侧低端，与底部图例直接叠字（主因）；② y 轴标题竖排无论长短都紧贴轴数字（WPS/Excel 渲染不给 openpyxl 无 layout 标题让位）。终版方案：**取消全部轴标题**，单位写进刻度数字格式（左轴 0.000" V/W"、右轴 0.000" A"——单位贴在每个刻度数字旁）；中文量纲字样保留在图例（电压_V/功率_W/电流_A）；x 轴 tickLblPos 改 nextTo（外侧标准位），三轴 majorTickMark=out 显示刻度短线。XML 核验：文字元素仅剩图表标题一个、formatCode 两条、tickLblPos 全 nextTo。用户要求"功率什么的字样保留"由图例满足。dist exe 重打包（10:2x 版）。

- **2026-11-07 上午（图表 ManualLayout 显式分区）**：用户三次截图仍重叠且不认可"单位写进数值"，提出直接调整画布布局。终版：**显式 ManualLayout 分区**——绘图区 inner(0.12, 0.14, 78%×62%)、图例固定底部(0.12, 0.90, 78%×8%)，时间标签自然落在两者之间；左右各留 12% 宽度给轴标题与数字。y 轴标题恢复中文带单位（左"电压·功率 (V·W)"、右"电流 (A)"），刻度数字还原纯 0.000（去掉单位后缀）。XML 核验：manualLayout×2、文字三处（图标题+两轴标题）、图例 pos=b。产出桌面 负载1记录_20261107_双轴美化版.xlsx（旧 _双轴.xlsx 被 Excel 锁定无法覆盖）。dist exe 重打包（10:3x 版）。要点：WPS/Excel 对 openpyxl 无布局图表不自动让位，轴/图例/绘图区位置必须 ManualLayout 显式声明才不叠。

- **2026-11-07 上午（图表 ManualLayout 显式分区）**：用户三次截图仍重叠且不认可"单位写进数值"，提出直接调整画布布局。终版：**显式 ManualLayout 分区**——绘图区 inner(0.12, 0.14, 78%×62%)、图例固定底部(0.12, 0.90, 78%×8%)，时间标签自然落在两者之间；左右各留 12% 宽度给轴标题与数字。y 轴标题恢复中文带单位（左"电压·功率 (V·W)"、右"电流 (A)"），刻度数字还原纯 0.000（去掉单位后缀）。XML 核验：manualLayout×2、文字三处（图标题+两轴标题）、图例 pos=b。产出桌面 负载1记录_20261107_双轴美化版.xlsx（旧 _双轴.xlsx 被 Excel 锁定无法覆盖）。dist exe 重打包（10:3x 版）。要点：WPS/Excel 对 openpyxl 无布局图表不自动让位，轴/图例/绘图区位置必须 ManualLayout 显式声明才不叠。

- **2026-11-07 上午（电源图表 + 多路分图）**：用户反馈"电源导出的图没修复"——根因：他运行的**安装版 v0.0.3 是 11-05 打包**，不含 11-07 的全部图表美化（便携版 exe 是新的、安装包是旧的）。已重编译 Output/LabConsole-Setup-v0.0.3.exe（覆盖为最新代码）。功能改进：图表段重构为 `_build_dual_chart(title, prefix)` 通用函数——**电源多路记录时每个逻辑输出单独一张双轴图**（CH1 图只引用 CH1 的 U/I/W 列，CH2 图只引用 CH2 的，前缀匹配防串图），负载仍为一张总图；每图独立 ManualLayout 分区 + 双轴 + 固定三色。模拟电源双路导出验证：2 图、各 3 系列、引用列正确分离、布局齐全。dist exe 重打包（10:4x 版）。

- **2026-11-07 上午（电源图表 + 多路分图）**：用户反馈"电源导出的图没修复"——根因：他运行的**安装版 v0.0.3 是 11-05 打包**，不含 11-07 的全部图表美化（便携版 exe 是新的、安装包是旧的）。已重编译 Output/LabConsole-Setup-v0.0.3.exe（覆盖为最新代码）。功能改进：图表段重构为 `_build_dual_chart(title, prefix)` 通用函数——**电源多路记录时每个逻辑输出单独一张双轴图**（CH1 图只引用 CH1 的 U/I/W 列，CH2 图只引用 CH2 的，前缀匹配防串图），负载仍为一张总图；每图独立 ManualLayout 分区 + 双轴 + 固定三色。模拟电源双路导出验证：2 图、各 3 系列、引用列正确分离、布局齐全。dist exe 重打包（10:4x 版）。

- **2026-11-07 上午（手动检查更新入口，界面 v85）**：应用户要求增加随时可触发的版本检查。后端新增 POST /api/update/check（Bench.update_check：同步调 _check_update_once 后返回最新 update_info，请求线程内执行、8s 超时）。前端：顶栏版本徽章 #app-ver 变为可点击入口（hover 高亮 --accent、title"程序版本（点击检查更新）"），点击→徽章显示"检测中…"（manualCheckBusy 防重入、render 加守卫防 tick 覆盖）→ 结果反馈：有新版弹更新对话框（maybeShowUpdateDialog 加 force 参数，手动检查无视"忽略此版本"记录）、无新版 toast"当前已是最新版本 vX（GitHub 最新 vY）"、网络失败 toast 报错。真实验证：/api/update/check 查到 latest=0.0.3 available=False assets 两项；截图确认 toast 与徽章恢复。dist exe 重打包。

- **2026-11-07 上午（更新检查 403 限流修复）**：用户手动检查更新报 "HTTP Error 403: rate limit exceeded"。根因：GitHub 匿名 API 每 IP 每小时仅 60 次（共享出口网络/反复点检极易耗尽）。修复 _check_update_once：① **ETag 条件请求**——首次成功记住响应 ETag，之后带 If-None-Match，GitHub 对 304 响应**不计数**，检查基本不再消耗配额（官方特性）；② **403/429 分支**——中文提示限流原因+发布页直链，且**保留上次成功结果**（latest/available 不丢，error 字段仅作提示）；③ 304 时清掉历史 error 并刷新 checked_at。单测验证：200→ETag→304 缓存路径 latest 保留；mock 403 → 友好提示+结果保留。dist exe 重打包。

- **2026-11-07 上午（403 限流彻底修复：atom 降级 + 磁盘缓存，界面 v86）**：用户重启后手动检查仍 403——暴露上版两个漏洞：ETag 仅存内存（重启即丢，首查必全新请求），且用户网络走共享出口（系统代理），60 次/h 配额被共用。修复：① **ETag/上次结果持久化** %APPDATA%/LabConsole/update_cache.json，启动即恢复，重启后首查即 304 零消耗；② **releases.atom 降级通道**——API 403/429 时自动改走 github.com/.../releases.atom（订阅源不计 API 配额），解析最新 tag，assets 为空时 update_download 打开发布页引导手动下载（mode=manual，不再报错）；③ **顺手修掉隐藏 bug：app.py 缺 import os**（update_download 用 os.environ/os.startfile，真点"立即更新"会 NameError——从未被触发过）。前端 manualCheckUpdate 反馈优先级改为 available 优先于 error（atom 降级成功且有新版时正常弹窗）。单测：mock 403→atom 解析 tag v9.9.9 available=True、缓存保存/恢复 roundtrip；真机两次 check 成功+缓存落盘。dist exe 重打包（11:2x 版）。

- **2026-11-07 上午（v0.0.4 发布）**：APP_VERSION/setup.iss 升 0.0.4，PyInstaller 便携版（20.2MB）+ ISCC 安装包（22MB）重编译，Release v0.0.4 发布。本版相对 v0.0.3 累积：记录导出 Excel 三页结构（概览/数据/曲线图）、图表多轮美化（双 Y 轴、ManualLayout 分区、固定三色、电源多路每路一图）、时间列宽、403 限流三层修复（ETag 条件请求 + 磁盘持久化 + releases.atom 降级）、手动检查更新入口（版本徽章点击）、import os 缺失修复。注意：手动检查更新时目标 exe 需关闭才能替换（Windows 占用限制）。

- **2026-11-07 中午（新应用图标，提交 63a5f12）**：应用户要求换"电子仪器感"图标。tools/gen_icon_previews.py 用 Pillow 纯代码绘制 4 个候选（A 示波器 / B 数字面板 / C 表盘 / D 波形徽标，256px 实渲染预览供用户挑选），用户选 A。tools/make_app_icon.py 按同一逻辑 4x 超采样渲染 1024px → LANCZOS 出 7 尺寸 app.ico（256/128/64/48/32/24/16），同步生成 web/favicon.png 并在 index.html 加 <link rel="icon">。exe 图标经 PE .rsrc 校验（RT_ICON 存在）；便携版+安装包重打包，Release v0.0.4 附件已 --clobber 同步。旧图标备份 app_old.ico.bak。注意：桌面图标缓存可能需重启资源管理器才刷新显示。

- **2026-11-07 下午（品牌更名 Lab Console）**：应用户要求，界面与打包元数据全面去掉"ITECH 测试台"称呼。改动：web/index.html（<title>、h1、logo 徽标 IT→LC）、desktop.py（pywebview 窗口标题 APP_TITLE 与文件头注释）、setup.iss（MyAppNameZh→"实验室仪器控制台"）、打包.bat/启动.bat 窗口标题、app.js/style.css 文件头注释。**exe 文件名保持不变**（dist/ITECH测试台.exe 与安装后的 LabConsole.exe）——更新逻辑按 exe 名区分安装版/便携版（startswith("labconsole")），改名会破坏 /api/update/download 分流。截图验收顶栏 LC + Lab Console + v0.0.4 正常。exe/安装包重打包，Release v0.0.4 附件同步覆盖（13:05 版）。

- **2026-11-07 下午（去型号化，应用户反馈）**：窗口标题（desktop.py APP_TITLE→"Lab Console"）与网页 <title>/副标题（index.html→"实验室仪器控制台"）不再携带 IT6302/IT8511A+ 型号字样——后期支持更多型号时无需改品牌区。仪器型号仍显示在设备卡片（IT6302/IT8511A+ 徽标）与面板标题处，属动态信息。exe/安装包重打包（13:09 版），Release v0.0.4 附件已覆盖。

- **2026-11-07 下午（架构改造：多仪器扩展 + Mac 移植准备）**：复查后四项结构性改动（**不改版本号/不动 Release**，纯内部重构，行为完全兼容，模拟端到端回归通过）：① **sysenv.py**——跨平台差异层（app_data_dir 三平台/open_external/list_roots/documents_dir），os.startfile、%APPDATA%、盘符枚举全部收编，Mac 移植只改此文件；② **instruments.py 统一注册表**——原 4 张分散表（LOAD_MODEL_SPECS/LOAD_DRIVERS/POWER_MODEL_SPECS/MODEL_CATALOG）合并为单一 `MODELS[role][model]`（driver/sim/label/channels/baud/ranges），派生视图保留兼容；驱动统一 `open(port,baud)` 构造入口（ScpiTransportMixin/LegacyTransportMixin），Bench.connect 消灭 LEGACY_SERIAL 分支——**新增型号=注册表加一个条目**；③ **recording.py**——xlsx 导出（列定义/统计/双轴图表/经验注释）整体拆出（app.py 69KB→57KB），rec_columns 支持新角色加分支；④ **前端 ROLE_PANELS 注册表**——面板 html/render/curves 三件套按角色注册，分发逻辑不再 if/else。新增 ARCHITECTURE.md（扩展指南）与 PORTING.md（Mac 移植清单）+ build.sh（macOS/Linux 构建，--onedir .app 形态）。回归：注册表/统一构造/模拟联动/负载记录导出三页/电源双路分图全部 PASS，UI 截图无异常。坑：MODELS 引用后置定义的模拟器类，注册表须置于文件末尾。

- **2026-11-07 下午（便携版更名 LabConsole-Portable.exe）**：应用户要求去掉旧命名。便携版 dist/LabConsole-Portable.exe（原 ITECH测试台.exe，旧文件已删）；安装后仍为 LabConsole.exe。**更新分流逻辑同步重写**：原按 exe 名前缀 startswith("labconsole") 判安装版——便携版更名后必误判；改为「exe 同目录存在 Inno 卸载器文件 (unins*) 优先」+「exe 恰叫 LabConsole.exe」兜底，旧命名拷贝/任意改名拷贝均不误判（逻辑自检 5 例 PASS）。同步更新 setup.iss 源路径、打包.bat、README、desktop.py 注释。exe 图标资源校验正常。**注意：已安装的旧版程序（v0.0.4 安装版）内部仍是旧判定，但旧判定对 LabConsole.exe 同样判安装版，行为无回归**。Release 附件未动（用户新规则）。PyInstaller spec 文件 ITECH测试台.spec 已过时（构建命令以 打包.bat/build 指令为准）。

- **2026-11-07 下午（真机连接崩溃修复）**：用户真机连负载报 "LegacyTransportMixin() takes no arguments"。根因：重构时把 @classmethod 从 mixin 类"取下"再挂到驱动类（IT8510Legacy.open = LegacyTransportMixin.open），取下的 classmethod **仍绑定在 mixin 类上**，调用时 cls=mixin → 试图实例化 mixin → TypeError。模拟模式测不到该路径（走 entry["sim"]），真机一接即炸——**回归盲区**。修复：废弃 mixin 方案，open 类方法直接写在各驱动类内（IT6302/IT8511A/IT8510Legacy，APlus 继承），并留注释警示。无硬件验证法：① open.__self__ 断言绑定到驱动类本身；② 用不存在的端口调 open，应得 InstrumentError("打开串口…失败") 而非 TypeError——三型号全过。教训：**新增构造路径必须有不依赖硬件的冒烟（坏端口法）**，已可复用。便携版 14:37 重打包（用户关闭程序后成功替换），安装包 14:36 重编（含修复版 exe）。

- **2026-11-07 傍晚（安装器图标补齐）**：用户反馈"安装后的软件图标没变"。排查：dist 便携版 exe 的 RT_ICON 资源确认为新示波器图标（多尺寸资源齐全）；setup.iss 缺 **SetupIconFile** —— Setup 安装器 exe 本身一直是 Inno 默认图标。已补 SetupIconFile=app.ico 并重编安装包。若用户指的是已安装程序的快捷方式图标：exe 内图标已是新的，属 **Windows 图标缓存**未刷新（刷新法：删除旧快捷方式重发 / ie4uinit -show / 重启 explorer）。安装位置未在常见路径找到（用户自定义目录）。

- **2026-11-07 晚（v0.0.5 发布）**：APP_VERSION/setup.iss → 0.0.5；LabConsole-Portable.exe（20.2MB，新图标）+ LabConsole-Setup-v0.0.5.exe（22MB，SetupIconFile 生效）重编译；tag v0.0.5 推送并发布 Release。本版相对 v0.0.4：全新示波器风格应用图标（含 web favicon）、品牌更名 Lab Console（标题/副标题去型号化）、安装器自带应用图标、架构改造（MODELS 统一注册表/sysenv 跨平台层/recording 模块/ROLE_PANELS，新增 ARCHITECTURE.md/PORTING.md/build.sh）、便携版更名 LabConsole-Portable.exe + 更新形态判定改用 Inno 卸载器标记、修复真机连接回归（driver open 类方法绑定）。删除过时 ITECH测试台.spec。

## 六、当前状态（v80）

- dev 分支已推送远程（最新 0683d30）。本地目录 `D:/easyCode/lab-console`（原 itech-bench，仓库直接克隆到新目录）。
- 另有一份工作副本 `C:/Users/liwanxin/WorkBuddy/2026-10-28-22-40-24/itech-bench`（WorkBuddy 工作区，已同步 v64 修复；D:/easyCode 不在本机，两处改动需经 GitHub 同步）。
- 设备清单：电源1（IT6302，未连接）+ 负载1（IT8510 型号）。服务重启会重置清单，真机重连即可（2026-11-02 深夜曾代连 COM8@9600 并验证回读精度，连接后先关断生效）。服务重启会重置清单，真机重连即可（2026-11-02 深夜曾代连 COM8@9600 并验证回读精度，连接后先关断生效）。**IT8510 真机已验证**（COM19@4800，自检 PASS、CC 设定回读、输入开关均正常）；服务重启后设备清单重置，重连即可（波特率下拉现在只给 4800，选不错）。
- 波特率下拉已按型号限制（v57~v63）：IT8510 仅 4800；IT8511A+/IT6302 无 115200。
- IT6302 电源侧真机仍未验证；`dist/` exe 是旧界面，未重新打包。

## 七、待办 / 未决

1. **CSV 加列待用户定**：候选=设定值（vset/iset）、输出开关状态、负载工作模式。
2. **驱动提速待用户确认**：改用 `MEAS:VOLT? ALL`/`MEAS:CURR? ALL`，每轮 6 条命令减为 2 条（仅适用 SCPI 机型；IT8510 老协议单帧 0x5F 已一次回 V/I/P，无需改）。
3. **真机验证**：~~IT8510 负载~~（2026-11-02 已通）；**IT6302 电源侧仍未接过真机**，接上后先跑"通信自检"。
4. **重新打包 exe**（当前 dist 是旧版）。
5. ~~本地目录改名 `lab-console`~~（已完成：仓库直接克隆到 D:/easyCode/lab-console）。
6. 记录数据目前存内存（~4.4h），长期记录需导出；是否落盘实时写待定。
7. 远程仓库默认分支建议在 GitHub 上切为 dev。
8. IT8510 老协议设定值回读未做（set 后不回查 level）；CR 档 4000Ω 上限、CP 档实测未覆盖，待用户实际使用时确认。
9. 波特率下拉 fallback：`fillBaudSelect()` 在 model_specs 缺失时回退 [4800,9600,19200,38400]（老版本后端兼容），正常路径走型号注册表。

## 八、协作偏好（来自用户反馈）

- **视觉验收优先于数值指标**：改完 UI 必须实际截图确认，用户对可见瑕疵零容忍，习惯用截图标注问题区域反馈，回复时描述要能落到具体位置。
- 中文沟通；用户会口述需求（口语化），实现前先复述关键语义（尤其状态机类需求）以免理解偏差。
- 界面改动后必须递增 `?v=N` 并用探针/截图双重验证后再交付。

## 示波器接入 (2026-11-25, v0.0.9 待发布)

**硬件**: Keysight DSOX1102G (VID 0x2A8D / PID 0x1797, SN CN57136249)。
1000X 系列**只有 USB 设备口 (USBTMC), 没有网口** —— 数据手册确认 LAN 是 1200X/3000T 才有。

**驱动前提**: Windows 不带 USBTMC 驱动, 必须用 Zadig 把设备接口绑定 WinUSB (一次性)。
绑 WinUSB 与 Keysight IO Libraries 互斥 (本机 IO 库为残留空壳, 无损失)。

**实现**:
- `instruments.py` 新增 `UsbTmcTransport` (自研 USBTMC 1.0, 不依赖 python-usbtmc) +
  `DSOX1102G` 驱动 + `SimScope`; `MODELS["scope"]` 注册 `transport: usbtmc`。
- `app.py`: Dev/Bench 增加 scope 分支 (采样/快照/`_poll_scope`/`scope_action`),
  默认清单加一台示波器; `/api/scope/action` 支持 run/stop/single/auto/ch1/ch2。
- 前端 `ROLE_PANELS.scope`: 通道读数卡 (Vpp/Vavg/Hz) + Canvas 实时波形 + RUN/STOP/Auto,
  USB 设备自动隐藏串口/波特率/关断输出等串口专属控件。

**实测踩坑 (务必保留)**:
1. USBTMC 写头 TransferSize 必须是**不含 4 字节对齐填充**的实际长度, 否则设备把 `\0` 当命令;
2. REQUEST_DEV_DEP_MSG_IN 的 TransferSize 用 1MB → 设备返回 0 长度空响应; 64KB 正常;
3. BYTE 波形解码必须是 `(原始值 - yreference) * yincrement + yorigin`, 漏 yreference 会整体偏移约 9.5V;
4. 上一会话未读的大响应 (如截图) 会污染下一次 `*IDN?` → 连接时 `*CLS` + 冲洗 + 校验重试;
5. 降采样按桶取 min/max 包络, 简单抽点会让噪声产生混叠假毛刺;
6. 单帧波形约 200–400ms, 每项自动测量约 200ms (设备内部耗时), 实测刷新 1–2 Hz。

## 示波器刷新提速 + 栅格重做 (2026-11-26)

**实测的仪器特性 (决定上限)**:
- 设置类查询 (:TIMebase:SCALe? / :CHANnel1:SCALe? …) 只需 **1–2ms** —— 可以每帧都问。
- `:WAVeform:DATA?` 固定 **215ms**，与点数无关 (500/1000/2000 点都一样)：
  设备在等一次新采集。STOP 状态下同样查询只需 11ms，佐证是"等采集"而非传输。
- 逐条 `:MEASure:VPP?` 每次 210ms (等采集)；一条消息里塞多条不省时间。
- **`:MEASure:RESults?` 一次返回全部已启用测量只要 75ms** —— 提速关键。
- 1000X 同时最多 4 个测量项 (第 5 项会把最早的一项挤掉)，所以启用
  Pk-Pk(1)/Frequency(1)/Pk-Pk(2)/Frequency(2)；Vavg 由本帧波形求均值。

**改动**:
- app.py: 示波器独立采集线程 (`_scope_loop`)，脱离 0.8s 电源/负载轮询节拍；
  每帧只抓一路 (`_scope_poll` 通道轮转)，测量每 1.2s 用 RESults? 一次拿回；
  `Dev.io` 新增 I/O 串行锁 (采集线程 / 界面操作共用同一条 USB 链路)；
  通道开关改为以仪器 `:CHANnelN:DISPlay?` 为准，前面板改动能同步。
- web/app.js: 状态轮询自适应 —— 看运行中的示波器时 100ms 一次，其它 700ms
  (原来固定 700ms，等于把界面刷新锁在 1.4 帧/秒)。
- 栅格重做: 10 列 × 8 行、屏幕比例 5:3 (真机 800×480)、每格 5 等分点阵次网格、
  双通道各自独立的纵轴刻度 (左 CH1 / 右 CH2)、HUD 显示 v/div 与帧率、
  底部信息条 (RUN/STOP、时基、触发电平、点数)。
- 新增"自适应"开关: 默认按 0.5%–99.5% 分位把波形铺满 8 格；关闭则严格按
  仪器档位显示 (与真机屏幕一致)。适配值在 HUD 中用 `*` 标记。
- 9.9E+37 (仪器表示"测不出该项") 一律置 0，界面显示 "—"。

**效果**: 双通道 3.2 帧/秒、单通道 3.7 帧/秒 (原来约 0.4 帧/秒)。
上限来自仪器每次取数要等一次新采集，仪器自身屏幕是内部直连，不走这条通路。

## 按官方编程指南修正波形取数 (2026-11-27)

资料来源: Keysight《Programmer's Guide for InfiniiVision 1000 X-Series
Oscilloscopes》9018-07554（934 页，已存工作区 docs/guide.pdf）。

**关键条款**:
- 点数模式命令是 `:WAVeform:POINts:MODE {NORMal|MAXimum|RAW}`，
  不是 `:WAVeform:MODE`（之前写错，静默无效，一直只能拿 1953 点）。
- NORMal = 测量记录（屏幕表示，约 2000 点）；MAXimum = 两者取大；
  RAW = 原始采集记录，**只有停采时可用**。
- MAXimum/RAW 最多回读 10 万点；NORMal 只允许 100/250/500/1000 或最大。
- `:MEASure:RESults?` 最多 4 个连续测量，逗号分隔（固件 01.20 还带名称/通道）。
- BYTE 数据里 0x00=空点(未采集到)、0x01=削底、0xFF=削顶。
- 1000X 分段存储需 SGM 许可证；本机 `:ACQuire:MODE?` 返回 RTIM，无分段。

**实测**: 运行中 POINts:MODE MAXimum + POINts 100000 → 实际 62500 点
(32ns/点 = 31.2 MSa/s)，单帧 200ms、快档 4.4 帧/秒；停采后 100000 点
(20ns/点 = 50 MSa/s)，读 10 万点仅 0.11s。回读采样率因此从 0.98 提到 31.2 MSa/s。

## 坐标轴与示波器面板对齐 (2026-11-27)

**现象**: 界面上波形铺满屏幕，示波器面板上却是一条贴着 0V 的细线。原因是
「自适应」默认开启：它按帧内幅度重算 v/div（0.28Vpp 被放大成 0.04V/div），
纵轴刻度因此和仪器的 1V/div 对不上。

**规则**: 默认严格跟随仪器 —— 纵轴直接用 `:CHANnel<n>:SCALe?` / `:OFFSet?`，
横轴用 `:TIMebase:SCALe?` 与 `:WAVeform:PREamble?` 的 xorigin/xincrement
（记录正好覆盖 ±5 格，与面板同宽）。「自适应」改为显式放大，仅影响本机显示。

**改动**:
- web/app.js: `S.scopeFit` 默认 false（`=== true` 才适配）；读不到仪器档位时兜底自适应；
- 纵轴标签由每 2 格改为每格（格高 < 24px 时退回 2 格），数值即该网格线电压；
- 横轴标签改为每格都标（格宽 < 46px 时隔格），中心 0s 高亮，顶部加触发点 T 标记；
- 0V 三角色标移入绘图区内侧并在波形之后绘制，避免压字/被波形盖住；
- HUD 增加「占几格」提示（如 `CH1 1.00V/div · 0.3格`），解释跟随仪器时线为什么平。

## 通道配色跟随示波器 (2026-11-27)

Keysight 1000X 出厂配色是 CH1 黄、CH2 绿（之前界面用蓝/橙）。改为同一套：

- web/app.js: `SCOPE_CH_COLORS` 分深/浅两套（深底 `#ffd60a` / `#3ddc5b`，
  浅底换同色系深版 `#a88000` / `#127a3a`，白底上仍可读），`applyScopeChColors()`
  在 `applyTheme()` 与每帧 `drawScope()` 开头各调一次；
- 通道卡片小圆点改用 CSS 类 `i[data-ch="n"]`，切换主题自动跟着变（不再写死内联色）；
- 波形、左右纵轴刻度、0V 色标、触发电平虚线都读 `SCOPE_CH[ch].color`，一处改动全局生效。

## 电源未连接时预置参数会在连接后丢失 (2026-12-20)

**现象**: 稳压源未连接时先把 电压/限流 设好，再点连接，设定值变回仪器默认。
**原因**: `power_set` 在 `driver is None` 时直接报「电源未连接」；连上后
`_read_power_setpoints` 用仪器读回的 `VOLT?/CURR?` 覆盖 `vset/iset`。

**改法**:
- app.py: `Dev.pending` 记录未连接时的预置 `{ch: {v, i}}`；`power_set` 未连接时
  按驱动类 `MAX_V/MAX_I` 校验后只更新 `vset/iset` 并入 `pending`（不报错）；
  `connect` 里 `_read_power_setpoints` 之后调用 `_apply_power_presets`，
  把预置写进仪器并清掉 pending，未预置的通道仍取仪器读回值；safe_start 最后关输出。
  `power_set` 已连接时同样清 pending。
- web/app.js: 未连接时的设定提示改为「已预置 …（连接后自动写入仪器）」。
- tools/test_power_preset.py: 模拟模式回归（超量程拒绝 / 只改电压保留限流 /
  连接后写入仪器且 CH2 保留读回值 / 断开后重设重连）。

**验证**: 单测 ALL OK；另起 8799 实例走 HTTP: 断连时 set CH1 5V/1A、CH2 3.3V →
sim 连接后状态仍为 5V/1A、3.3V/0.1A。

## 限流加滑动条 (2026-12-20)

**需求**: 限流输入框聚焦时在下方弹出滑动条，可拖动并吸附到 0.1A 一档；手输照旧。

**改动**:
- web/app.js `cardHtml`: 限流列包成 `.i-field`，下方挂 `.i-slider`（`<input type=range
  data-irange min=0.1 max=o.maxI step=0.1>` + 刻度行 0.1A / 吸附 0.1A / maxI）。
  组合卡 maxI 取自 COMBO_LIMITS，3 路卡 CH3 仍是 3A。
- `renderPowerPanel`: 滑动条回位 `Math.round(iset*10)/10`（手输 0.25 之类按 0.1 吸附
  显示）；数字框与滑动条在聚焦/拖动期间不被轮询回写，避免拖动时“顶回去”。
- 新增 `input` 委托：拖动中只把值回显到限流数字框（`toFixed(1)`），不发请求；
  `change` 委托新增 `[data-irange]` 分支，松手把吸附值写回数字框并派发 change，
  复用既有设定流程（量程校验 / 组合分解 / 输出开启先关断 / 未连接预置 / toast）。
- web/style.css: `.i-field` + `.i-slider` 浮层（绝对定位在输入框下方，右对齐 250px，
  不撑高卡片；`html.light` 下减淡阴影；range 用 `accent-color: var(--accent)`）。

**验证**: 无头 Edge 对 8799 测试实例模拟拖动（input→change）→ 后端 iset 变 1.3；
手输 0.25 → 后端 iset 仍为 0.25（不强制吸附手输值，只有滑动条按 0.1 档走）。

## 限流滑动条: 去掉吸附提示、每 1A 加刻度 (2026-12-20)

- 刻度行只保留两端 `0.1A` / `maxI`，去掉中间「吸附 0.1A」字样；
- 新增 `iSliderTicks(maxI)`：在 1A、2A…（含 maxI）处生成小竖条（`.i-ticks i`，
  绝对定位按百分比；容器左右各缩进 8px 对齐滑块行程 = 拇指半径）。实测像素位置与
  滑块中心一一对应（p12 组合卡 6A：刻度落在 635.5/671.5/706.5/742.5/777.5/813.5px）；
- 组合卡（串联/并联）已验证：p12 上限 6A 显示正常，拖到 4.3A 后按并联分解为
  CH1 2.15A + CH2 2.15A（后端实测）；串联时两成员同值，走同一 change 流程。

## v0.0.9 发布（2026-12-20，用户授权）

APP_VERSION / setup.iss → 0.0.9；PyInstaller 重打 onedir（dist/LabConsole/）与
onefile（dist/LabConsole-Portable.exe），ISCC 编译 Output/LabConsole-Setup-v0.0.9.exe（17.6MB）。
本版相对 v0.0.8 累积：示波器 DSOX1102G 接入（USB USBTMC、实时波形、10×8 栅格 + 坐标轴跟随仪器、
CH1 黄/CH2 绿配色、MAXimum 点数 31.2MSa/s、不看即停）；电源未连接预置参数连接后写入仪器；
限流滑动条（0.1A 吸附、每 1A 刻度、手输原精度、组合卡可用）。
冒烟：便携版与 onedir 版均启动、/api/status app_version=0.0.9、内置前端含 iSliderTicks。
坑：PyInstaller 删旧 dist\LabConsole 被安全删除拦截（SAFE_DELETE_BULK_CONFIRM_REQUIRED）导致
onedir 静默残留旧产物，需手动移走旧目录后重建（并核对 _internal\web 时间戳/内容）。

## 自动化集成支持：API 评审 + 增补 + 文档 (2026-12-23)

**背景**: 用户计划做「自动化的多仪器联合控制测试系统」，可能在本软件内实现，也可能由外部
软件调用本软件的 API。评审现有 HTTP 接口后补齐了以下缺口（不改版本号、未发版）。

**原有已支持**: 设备增删/连接、电源设定/输出、负载设定/输入、示波器 run/stop/single/auto/
通道/rate、扫描、记录开始/停止/导出、急停、limits、自检。

**本次新增/修改**:
- **服务发现**: 启动后写 `sysenv.app_data_dir()/api.json`（host/port/url/pid/version/
  api_version/started），正常退出或 `/api/shutdown` 清理（`app.write_api_info`/`clear_api_info`）。
  桌面版支持 `--port N` / 环境变量 `LAB_CONSOLE_PORT`（被占用退回随机）、`--headless`（不开窗口
  只跑 API）；`app.py --port` 浏览器/纯服务模式同样写 api.json。`API_VERSION = 1` 常量。
- **`GET /api/info`**: 握手/探活（版本、pid、uptime、端口、设备摘要），不触发仪器通信。
- **`GET /api/state`**: 轻量快照（约 2KB，去掉 history/wave/models/ports），支持 `?watch=d3`；
  自动化轮询用它，`/api/status` 仍为界面全量快照。
- **`GET /api/scope/wave`** (`Bench.scope_wave`): 同步取一帧示波器波形，独立于界面 watch；
  `fresh=0` 用缓存，`max_points` 做 min/max 包络压缩；返回 x0/dx/n/t_end/vdiv/off/tdiv/trig/
  srate/run/vpp/vavg/freq/y/downsampled/n_original；同步刷新 channels 与 wave_view 缓存。
- **`GET /api/record/data`** (`Bench.record_data`): 录制中/已停止记录都能取 `{columns, rows}` JSON
  （复用 `recording.rec_columns`）；导出/丢弃后返回 400。
- **`POST /api/shutdown`**: 先急停(estop) → 清 api.json → 0.4s 后 shutdown()+os._exit（避免硬杀
  进程后仪器输出仍开着）。
- 文档: `docs/API.md`（HTTP 参考 + 能力评估 + 自动化脚本示例 + 安全提示 + 限制）、
  `docs/API_PYTHON.md`（Bench/Dev/instruments/recording 同进程 API）、README 方式 D、
  ARCHITECTURE 新增「对外 API 与自动化」。
- 回归: `tools/test_api_automation.py`（自建服务 + 模拟设备）：info/state/scope wave（现场、
  缓存、压缩、错误通道 400）/record data（录制中、停止后、导出后消失）/estop 全部通过；
  8760 端口 headless 实测 `/api/shutdown` 退出且 api.json 清理；`tools/test_power_preset.py` 仍通过；
  窗口版启动后 api.json 与 /api/info /api/state /api/status 正常。

**未做(写入文档限制)**: 示波器时基/垂直/触发细调 API、示波器记录导出、SSE/WebSocket 推送、鉴权、
内置序列引擎。

## MCP 服务（2026-12-27）

**需求**: 用户确认「API 和 MCP 都做」，给 AI 客户端提供标准工具接入（HTTP API 已在 2026-12-23 完成）。

**实现** (`mcp_server.py`，仓库根目录，零第三方依赖):
- stdio + 换行分隔 JSON-RPC 2.0；支持 initialize(协议版本协商 2025-06-18/2025-03-26/2024-11-05)、ping、
  tools/list、tools/call；通知不回包；批量兼容；stdout 直写 UTF-8 bytes（避开 Windows \r\n / 代码页），
  日志仅 --debug 到 stderr。顺序处理（长调用期间后续请求排队，与 Bench 串行语义一致）。
- 27 个工具（`lab_*`）：info/state/status/ports/selftest、connect/disconnect/device add/remove/reorder、
  power_set/power_output、load_set/load_input、scope_action/scope_wave、sweep_start/stop/status、
  record_start/stop/data/export/discard、estop/limits_set/shutdown；带 annotations（只读/写/破坏性）。
- 服务发现：--url > LAB_CONSOLE_URL > %APPDATA%/LabConsole/api.json > LAB_CONSOLE_PORT > 8765；
  连接失败重试下一个候选；工具结果 `content[0].text`(JSON) + `structuredContent`，失败 `isError: true`
  + `{ok:false, error, http_status?}`。
- 工具层适配：控制类快照 `_compact` 裁掉 history/recent/wave/models…（20KB+ → 2KB 级）；
  `lab_limits_set` 改回 `/api/state`（全量快照无 limits 字段）；`lab_scope_wave` 默认 max_points=1000；
  缺参/类型/枚举/sweep 按 type 的必填项在本地先校验，报错信息比后端更早更明确。
- 踩坑：argparse help 里的 `%APPDATA%` 必须写 `%%APPDATA%%`（否则 `_check_help` 抛 badly formed help string）；
  测试默认 max_points 压缩断言要兼容 sim 波形点数 < 1000（downsampled 只有原始点数超限才为 true）。

**测试** (`tools/test_mcp.py`): 进程内模拟服务 + 子进程 mcp_server → initialize/版本协商/通知无回包/ping/
tools/list(27 个+schema+annotations)/只读工具/参数与协议错误/电源预置-连接-输出-急停/负载/示波器压缩波形/
记录→导出→消失/IV 扫描(3 点+ safe_end 关输出)/限值/设备增删重排/坏 JSON(-32700) 全过。
另起 `desktop.py --headless --port 8765` 写 api.json，不带 --url 启动 mcp_server：lab_info/lab_state/lab_shutdown
成功，退出后 api.json 已清理；服务未启动时返回 isError + 启动提示。

**文档**: `docs/MCP.md`（架构/客户端配置/协议/27 工具详解/工作流示例/安全/差异/排查/扩展）；
README「方式 D」加 MCP 段与文件树；docs/API.md 顶部交叉引用；ARCHITECTURE 增「MCP 服务」章节。
未发版（版本号未动）。

## 示波器高清：运行保持轻量，停止/截图补细节 (2026-12-27)

**需求**: 实时显示维持现有分辨率（约 6.25 万点 / 31 MSa/s，700 桶包络）；停止或需要截图时再取原始记录
（最多 10 万点 / 50 MSa/s）把细节补出来 + 新增「高清截图」按钮。

**后端** (`app.py`):
- `WAVE_VIEW_BUCKETS=700`（RUN）/ `WAVE_VIEW_BUCKETS_HI=2400`（停采）；`_build_wave_view(ch, buckets=None)`
  缺省按 `driver.running` 选桶数 → STOP / single 后 `_scope_poll` 读到的原始记录自动以 2400 桶（≤4800 点）入快照 `wave`。
- `_envelope()` / `_pack_wave()` 抽出 scope_wave 的压缩与打包逻辑（scope_wave 与 capture 共用）。
- 新增 `Bench.scope_capture(dev, max_points=0)` + `POST /api/scope/capture`：独占 `dev.io`，读已开启全部通道的
  原始记录；**运行中先 `:STOP` → 读完 `:RUN` 恢复**（finally 保证）；已停则直接读不改状态。返回
  `{ok, dev, was_run, run, tdiv, trig, srate, ts, channels:{"1":帧,"2":帧}}`（帧结构同 scope_wave）。
  错误：未连接/非示波器/无通道/参数非整数 → 400。同时刷新 `wave`、`wave_view`、`channels` 测量值。
- 边界：运行中抓取停-读-跑约 0.3–0.5 s（真机），屏幕会闪一下；`_pre` 缓存由 run()/stop() 清空。

**前端** (`web/app.js` + `desktop.py`):
- `drawScope` 拆为 `drawScope`（量取可见画布）+ `paintScope(g,W,H,{wave,sc,connected,run,fit,hudRight,bg})`，
  可见画布与高清截图共用同一套绘制。
- 示波器头部加「高清截图」按钮（data-sact=shot，scopeAction 拦截）→ `scopeShot()`：
  `/api/scope/capture {max_points:0}` → `buildScopeShotCanvas`（1500×900 × scale 2 = 3000×1800，主题底色）
  → PNG blob → 桌面版 `bridge.save_png(base64, 文件名)`（desktop.py 新增 Api.save_png，系统另存为对话框）；
  浏览器模式走 blob 下载。完成 toast「高清截图已保存（已自动恢复 RUN）」。
- HUD 右上：RUN 显示 `速率 · N 点`；STOP 显示 `高清 · N 点`；底部 `.sf-run` 停采显示
  `STOP · 已冻结（高清原始记录 N 点）`；提示文字改写说明三段行为。
- 运行中寄存器观察：`/api/status` 快照停采时 `wave` 从 ≤1400 点变 ≤4800 点（800 点 sim 实测 800→1600 绘图点）。

**MCP**: `lab_scope_capture`（第 28 个工具，默认 max_points=1000，0=全量），test_mcp 断言 28 个工具并覆盖
capture 压缩/全量/已停不改状态/运行中恢复 RUN。

**测试**:
- 新增 `tools/test_scope_hi.py`（sim）：RUN 700 桶(800 点) → STOP 后 2400 桶(1600 点, dx=dx0) → capture 已停
  was_run=false 全量 800 点 → max_points 压缩 → 运行中 capture was_run=true 后 run=true → 错误路径/通道全关 400；全过。
- `tools/test_mcp.py`（28 工具 + capture）全过；`tools/test_api_automation.py` 全过。
- 界面（pywebview 窗口 + sim）：截图确认 RUN 态按钮/提示正常；STOP 态 HUD `高清 · 800 点`、底部
  `STOP · 已冻结（高清原始记录 800 点）`；桩掉 savePng 跑 `scopeShot` → toast 含 `已自动恢复 RUN` 与文件名，
  生成的 PNG 307 KB（3000×1800），展开展示栅格/双轴/时间刻度/波形/HUD「高清 · CH1/2 · 原始记录 800 点 · 时间戳」完整。
- 真机未接（当前无示波器硬件），停-读-跑流程沿用之前真机实测数据（停采 10 万点 / 50 MSa/s，读 0.11 s）。

**文档**: docs/API.md（5.3 wave 桶数说明、5.12 stop 行、新增 capture 小节、POST 表）、docs/MCP.md（28 工具、capture 详解、
工作流）、README（28 个工具）、ARCHITECTURE（示波器高清一行）。

## 示波器面板随窗口放大 (2026-12-27)

**问题**: 窗口最大化后, 外框(通道读数卡/波形容器)铺满宽度, 但波形画面仍卡在原大小 —
`.scope-screen { max-width: min(100%, calc(56vh * 1.667)) }` 用固定 vh 上限, 宽屏两侧大片留白;
且 `.tiny-select` 被全局 `select{width:100%}` 撑满, 把头部挤成 3 行(标准/Auto 各占一行), 白白吃掉高度。

**改法**:
- web/style.css:
  - `.scope-wave` 改为 `flex: 1 1 0; min-height: 320px`, 占满头部/读数卡/底栏/说明之外的剩余高度;
    去掉 `.scope-screen` 的 56vh 上限 (实际像素由 JS 定)。
  - `.tiny-select { width: auto; min-width: 64px }` → 头部恢复单行 (RUN/STOP/高清截图/自适应/档位/Auto)。
  - 宽屏 (≥1500px) `.scope-panel` 改 CSS grid: 读数卡挪左侧竖排 280px, 波形框占右侧全部, 底部状态条/说明跨整行;
    网格行 `auto 1fr auto auto`; `padding-bottom:8px` 消掉 5px 竖滚动条。
- web/app.js:
  - ensurePanels 给示波器 `.vpanel` 加 `scope-panel` 类。
  - drawScope: 不再量 `.scope-screen` 自身, 改量 `.scope-wave` 可用区 (clientWidth/Height 减 padding),
    取最大 5:3 矩形; 同时把该尺寸写到 `.scope-screen` 与 canvas (CSS px + dpr backing)。
  - paintScope 加缩放因子 `k = clamp(W/980, 1, 1.8)`: 字号/边距/横纵轴刻度偏移/0V 色标/触发三角/线宽/HUD 步距统一乘 k,
    全屏后字不再显小; 高清截图 (1500×900×2) 也一并受益。

**验证**: pywebview 截图 1880×1000 → 波形 1173×704 (原 5:3 上限约 1000×600), 读数卡在左、主区无滚动条 (main 871/871);
1584×781 临界宽屏正常; 1264×860 / 1484×761 窄屏仍为上方卡片布局, 头部单行; 截图流程(savePng 桩)与 3000×1800 PNG 重新生成正常。

## 示波器面板缩放卡死 (2026-12-27)

**现象**: 窗口放大后再缩小/换尺寸，波形画面停在上一次的大尺寸，底部与右侧（CH2 纵轴、
时间轴、底栏、说明）被裁出窗口；外框铺满但画面比例失控。

**根因**: 宽屏栅格 `.scope-panel` 的行高 `1fr` 只能按内容定高（`.view.active` 是
`flex: 1 0 auto; min-height: 100%`，容器高度随内容走）。`.scope-wave` 里画布是显式像素尺寸，
栅格项的自动最小尺寸 = 画布高度 → 行高只增不减；`drawScope` 读到的 `box.clientHeight` 是旧的大尺寸，
算出的 W/H 又写回画布，锁死在大尺寸 → 溢出被裁。实测 2300x1000、1920x900 必现。

**改法**:
- web/style.css: 新增 `.view-scope.active { flex: 1 1 0; height: 100%; min-height: 0 }`、
  `.view-scope .scope-panel { height: 100%; min-height: 0; overflow: hidden }`、
  `.view-scope .scope-wave { min-height: 0; min-width: 0; overflow: hidden }`；
  宽屏栅格行改 `minmax(0, 1fr)`。示波器页不再随内容撑高主区，画面尺寸只由当前可用空间决定。
- web/app.js: ensurePanels 给示波器 section 加 `view-scope` 类；drawScope 尺寸计算加兜底——
  算出的 W/H 若超出可用区则按高度/宽度重取，极端矮窗口（如 1100x560）也保证落在框内。

## 示波器：外框贴合 5:3 画面，不再在框里留空边 (2026-12-27)

**用户反馈**: 点了全屏/刚打开，"框里的数据没有跟着放大/还是有空边"。根因是外框 `.scope-wave`
始终铺满可用区域，而画面为了保证与真机一致的 5:3 只能取最大内接矩形并居中，框比画面大出一截
（10:06 首图是左右留白，后来变成上下留白），观感上像"数据没放大"。

**改法**:
- web/app.js `scopePanelHtml`: 外包一层 `.scope-stage`（占满可用区、居中），里面才是
  `.scope-wave`（可见外框：内边距 8 + 边框 1）。
- `drawScope`: 量 `.scope-stage` 的可用尺寸减去外框的 padding/border，取最大 5:3 矩形，
  同时把尺寸写到 `.scope-screen`（W×H）和 `.scope-wave`（W+18 × H+18）—— 外框 = 屏幕本身。
- web/style.css: 新增 `.scope-stage { flex:1 1 0; min-height:0; min-width:0; display:flex; center }`；
  `.scope-wave` 改 `flex:0 0 auto; overflow:hidden`（不再 flex:1）；宽屏栅格区改 `grid-area: wave`
  挂到 `.scope-stage`；`.view-scope .scope-stage { overflow:hidden }`。

**实测** (1564x961 / 1920x975 / 2300x1000 / 2560x1400 / 1424x861 / 1100x560)：
外框始终 = 画面 + 18px（gapX/gapY=18），画幅 5:3（1.664–1.668），全部落在 stage 内，主区无滚动；
1920/2300 这类"宽而矮"的窗口变成高度受限、外框居中左右留白（框外是主背景，不再有框内空带）。
后端回归 `test_scope_hi.py`、`test_mcp.py` 仍全过。未发版。

## 波形左半段空白 / 时间轴错位：水平延迟 + 包络两倍拉宽 (2026-12-27)

**现象**: 刚连上真机（DSOX1102G，时基 500µs/div），画面左半段（-2.5ms…-1.0ms）没有曲线，
波形只从 -1.0ms 开始；右侧 2.5ms…4.0ms 被裁掉。

**定位**（真机实测）:
- 仪器 `:TIMebase:POSition?` = **+1.5ms**（水平延迟，触发点到屏幕中心），显示窗口 = 1.5ms ± 2.5ms
  = **-1.0ms … +4.0ms**；`:WAVeform:PREamble?` 的 XORigin = -1ms 正是记录起点。
- 前端横轴把 0s 固定画在屏幕中心（10 格 = -5×tdiv…+5×tdiv），并把波形按 `x0 + i*dx` 画到
  以 0 为中心的坐标系里 → 记录 -1ms…+4ms 落到第 2…12 格：左边 2 格空、右边 2 格被裁。
- 顺带发现：min/max 包络（`_build_wave_view` / `_pack_wave`）每桶出两点却按 `step×dx0` 递增，
  绘图跨度是记录真实跨度的 **2 倍**（真机 62500 点→1390 点×7.2µs=10ms，实际记录 5ms）。

**修复**:
- instruments.py: `scales()` 记录 `_last_tpos`，水平延迟变化时清空 preamble 缓存（否则 x0 过期最多 8s）。
- app.py: `_build_wave_view` / `_pack_wave` 的 `dx` 改为 `dx0*step/2`（每桶 min/max 各占半桶宽）；
  `_pack_wave` 与 `scope_capture` 返回加 `tpos`。
- web/app.js `paintScope`: 以记录起点 `tL = x0` 为横轴左边缘 —— 刻度 `t = tL + i·tdiv`、
  触发标记 ▼ 画在 `t=0` 处（水平延迟非 0 时不在正中）、波形 `x = padL + cw·(x0+i·dx−tL)/tdiv`；
  底栏 `.sf-tdiv` 在延迟非 0 时追加 `· 水平延迟 +1.5ms`；底部说明改写（屏幕中心=水平延迟，▼=触发点）。
- 测试: test_scope_hi 断言改为 RUN `dx==dx0`、STOP `dx==dx0/2`，并检查 `len(y)*dx ≈ n0*dx0`。
  docs/API.md、docs/MCP.md 补 `tpos` 字段与 x0 语义。

**真机验证**: tpos=+1.5ms / x0=-1ms 下 —— RUN 62500 点 dx0=80ns（wave_view 1390 点×3.6µs=5.004ms）；
STOP 100000 点 dx0=50ns（4762 点×1.05µs=5.0001ms）；capture 100000 点 -1.0…4.0ms；
界面横轴标签 -1.0ms…4.0ms、▼ 在 0s（左起第 2 格）、波形铺满整屏、底栏显示「时基 500µs/div · 水平延迟 +1.5ms」。
三套回归（test_scope_hi / test_api_automation / test_mcp）全过。

## 示波器：设置一览 + 测量值来源标注 + 本机统计量 (2026-12-27，未发版)

**需求**: 用户确认「时间轴错位/包络 2 倍拉宽」修复有效后要求：① 界面上把仪器设置都列出来
(触发、通道横纵轴等)；② 左侧读数区再多一些测量值 (峰峰值、频率等)，并说明是从仪器读的还是本机采样分析。

**结论/实现**:
- 驱动 `DSOX1102G.scales()` 扩展（真机实测每条 1–2ms）:
  - 每帧读动态项: 时基/水平延迟/触发电平/触发扫描 `:TRIGger:SWEep?`、通道 V/div·偏置·开关、
    `:OPERegister:CONDition?`（bit3=Run → `acq_running`、bit5=Wait Trig、bit11=50Ω 过载）→ `trig_status` wait|run|stop。
  - 静态项每 `STATIC_TTL=1.0s` 刷新 (`_read_static_settings`): `:TIMebase:MODE?/REFerence?`、
    `:TRIGger:MODE?`、`:TRIGger:EDGE:SOURce?/SLOPe?`、`:TRIGger:HOLDoff?/NREJect?/HFReject?`、
    `:ACQuire:TYPE?/MODE?/POINts?`、每通道 `:COUPling?/PROBe?/BANDwidth?/INVert?/IMPedance?`。
    （每帧全读会多 ~30ms 拉低帧率；实测 500µs/div RUN 仍 4.0–4.5 帧/秒）
  - `measurements()` 测不出(`9.9E+37`) 改为 `None` 不再写 0；`SimScope.scales()` 对齐全部字段。
- app.py: `channels[ch]` = `{vpp, freq}`(仪器, 可为 None) + `{vavg, vrms, vmax, vmin}`(本机按当前帧波形,
  `Bench._scope_local_stats`)。修 bug：非测量帧 (每 1.2s 才读 `:MEASure:RESults?`) 时
  `"vpp" not in meas` 会把仪器直读的 Pk-Pk 覆盖成本机粗算值（CH2 0.6V→0.48V）→ 仅在有测量结果时更新/兜底。
  采集线程按 `scales()['acq_running']` 同步 `drv.running`（前面板 RUN/STOP、单次触发完成都会同步；
  单次触发 armed 期间仍 RUN，完成后自动切高清包络）。`payload()` 的 `scope` 增加全部设置字段 + `ch{1,2}`。
- web/app.js / style.css:
  - 通道卡：第二行「1.00V/div · 偏置1.00V · DC · 10× · 200MHz · 1MΩ · 反相」设置摘要；
    读数 6 项（Pk-Pk、频率 标「仪器」；Vrms、Vavg、Vmax、Vmin 标「本机」），3 列 × 2 行。
  - 新增设置区 `.scope-cfg`（水平(时基)/触发/采集 三组），值中文化 (POS→上升沿, AUTO→自动,
    wait→等待触发 …；`scopeMapTxt` 大小写无关)，框选提示静态项 ≤1s 延迟。
  - 宽屏 (≥1500px) 左列 322px 放 通道卡+设置区（列内可滚动），窄屏在波形上方三列横排；
    底部说明折叠为 `<details class="hint-fold">` 一行（给窄屏腾出 ~60px 给波形）。
  - HUD 左侧按实测文字宽推进、右侧文本放不下时自动缩短/省略 → 窄画布不再重叠。
- 文档: docs/API.md / API_PYTHON.md / MCP.md 补 channels 字段语义、scope 设置字段、trig_status、
  run 状态来自仪器 Run 位；ARCHITECTURE 补设置读取与测量来源；README 加一段。
- 验证: 真机 DSOX1102G（STOP: 100000 点高清 / RUN: 62500 点，trig_status wait/stop 正确，6 项读数与
  仪器一致：Pk-Pk 0.44/0.60V、频率 167k/154k；四套回归 test_scope_hi / test_api_automation / test_mcp /
  test_power_preset 全过）；宽屏/窄屏 RUN 与 STOP 截图检查无重叠/裁切。

## 示波器页面布局重排：顶行通道卡 / 左波形 / 右控制与设置 (2026-12-27，未发版)

**需求**: 用户给出布局：示波器页最上面一行水平放 CH1 / CH2；下方波形框在左，右侧是按钮和可改配置参数的区域。

**实现** (纯前端 HTML/CSS，接口/驱动无改动):
- `scopePanelHtml`: 头部只留标题/型号/连接徽标；新增 `.scope-chans`（CH1 | CH2 两张通道卡通栏并排）；
  新增 `.scope-main` = 左 `.scope-stage`(波形) + 右 `<aside class="scope-side">`；
  原头部按钮 (RUN/STOP/高清截图/自适应/Auto/回读档位) 与「水平/触发/采集」三组设置全部挪进右列，
  控制按钮包在 `.cfg-grp.scope-ctrl`（标题「控制」，2 列网格：RUN|STOP / 高清截图占整行 / 自适应|Auto / 回读档位占整行）。
- `style.css`: 删除旧 `@media (min-width:1500px)` 栅格布局与 `.scope-meas`；改为
  `.scope-main { flex:1 1 0; display:flex; gap:12px }` + `.scope-side { flex:0 0 304px; overflow-y:auto }`；
  `.scope-cfg` 三组竖排；`≤1180px` 右列收窄 252px、通道卡读数 3 列；`≤920px` 上下堆叠。
  顺带修浅色主题下右栏 ghost 按钮（透明底+浅字）发灰 → `html.light .scope-actions button.ghost` 补白底深字。
- 说明折叠文案、`renderScopePanel`、`drawScope`、事件绑定均按原选择器工作，无需改动。

**验证**: 本地服务 + `tools/shot.py` 截图检查 1600×900 / 1280×800 / 1920×1040 及浅色主题（模拟示波器 RUN 有数据），
通道卡、波形 5:3 框、右栏按钮与三组设置无重叠/裁切，波形随窗口放大。

## 示波器页切到方案 A 布局：顶部快捷键 + 左波形 + 右侧结果栏 + 底部设置徽章 (2026-12-28，未发版)

**需求**: 用户从 design/scope-ui-proposals.html 四版提案中选定方案 A (Tektronix 4/5 系风格的「徽章条 + 结果栏」)。

**改动** (纯前端 HTML/CSS + 少量交互 JS；驱动/接口无改动):
- `web/app.js` `scopePanelHtml`: 顶栏只留 标题+连接徽标 + RUN/STOP/**单次**/Auto/自适应/高清截图/回读档位;
  删除旧 `.scope-chans` / `.scope-side` / `.scope-cfg`; 新增 `.scope-main` = 左 `.scope-stage`(波形) + 右 `.scope-results`(226px 测量结果栏:
  CH1/CH2 读数卡 2 列×3 行, 保留点按开关通道 `data-sact=ch{n}` 与 `.scope-ch-set` 摘要, 底部 `sr-note` 说明 4/4 槽位);
  新增 `.scope-barbox` = `.scope-badges` 五块徽章 (CH1/CH2/时基/触发/采集, `data-bdg`) + 5 个 `.scope-pop` 弹层。
- 弹层: 通道弹层 8 字段 (显示/垂直档位/偏置/耦合/探头/带宽/输入阻抗/反相), 时基 4 字段, 触发 6 字段, 采集 4 字段;
  `scopePopToggle` 点徽章展开/切换, 位置对齐徽章并夹在面板内; 点空白 / Esc / 窗口缩放关闭 (`bindScopePopGlobal`, `scopePopClose`)。
- `renderScopePanel`: 通道卡摘要加 title; 新增 `scopeChParts()` 拆分 vdiv/off/耦合/探头/带宽/阻抗/反相 → 徽章两行 + 弹层字段;
  徽章关键值: 时基 `延迟 +x · 参考点`; 触发 `源↑ 电平` / `边沿 · 自动 · 等待触发`; 采集 `采样率` / `普通 · 62.5 k点`。
  底部 `.scope-foot` 只留 RUN 状态 + 回读/仪器采样两段 (时基/触发已上徽章)。说明折叠文案同步。
- `web/style.css`: 重写示波器块 —— `.scope-results`/`.sr-h`/`.scope-ch`(新紧凑读数卡)/`.scope-badges`/`.sc-bdg`/`.scope-pop`/`.sp-h`/`.sp-rows`;
  删除旧 `.scope-side` `.scope-actions` `.scope-cfg` `.cfg-*` `.scope-meas` 等规则; 新增 1280 / 1020 两档窄屏适配;
  浅色主题补 `.view-scope .view-head button.tiny.ghost` 对比度, 徽章通道色条同步浅色。
- 新增「单次」按钮 (`data-sact="single"`, 后端 `/api/scope/action` 早已支持 `single`)。

**验证**: 本地服务 + 模拟示波器截图 1600×900 (深/浅色)、1280×800、CH1/触发徽章弹层展开均正常;
四套回归 (test_scope_hi / test_api_automation / test_mcp / test_power_preset) 全过。README 同步新布局描述。

## 修两处真机问题：连接报 Data out of range / 回读暂停后切档卡在 0 帧 (2027-01-02，未发版)

**现象 1**: 连接真机 DSOX1102G 时示波器面板弹出 (错误队列) `-222,"Data out of range"`。
- 根因: `DSOX1102G.__init__` 固定写 `:WAVeform:POINts 100000`。MAXimum 模式下点数由仪器按当前采集状态决定，
  RUN 时上限只有 62500，写 100000 超出范围被拒 → 仪器报 -222 (被 `_drain_errors` 吞掉，但面板上会弹错)。
- 修复 (`instruments.py`): 设 `:WAVeform:POINts:MODE MAXimum` 后先 `:WAVeform:POINts?` 问上限，
  仅当上限 > `MAX_POINTS` 时才写 `MAX_POINTS` 封顶；正常运行 (小上限) 不再写。
- 真机验证: 连接后错误队列 `+0,"No error"`；RUN 62500 点、STOP 100000 点均正常；顺手把探测时抬高的仪器点数设置恢复回 10 万。

**现象 2**: 回读档位曾切到「暂停」后再切回「标准」，示波器页一直 0.0 帧/秒、等待波形数据。
- 根因: `_scope_poll` 的节流 `time.sleep(remain)`，「暂停」档 gap=86400s → 采集线程睡死，改档只改
  `frame_gap` 不会唤醒线程。
- 修复 (`app.py`): 节流改为 50ms 分片睡眠，每片检查 `frame_gap` 是否已改，改了就立即结束等待。
- 实测: pause → 帧不再增长；切 mid/fast → 1 秒内恢复约 4.5 帧/秒。

## 修「采集中断开示波器导致 USB 句柄泄漏、重连报 Access denied」(2027-01-02，未发版)

**现象**: 示波器页正在出波形时点「断开」，再点「连接」报 `[Errno 13] Access denied`，需重启程序才能恢复。
- 根因: `_disconnect_dev` 没有拿 `dev.io` 就直接 `driver.close()`；采集线程可能正在 `:WAVeform:DATA?` 传输中，
  `dispose_resources` 失败（异常被吞）句柄一直开着。且 `_scope_poll` 进锁后仍用锁外抓的旧 `drv`。
- 修复 (`app.py`): 示波器断开时先 `with dev.io:` 等传输结束再 `close()` 并置 `dev.driver=None`；
  `_scope_poll` 进锁后校验 `dev.driver is drv`，不是就返回。
- 验证: 真机 4.5 帧/秒运行中断开 → 立刻重连成功，帧正常递增。附带确认 `:CHANnel<n>:BANDwidth?` 真机回 `+2.00000000E+008`。

## 示波器坐标轴改为「每格多少」标注 (2027-01-02，未发版)

**需求**: 用户要求横纵轴不要写逐格绝对值（那种像分辨率刻度的写法），按正常示波器习惯标「一格是多少」。

**改动** (`web/app.js` `paintScope`，纯前端):
- 纵轴: 去掉每条网格线的绝对电压文字 (5.00V/4.00V/…/0V/-3.00V)，改为左 CH1、右 CH2 各一条 `1.00V/格` (取通道 vdiv，颜色随通道)；0V 色标三角保留。
- 横轴: 去掉每格时间文字 (-2.5ms/-2.0ms/…/2.0ms)，改为左下角一条 `500µs/格` (取时基)；顶部触发点 ▼ 保留，仍随水平延迟偏移。
- 左右边距 58k→66k 以放下「xxx/格」文字；说明折叠文案同步。

## 示波器纵轴去掉左右「V/格」标注 (2027-01-02，未发版)

**原因**: 用户指出左右两侧的 `1.00V/格` 与画布顶部 HUD `CH1/CH2 1.00V/div` 及下方设置徽章重复，属多余。
**改动** (`web/app.js` `paintScope`): 删除纵轴左右 `V/格` 文字（0V 三角色标保留）；左右边距 66k 回到 58k；
横轴左下 `500µs/格` 保留；说明折叠文案同步。

## 示波器画布：分度值统一到顶部 HUD，栅格铺满全宽 (2027-01-02，未发版)

**需求**: 横轴/纵轴的分度值放一起显示在图表上边；横轴网格拉满，去掉左右多余的空白。
**改动** (`web/app.js` `paintScope`):
- 顶部 HUD 追加 `时基 500µs/div`（跟在 CH1/CH2 的 V/div 后面，同一行）；删除左下角 `500µs/格`。
- 边距 padL/padR 10k、padB 10k（原来 58/58/24），10×8 栅格基本铺满画布；padT 22k 留给顶部 HUD。
- 说明折叠文案同步。

## 示波器图表标出各通道零轴 (0V/偏置位置) (2027-01-02，未发版)

**需求**: 偏置几伏要在图表上看得出「零轴在哪」。
**改动** (`web/app.js` `paintScope`): 每个显示中的通道在其 0V 位置 (由 :CHANnel:OFFSet? 偏置换算)
- 画同色虚线贯穿整个绘图区 (压在波形上面, alpha .85, dash 5/5)；
- 边缘保留同色三角色标, 并加带底色框+同色细边的 `CH1 0V` / `CH2 0V` 标签 (左 CH1、右 CH2; 太靠上时自动翻到线下)；
- 标签框底色取 `--inset`，深浅主题一致；说明折叠文案同步。

## 零轴标记改成实机样式：左侧「通道号 + 接地符号 + 小箭头」 (2027-01-02，未发版)

**需求**: 用户要求按示波器面板实际样式来画 0V 位置（接地符号 + 小箭头 + 通道号），不再用 CHx 0V 文字框。
- 实机截屏: 用 `:DISPlay:DATA? PNG` 读出 DSO-X 1102G 屏幕 (800×503)，存 `design/scope-actual-screen.png`；
  实机样式为：栅格左边界处 通道号(1/2) + 接地符号(三横，上宽下窄) + 右指小三角箭头，箭头尖高度即该通道 0V。
**改动** (`web/app.js` `paintScope`): 删除带框 `CHx 0V` 标签与右边缘标记；两通道统一画在左侧；
  箭头+连接线+三横+粗体通道号全部用通道色；padL 10k→32k 容纳标记（右侧仍 10k）；
  零位贴近底部时接地符号自动翻到线的上方；横贯 0V 的同色虚线保留（实机也有）。说明文案同步。

## 示波器栅格增加中心主轴刻度标 (2027-01-02，未发版)

**需求**: 按实机截屏给横纵主轴加刻度标。
- 实机测量 (design/scope-actual-screen.png): 中心水平轴/垂直轴上每 1/4 格一道短刻度 (每大格 3 道 at 0.25/0.5/0.75)，
  长 ~4–5px (800px 屏)，无次网格点阵。
**改动** (`web/app.js` `paintScope`): 去掉原来的 1/5 格点阵; 在主网格与中心十字线之后,
  沿中心水平轴/中心垂直轴各画 1/4 格短刻度 (长 3.4k 每侧, 线宽 1.3k, 同一 cGrid 色, 交点处不重复)。
