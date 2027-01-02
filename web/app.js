/* Lab Console —— 前端逻辑（多设备版）
   仪器清单支持任意台电源/负载并存：S.view = 设备id | 'sweep'
   每台设备一个视图 section（动态生成），sidebar 每台一个条目 */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const S = {
  view: null,                    // 设备 id 或 'sweep'
  loadMode: {},                  // devId -> CC/CV/CR/CW
  combo: {},
  comboLive: {},                 // devId -> 正按组合方式接通的组合键('s12'…)或 null；与视图切换无关
  ports: [],
  cfg: {},                       // devId -> {port, baud}
  lastAlertsTs: 0,
  lastSweepKey: '',
  curveStamp: '',
  showP: { sweep: false },
  cursor: { dev: '', kind: '', idx: -1, cell: 0 },
  geom: {},                      // 'p:devId:cell' / 'l:devId' -> plot 几何
  axis: { px: 0, py: 0, lx: 0, ly: 0 },
  powerCells: {},                // devId -> [曲线单元引用]
  booted: false,
  desktop: false,
};

try {
  const c = JSON.parse(localStorage.getItem('itech.combo') || '{}');
  if (c && typeof c === 'object') S.combo = c;
} catch (e) { /* 无痕模式忽略 */ }

const MODE_META = {
  CC: { label: '负载电流', unit: 'A', min: 0.001, max: 30, step: 0.01, def: 0.5 },
  CV: { label: '负载电压', unit: 'V', min: 0.001, max: 150, step: 0.1, def: 5 },
  CR: { label: '负载电阻', unit: 'Ω', min: 0.01, max: 7500, step: 0.01, def: 100 },
  CW: { label: '负载功率', unit: 'W', min: 0.001, max: 150, step: 0.1, def: 10 },
};

/* 电源通道联合输出组合（接线按仪器手册手动完成，软件负责联动与组合读数） */
const COMBO = {
  s12: { chs: [1, 2], series: true, label: 'CH1+CH2 串联' },
  p12: { chs: [1, 2], series: false, label: 'CH1∥CH2 并联' },
  s13: { chs: [1, 3], series: true, label: 'CH1+CH3 串联' },
  s23: { chs: [2, 3], series: true, label: 'CH2+CH3 串联' },
};
/* 组合输出的总能力：[总电压上限, 总电流上限] */
const COMBO_LIMITS = { s12: [60, 3], p12: [30, 6], s13: [35, 3], s23: [35, 3] };

function comboMeta(devId) { return COMBO[S.combo[devId]] || null; }

/* 启动恢复：上次会话中正按组合方式接通的结构（无效键丢弃） */
try {
  const lv = JSON.parse(localStorage.getItem('itech.combolive') || '{}');
  if (lv && typeof lv === 'object') {
    for (const k of Object.keys(lv)) if (COMBO[lv[k]]) S.comboLive[k] = lv[k];
  }
} catch (e) { /* 无痕模式忽略 */ }

/* 当前正按组合方式接通的组合（未接通返回 null），与单路/组合视图切换无关 */
function liveComboOf(devId) { const k = S.comboLive[devId]; return k ? COMBO[k] : null; }

/* 持久化结构选择与组合接通标记（重启后恢复占用状态） */
function saveComboState() {
  try {
    localStorage.setItem('itech.combo', JSON.stringify(S.combo));
    localStorage.setItem('itech.combolive', JSON.stringify(S.comboLive));
  } catch (e) { /* 忽略 */ }
}

/* 组合输出的接线指引：跳线方式 + 负载接入 + 端子示意图 */
const WIRE_GUIDE = {
  s12: {
    label: 'CH1+CH2 串联', cap: '总电压上限 60V · 最大电流 3A',
    jumpers: ['CH1 负极(−) —跳线— CH2 正极(+)（1 根短接排）'],
    load: ['CH1 正极(+) → 负载正极', 'CH2 负极(−) → 负载负极'],
    note: '串联后总电压 = 两路设定之和（软件自动对半分压），电流取各路较小值，注意 3A 上限。',
  },
  p12: {
    label: 'CH1∥CH2 并联', cap: '电压上限 30V · 最大电流 6A',
    jumpers: ['CH1 正极(+) —跳线— CH2 正极(+)', 'CH1 负极(−) —跳线— CH2 负极(−)（共 2 根短接排）'],
    load: ['负载正极/负极接在 CH1（或 CH2）的正负极即可（两端已并联）'],
    note: '并联后两路电压保持一致（软件自动同步设定），总电流 = 两路之和（软件自动对半分配）。',
  },
  s13: {
    label: 'CH1+CH3 串联', cap: '总电压上限 35V · 最大电流 3A',
    jumpers: ['CH1 负极(−) —跳线— CH3 正极(+)（1 根短接排）'],
    load: ['CH1 正极(+) → 负载正极', 'CH3 负极(−) → 负载负极'],
    note: 'CH3 仅 5V 量程：设定总电压时 30V 通道吃满、余量给 CH3，超过 35V 会被拒绝。',
  },
  s23: {
    label: 'CH2+CH3 串联', cap: '总电压上限 35V · 最大电流 3A',
    jumpers: ['CH2 负极(−) —跳线— CH3 正极(+)（1 根短接排）'],
    load: ['CH2 正极(+) → 负载正极', 'CH3 负极(−) → 负载负极'],
    note: 'CH3 仅 5V 量程：设定总电压时 30V 通道吃满、余量给 CH3，超过 35V 会被拒绝。',
  },
};

const WIRE_COLS = { 1: 150, 2: 250, 3: 350 };   // 通道列 x（每通道竖放：上 + 下 −）
const WIRE_PY = 56, WIRE_NY = 116;               // + 行 / − 行 y

function wireSvg(mode) {
  const chs = COMBO[mode].chs;
  const has = c => chs.includes(c);
  const JUMPER = {
    s12: ['M150 116 L250 56'],
    p12: ['M150 56 L250 56', 'M150 116 L250 116'],
    s13: ['M150 116 L350 56'],
    s23: ['M250 116 L350 56'],
  };
  const LOADLINE = {
    s12: [['pos', 150, 56, 230], ['neg', 250, 116, 290]],
    p12: [['pos', 150, 56, 230], ['neg', 150, 116, 290]],
    s13: [['pos', 150, 56, 230], ['neg', 350, 116, 290]],
    s23: [['pos', 250, 56, 230], ['neg', 350, 116, 290]],
  };
  let sv = `<svg class="wire-svg" viewBox="0 0 520 230" width="520" height="230">`;
  // 端子排底板（横条：上排 + 下排 −）
  sv += `<rect x="120" y="36" width="290" height="34" rx="8" class="wt-panel"/>`;
  sv += `<rect x="120" y="96" width="290" height="34" rx="8" class="wt-panel"/>`;
  for (const c of [1, 2, 3]) {
    const x = WIRE_COLS[c], used = has(c), dim = used ? '' : ' dim';
    sv += `<text x="${x}" y="30" text-anchor="middle" class="wt-lab${dim}">CH${c}</text>`;
    sv += `<circle cx="${x}" cy="${WIRE_PY}" r="13" class="wt-p${dim}"/><text x="${x}" y="${WIRE_PY + 4}" class="wt-t${dim}">+</text>`;
    sv += `<circle cx="${x}" cy="${WIRE_NY}" r="13" class="wt-n${dim}"/><text x="${x}" y="${WIRE_NY + 4}" class="wt-t${dim}">−</text>`;
  }
  // 跳线（橙，画在端子之上）
  (JUMPER[mode] || []).forEach(d => { sv += `<path d="${d}" class="wt-jump"/>`; });
  // 到负载的引线（从端子垂直下引到负载框）
  LOADLINE[mode].forEach(([pol, x, y, lx]) => {
    sv += `<path d="M${x} ${y + 14} V 196 H ${lx}" class="wt-${pol}"/>`;
  });
  sv += `<rect x="200" y="196" width="120" height="30" rx="7" class="wt-loadbox"/>`;
  sv += `<text x="230" y="215" text-anchor="middle" class="wt-loadtxt">＋ 负载 −</text>`;
  sv += `</svg>`;
  return sv;
}

let wireCtx = null;   // 当前接线指引上下文 {mode, devId}

/* 警示条：各成员通道实时输出状态；正在输出的通道带"关闭"按钮 */
function wireWarnHtml(mode, devId) {
  const st = STATUS && STATUS.devices.find(d => d.id === devId);
  const items = COMBO[mode].chs.map(c => {
    const ch = st && st.channels[c];
    const on = !!(ch && ch.on);
    const state = on ? `输出中 ${Number(ch.v).toFixed(2)}V / ${Number(ch.i).toFixed(3)}A` : '未输出';
    return `<span class="wire-warn-item">CH${c}（${state}）${
      on ? `<button class="wire-off-btn" data-wire-off="${c}" title="关闭 CH${c} 输出">关闭</button>` : ''
    }</span>`;
  }).join('');
  return `<div class="wire-warn">`
    + `<div>开启组合输出时，以下成员通道的<b>原有输出会先被关闭</b>，随后组合输出开启；未参与组合的通道不受影响。</div>`
    + `<div class="wire-warn-list">${items}</div>`
    + `</div>`;
}

function showWireGuide(mode, devId) {
  const g = WIRE_GUIDE[mode];
  if (!g) return;
  wireCtx = { mode, devId };
  $('#wire-title').textContent = `组合输出 · ${g.label} 接线指引`;
  const steps = [
    '确认输出处于 OFF 状态（接线必须在输出关闭时进行）',
    ...g.jumpers.map(j => `跳线短接：${j}`),
    ...g.load.map(l => `负载接入：${l}`),
    `确认组合能力：${g.cap}`,
  ];
  $('#wire-body').innerHTML = `
    <div class="wire-legend">
      <span><i class="lg-jump"></i>跳线短接排</span>
      <span><i class="lg-pos"></i>正极引线</span>
      <span><i class="lg-neg"></i>负极引线</span>
    </div>
    ${wireSvg(mode)}
    <ol class="wire-steps">${steps.map(t => `<li>${t}</li>`).join('')}</ol>
    ${wireWarnHtml(mode, devId)}
    <p class="wire-note">⚠ ${g.note} 跳线排请选用能承受 3A 以上的短接排/粗导线。</p>`;
  $('#wire-mask').style.display = 'flex';
}

/* 单路卡上开启被组合占用的通道：提示需先关闭组合输出；确认后关闭组合并按单路开启该通道 */
let comboOffCtx = null;   // {devId, mode, chs}
function showComboOffDialog(devId, live, chs) {
  comboOffCtx = { devId, mode: S.comboLive[devId], chs: (chs || []).slice() };
  const names = live.chs.map(c => 'CH' + c).join('、');
  const want = (chs || []).map(c => 'CH' + c).join('、');
  $('#combooff-msg').textContent =
    `${names} 正作为「${live.label}」组合输出中，无法单独开启。`
    + `确认后将关闭该组合输出（接线可保留，仅关闭输出），并按单路开启 ${want}。`;
  $('#combooff-mask').style.display = 'flex';
}


/* 逻辑输出列表：独立=三路；组合=组合路 + 剩余独立路 */
function logicalOutputs(devId) {
  const m = comboMeta(devId);
  if (!m) {
    return [
      { id: 'ch1', label: 'CH1', chs: [1], maxV: 30, maxI: 3 },
      { id: 'ch2', label: 'CH2', chs: [2], maxV: 30, maxI: 3 },
      { id: 'ch3', label: 'CH3', chs: [3], maxV: 5, maxI: 3 },
    ];
  }
  const [maxV, maxI] = COMBO_LIMITS[S.combo[devId]];
  const rest = [1, 2, 3].filter(c => !m.chs.includes(c));
  return [
    { id: 'c' + m.chs.join(''), label: m.label, combo: m, mode: S.combo[devId], chs: m.chs.slice(), maxV, maxI },
    ...rest.map(c => ({ id: 'ch' + c, label: 'CH' + c, chs: [c], maxV: c === 3 ? 5 : 30, maxI: 3 })),
  ];
}

/* 一行历史采样（h.devs[devId]）在某个逻辑输出上的 U/I/P */
function combinedPoint(dp, o) {
  dp = dp || {};
  if (!o.combo) {
    const a = dp['ch' + o.chs[0]];
    return a ? [a[0], a[1], a[2]] : [null, null, null];
  }
  const A = dp['ch' + o.combo.chs[0]], B = dp['ch' + o.combo.chs[1]];
  if (!A || !B) return [null, null, null];
  return o.combo.series
    ? [A[0] + B[0], Math.min(A[1], B[1]), A[2] + B[2]]
    : [A[0], A[1] + B[1], A[2] + B[2]];
}

function histPayload(h, devId) {
  return (h && h.devs && h.devs[devId]) || {};
}

/* 通道卡实时值（来自设备 channels 状态而非 history） */
function cardPoint(p, o) {
  const g = c => p.channels[c] || { v: 0, i: 0, p: 0 };
  if (!o.combo) {
    const d = g(o.chs[0]);
    return [d.v, d.i, d.p];
  }
  const A = g(o.combo.chs[0]), B = g(o.combo.chs[1]);
  return o.combo.series
    ? [A.v + B.v, Math.min(A.i, B.i), A.p + B.p]
    : [A.v, A.i + B.i, A.p + B.p];
}

/* 通道卡设定值显示：串联=Σvset/同 iset；并联=同 vset/Σiset */
function cardSetpoints(p, o) {
  const g = c => p.channels[c] || { vset: 0, iset: 0 };
  if (!o.combo) {
    const d = g(o.chs[0]);
    return [d.vset, d.iset];
  }
  const A = g(o.combo.chs[0]), B = g(o.combo.chs[1]);
  return o.combo.series ? [A.vset + B.vset, A.iset] : [A.vset, A.iset + B.iset];
}

const V_PRESETS = [1.8, 3.3, 5, 8, 12, 15, 20, 24];

/* 限流滑动条刻度：每 1A 一个小竖条（滑块从 0.1A 到 maxI） */
function iSliderTicks(maxI) {
  const lo = 0.1, span = Math.max(maxI - lo, 1e-9);
  let h = '';
  for (let v = 1; v <= maxI + 1e-9; v++) {
    h += `<i style="left:${(((v - lo) / span) * 100).toFixed(2)}%"></i>`;
  }
  return h;
}

function cardHtml(o) {
  const pop = '<div class="v-presets">'
    + V_PRESETS.filter(v => v <= o.maxV)
      .map(v => `<button type="button" data-v="${v}">${v}</button>`).join('')
    + '</div>';
  const occupy = o.combo
    ? '<span class="occupy-tag" hidden title="成员通道正在独立输出，尚未按组合方式接通">占用</span>'
    : '<span class="occupy-tag" hidden title="该通道正作为已接通组合输出的成员被占用，需先关闭组合输出">占用</span>';
  return `<div class="ch${o.combo ? ' combo' : ''}" data-chs="${o.chs.join(',')}">
    <div class="ch-head"><span class="ch-name">${o.label}</span>
      <span style="flex:1 1 auto"></span>${occupy}
      <label class="switch xl" title="输出开关"><input type="checkbox" data-out><span></span></label></div>
    <div class="readout">
      <div class="big"><span class="val" data-k="v">0.000</span><span class="unit">V</span></div>
      <div class="big"><span class="val" data-k="i">0.000</span><span class="unit">A</span></div>
      <div class="big"><span class="val" data-k="p">0.00</span><span class="unit">W</span></div>
    </div>
    <div class="setters">
      <label class="v-field"><span>电压设定</span><input type="number" data-set="v" step="0.01" min="0" max="${o.maxV}">${pop}<i class="u">V</i></label>
      <label class="i-field"><span>限流</span><input type="number" data-set="i" step="0.01" min="0" max="${o.maxI}"><i class="u">A</i>
        <div class="i-slider" title="拖动调整限流（每档 0.1A），也可以直接在上面的输入框里手输">
          <input type="range" data-irange min="0.1" max="${o.maxI}" step="0.1" aria-label="限流滑动条">
          <div class="i-ticks" aria-hidden="true">${iSliderTicks(o.maxI)}</div>
          <div class="i-slider-scale"><span>0.1A</span><span>${o.maxI}A</span></div>
        </div>
      </label>
    </div>
    <div class="ch-foot"><span>${o.maxV}V/${o.maxI}A</span></div>
  </div>`;
}

/* ------------------------------------------------------------------ */
/* 请求                                                               */
/* ------------------------------------------------------------------ */
async function api(path, body) {
  const opt = body === undefined
    ? { method: 'GET' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const res = await fetch(path, opt);
  let data = {};
  try { data = await res.json(); } catch (e) { /* 忽略 */ }
  if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

let toastTimer = null;
function toast(msg, isErr = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isErr ? 6000 : 3400);
}

/* ------------------------------------------------------------------ */
/* 绘图                                                               */
/* ------------------------------------------------------------------ */
function niceNum(range, round) {
  if (range <= 0 || !isFinite(range)) return 1;
  const exp = Math.floor(Math.log10(range));
  const f = range / Math.pow(10, exp);
  let nf;
  if (round) nf = f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10;
  else nf = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return nf * Math.pow(10, exp);
}

function makeTicks(min, max, count = 5) {
  if (!isFinite(min) || !isFinite(max)) { min = 0; max = 1; }
  if (max - min < 1e-9) { max = min + 1; }
  const raw = (max - min) / Math.max(1, count - 1);
  const step = niceNum(raw, true);
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const vals = [];
  for (let v = lo; v <= hi + step * 0.5; v += step) vals.push(+v.toFixed(10));
  return { lo, hi, vals, step };
}

/* 按可用高度选刻度密度：间距小于 gapPx 就减一档，避免三段落里只剩两个数 */
function fitTicks(maxVal, ph, gapPx) {
  let best = null;
  for (let c = 6; c >= 3; c--) {
    const t = makeTicks(0, maxVal, c);
    const span = t.hi - t.lo;
    const px = span > 0 ? ph * t.step / span : ph;
    if (px >= (gapPx || 26)) { best = t; break; }
    best = t;
  }
  return best || makeTicks(0, maxVal, 3);
}

function fmt(v, step) {
  const a = Math.abs(v);
  if (a >= 1000) return v.toFixed(0);
  if (step >= 1) return v.toFixed(0);
  if (step >= 0.1) return v.toFixed(1);
  if (step >= 0.01) return v.toFixed(2);
  if (step >= 0.001) return v.toFixed(3);
  // 更小的步长（mA/µA 级电流轴等）：按步长量级给足位数，再去掉尾零
  // （与功率等大步长标签风格一致，都不补 0）
  const d = Math.min(6, Math.max(3, 1 - Math.floor(Math.log10(step))));
  return v.toFixed(d).replace(/(\.\d{3}\d*?)0+$/, '$1');
}

/* 格线反算标签专用：值不是刻度步长的整数倍（按格线高度反算），
   位数取"相邻标签至少差 1 位"（ceil(-log10(step))+1），固定位数去歧义 */
function fmtPrec(v, step) {
  const a = Math.abs(v);
  if (a >= 1000) return v.toFixed(0);
  if (!isFinite(step) || step <= 0) return fmt(v, 0.001);
  const d = Math.min(7, Math.max(3, Math.ceil(-Math.log10(step)) + 1));
  return v.toFixed(d);
}

/* ------------------------------------------------------------------ */
/* 绘图：分条小多图 —— 每段一种物理量，共享一根时间轴                   */
/* ------------------------------------------------------------------ */
function plot(canvas, cfg) {
  const pal = themePal();
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const W = Math.round(rect.width);
  const H = Math.round(rect.height);
  if (W < 60 || H < 60) return null;
  if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  const xs = cfg.xs || [];
  const panels = (cfg.panels || []).filter(p => p && p.series && p.series.length);
  if (!panels.length || xs.length < 2) return null;

  const n = panels.length;
  const anyRight = panels.some(p => p.series.some(s => s.axis === 'right'));
  const anyR2 = panels.some(p => p.series.some(s => s.axis === 'right2'));
  const padL = 42;
  // 右侧只有一列刻度（功率上/电流下同列左对齐），64px 足够 8 位数字
  const padR = (anyRight || anyR2) ? 64 : 10;
  const padT = 16;   // 顶部留白放轴单位，避免与最上面的刻度值重叠
  const padB = 18;
  const gap = cfg.gap != null ? cfg.gap : 12;
  const band = 13;
  const pw = W - padL - padR;
  const ph = (H - padT - padB - band * n - gap * (n - 1)) / n;
  if (pw < 50 || ph < 20) return null;

  const xmin = xs[0];
  const xmax = xs[xs.length - 1];
  const xSpan = Math.max(xmax - xmin, 1e-9);
  const X = v => padL + (v - xmin) / xSpan * pw;
  const xt = makeTicks(xmin, xmax, Math.max(2, Math.min(8, Math.round(pw / 92))));
  const bottomY = padT + n * band + n * ph + gap * (n - 1);
  const stride = Math.max(1, Math.ceil(xs.length / Math.max(240, pw * 2)));

  ctx.font = '11.5px "JetBrains Mono", Consolas, monospace';
  ctx.textBaseline = 'middle';

  // 贯通竖格线
  ctx.strokeStyle = pal.grid;
  ctx.lineWidth = 1;
  xt.vals.forEach(v => {
    if (v < xmin - 1e-9 || v > xmax + 1e-9) return;
    const x = Math.round(X(v)) + 0.5;
    ctx.beginPath();
    ctx.moveTo(x, padT + band - 4);
    ctx.lineTo(x, bottomY);
    ctx.stroke();
  });

  // 轴单位：画在绘图区上缘之外（padT-4），与刻度值完全分离
  // 右侧功率/电流刻度合并为一列，单位也随之合并（如 "A/W"）
  const units = cfg.units || {};
  const rUnits = [(units.r && anyRight) ? units.r : '', (units.r2 && anyR2) ? units.r2 : '']
    .filter(Boolean).join('/');
  if (units.l || rUnits) {
    ctx.fillStyle = pal.unit;
    ctx.font = '10.5px "JetBrains Mono", Consolas, monospace';
    if (units.l) { ctx.textAlign = 'right'; ctx.fillText(units.l, padL - 6, padT - 4); }
    if (rUnits) { ctx.textAlign = 'left'; ctx.fillText(rUnits, padL + pw + 7, padT - 4); }
    ctx.font = '11.5px "JetBrains Mono", Consolas, monospace';
  }

  const geoms = [];
  panels.forEach((p, idx) => {
    const labelY = padT + idx * (band + ph + gap);
    const y0 = labelY + band;
    const left = p.series.filter(s => s.axis !== 'right' && s.axis !== 'right2');
    const right = p.series.filter(s => s.axis === 'right');
    const r2 = p.series.filter(s => s.axis === 'right2');

    const maxOf = arr => {
      let mx = -Infinity;
      arr.forEach(s => s.vals.forEach(v => {
        if (v != null && isFinite(v) && v > mx) mx = v;
      }));
      return isFinite(mx) && mx > 0 ? mx : 1;
    };
    const yT = y0 + 5;
    const yB = y0 + ph - 5;
    const spanY = yB - yT;
    // 统一格线系统：三轴共用 N 段格线，各轴量程 = N × 整数步长（1/2/2.5/5×10ⁿ）
    // → 电压/电流/功率的刻度值都是整齐值，且全部精确落在同一条格线上。
    // 每段不小于 30px：右侧功率(上)/电流(下)标签错开 18px 后仍留足间距
    const N = Math.max(2, Math.min(6, Math.round(spanY / 30)));
    const niceStep = maxV => {
      const raw = (maxV > 0 ? maxV : 1) / N;
      const mag = Math.pow(10, Math.floor(Math.log10(raw)));
      const r = raw / mag;
      const m = r <= 1 ? 1 : r <= 2 ? 2 : r <= 2.5 ? 2.5 : r <= 5 ? 5 : 10;
      return m * mag;
    };
    const mk = step => ({
      lo: 0, hi: step * N, step,
      vals: Array.from({ length: N + 1 }, (_, k) => step * k),
    });
    const lt = mk(niceStep(cfg.ymax > 0 ? cfg.ymax : maxOf(left) * 1.16));
    const rt = mk(niceStep(maxOf(right) * 1.16));
    const r2t = r2.length ? mk(niceStep(maxOf(r2) * 1.16)) : null;
    const LY = v => yB - (v - lt.lo) / (lt.hi - lt.lo) * spanY;
    const RY = v => yB - (v - rt.lo) / (rt.hi - rt.lo) * spanY;
    const R2Y = r2t ? v => yB - (v - r2t.lo) / (r2t.hi - r2t.lo) * spanY : RY;

    if (p.label) {
      ctx.fillStyle = pal.label;
      ctx.textAlign = 'left';
      ctx.font = '10.5px "JetBrains Mono", Consolas, monospace';
      ctx.fillText(p.label, padL + 1, labelY + 6.5);
      ctx.font = '11.5px "JetBrains Mono", Consolas, monospace';
    }
    if (p.ru) {
      ctx.fillStyle = pal.unit;
      ctx.textAlign = 'right';
      ctx.font = '10.5px "JetBrains Mono", Consolas, monospace';
      ctx.fillText(p.ru, padL + pw, labelY + 6.5);
      ctx.font = '11.5px "JetBrains Mono", Consolas, monospace';
    }

    // 横格线（按左轴格线 y）+ 左刻度
    ctx.strokeStyle = pal.hline;
    ctx.lineWidth = 1;
    ctx.fillStyle = p.lc || pal.label;
    ctx.textAlign = 'right';
    lt.vals.forEach(v => {
      const y = Math.round(LY(v)) + 0.5;
      if (y < yT - 2 || y > yB + 2) return;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + pw, y);
      ctx.stroke();
      ctx.fillText(fmt(v, lt.step), padL - 6, y);
    });
    // 右侧刻度与格线严格对齐：同一列（x=padL+pw+7 左对齐），
    // 右侧刻度：统一格线系统下刻度值全部落在格线上（与格线 y 严格对齐），
    // 同列左对齐；同一条格线上功率标签在上（-9）、电流标签在下（+9）
    if (right.length || r2.length) {
      const curYs = [];
      const powYs = [];
      if (right.length) {
        rt.vals.forEach(v => {
          const y = Math.round(RY(v));
          if (y >= yT - 2 && y <= yB + 2) curYs.push([v, y]);
        });
      }
      if (r2.length) {
        r2t.vals.forEach(v => {
          const y = Math.round(R2Y(v));
          if (y >= yT - 2 && y <= yB + 2) powYs.push([v, y]);
        });
      }
      // 右缘短指示杠：每条格线一根、正对格线 y，中性色（非橙非青），
      // 功率(上)/电流(下)两个数值以它为界对读；不再用两色杠以免位置脱离虚线
      ctx.lineWidth = 1;
      lt.vals.forEach(v => {
        const y = Math.round(LY(v));
        if (y < yT - 2 || y > yB + 2) return;
        ctx.strokeStyle = pal.label;
        ctx.beginPath();
        ctx.moveTo(padL + pw - 4, y + 0.5);
        ctx.lineTo(padL + pw, y + 0.5);
        ctx.stroke();
      });
      ctx.textAlign = 'left';
      powYs.forEach(([v, y]) => {
        ctx.fillStyle = p.wc || pal.label;
        ctx.fillText(fmt(v, r2t.step), padL + pw + 7, y - 9);
      });
      curYs.forEach(([v, y]) => {
        ctx.fillStyle = p.rc || pal.label;
        ctx.fillText(fmt(v, rt.step), padL + pw + 7, y + 9);
      });
    }

    // 边框
    ctx.strokeStyle = pal.frame;
    ctx.beginPath();
    ctx.moveTo(padL + 0.5, y0);
    ctx.lineTo(padL + 0.5, y0 + ph);
    ctx.lineTo(padL + pw, y0 + ph);
    ctx.stroke();

    // 曲线
    p.series.forEach(s => {
      const YF = s.axis === 'right' ? RY : s.axis === 'right2' ? R2Y : LY;
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.width || 1.6;
      if (s.dash) ctx.setLineDash(s.dash);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < xs.length; i += stride) {
        const v = s.vals[i];
        if (v == null || !isFinite(v)) { started = false; continue; }
        const x = X(xs[i]);
        const y = YF(v);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.setLineDash([]);
    });

    geoms.push({ p, LY, RY, R2Y });
  });

  // 横轴刻度（底部）
  ctx.fillStyle = '#657383';
  ctx.textAlign = 'center';
  const xUnit = cfg.xUnit || ' s';
  xt.vals.forEach(v => {
    const x = X(v);
    if (x < padL - 1 || x > padL + pw + 1) return;
    const label = fmt(v, xt.step) + xUnit;
    const tw = ctx.measureText(label).width;
    if (x - tw / 2 < padL - 14 || x + tw / 2 > padL + pw + 20) return;
    ctx.fillText(label, x, bottomY + 9);
  });

  return { ctx, W, H, padL, pw, X, xs, xmin, xmax, top: padT + band - 4, bottom: bottomY, geoms };
}

/* 十字线：竖直游标 + 各段交点；box 为真时才画读数框 */
/* 画布主题色板：随 html.light 切换 */
function themePal() {
  return document.documentElement.classList.contains('light') ? {
    grid: '#e4eaf1',        // 贯通竖格线
    unit: '#8393a4',        // 轴单位
    label: '#5b6b7c',       // 段标签 / 刻度辅色
    tick: '#5b6b7c',        // 刻度数字（按轴色着色时仍用轴色）
    hline: '#e0e7ef',       // 横格线
    frame: '#cfd9e4',       // 图区边框
    dotRing: '#ffffff',     // 数据点描边
    cursorBg: 'rgba(255, 255, 255, .97)',
    cursorLine: '#b9c8d8',
    cursorTime: '#5b6b7c',
    cursorName: '#7c8c9c',
    cursorRow: '#5b6b7c',
    cursorVal: '#1d2733',
  } : {
    grid: '#141d27', unit: '#657383', label: '#8fa0b3', tick: '#657383',
    hline: '#1a2531', frame: '#1e2836', dotRing: '#0a0e13',
    cursorBg: 'rgba(10, 14, 19, .95)', cursorLine: '#26364a',
    cursorTime: '#8b9db0', cursorName: '#5d6f82', cursorRow: '#7e8fa1', cursorVal: '#dbe7f3',
  };
}

function drawCursor(g, idx, box) {
  const pal = themePal();
  if (!g || idx < 0 || idx >= g.xs.length) return;
  const ctx = g.ctx;
  const x = g.X(g.xs[idx]);

  ctx.save();
  ctx.strokeStyle = 'rgba(126, 160, 196, .5)';
  ctx.setLineDash([3, 3]);
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(Math.round(x) + 0.5, g.top);
  ctx.lineTo(Math.round(x) + 0.5, g.bottom);
  ctx.stroke();
  ctx.setLineDash([]);

  g.geoms.forEach(({ p, LY, RY, R2Y }) => {
    p.series.forEach(s => {
      const v = s.vals[idx];
      if (v == null || !isFinite(v)) return;
      const y = (s.axis === 'right' ? RY : s.axis === 'right2' ? R2Y : LY)(v);
      ctx.beginPath();
      ctx.arc(x, y, 3.1, 0, Math.PI * 2);
      ctx.fillStyle = s.color;
      ctx.fill();
      ctx.strokeStyle = pal.dotRing;
      ctx.lineWidth = 1.6;
      ctx.stroke();
    });
  });

  if (!box) { ctx.restore(); return; }

  // 读数框
  const names = (g.geoms[0] && g.geoms[0].p.names) || [];
  const cols = Math.max(1, names.length);
  const rowH = 15;
  const colW = 54;
  const labW = 30;
  const padX = 8;
  const bw = padX * 2 + labW + colW * cols;
  const bh = rowH * (g.geoms.length + 2) + 6;
  let bx = x < g.padL + g.pw / 2 ? x + 14 : x - bw - 14;
  if (bx < 4) bx = x + 14;
  if (bx + bw > g.W - 4) bx = Math.max(4, x - bw - 14);
  const by = g.top + 2;

  ctx.beginPath();
  const r = 6;
  ctx.moveTo(bx + r, by);
  ctx.arcTo(bx + bw, by, bx + bw, by + bh, r);
  ctx.arcTo(bx + bw, by + bh, bx, by + bh, r);
  ctx.arcTo(bx, by + bh, bx, by, r);
  ctx.arcTo(bx, by, bx + bw, by, r);
  ctx.closePath();
  ctx.fillStyle = pal.cursorBg;
  ctx.fill();
  ctx.strokeStyle = pal.cursorLine;
  ctx.lineWidth = 1;
  ctx.stroke();

  ctx.font = '10.5px "JetBrains Mono", Consolas, monospace';
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'left';
  ctx.fillStyle = pal.cursorTime;
  ctx.fillText(g.xs[idx].toFixed(1) + ' s', bx + padX, by + 7 + rowH * 0.5);

  ctx.fillStyle = pal.cursorName;
  names.forEach((nm, i) => {
    ctx.fillStyle = g.geoms[0].p.series[i] ? g.geoms[0].p.series[i].color : pal.cursorName;
    ctx.fillText(nm, bx + padX + labW + colW * i, by + 7 + rowH * 1.5);
  });

  g.geoms.forEach(({ p }, ri) => {
    const yy = by + 7 + rowH * (ri + 2) + rowH * 0.5;
    ctx.fillStyle = pal.cursorRow;
    ctx.fillText((p.label || '').split(' ')[0], bx + padX, yy);
    ctx.fillStyle = pal.cursorVal;
    p.series.forEach((s, ci) => {
      const v = s.vals[idx];
      // 高精度：电压/电流/功率各按量纲取位（fmtV/fmtI/fmtP 小值保留 3 位有效数字）
      const t = v == null || !isFinite(v) ? '—'
        : (ci === 0 ? fmtV(v) : ci === 1 ? fmtI(v) : fmtP(v));
      ctx.fillText(t, bx + padX + labW + colW * ci, yy);
    });
  });

  ctx.restore();
}

/* ------------------------------------------------------------------ */
/* 视图 / 导航                                                         */
/* ------------------------------------------------------------------ */
function deviceState(meta) {
  if (meta && meta.error) return { cls: 'err', text: '通信异常' };
  if (meta && meta.connected && meta.sim) return { cls: 'sim', text: '模拟中' };
  if (meta && meta.connected) return { cls: 'on', text: '已连接' };
  return { cls: '', text: '未连接' };
}

function curDev() {
  return STATUS ? STATUS.devices.find(d => d.id === S.view) : null;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* 侧栏仪器条目 */
function devEntryHtml(d) {
  // 副行: 紧凑规格 (侧栏窄, 完整信息在 title 提示里)
  let spec, tip;
  if (d.role === 'power') {
    const ch = (d.channels && Object.keys(d.channels).length) || 3;
    spec = `${ch}通道 · 30V/3A`;
    tip = `${ch} 通道直流电源 · CH1/CH2 30V/3A · CH3 5V/3A`;
  } else if (d.role === 'scope') {
    spec = '2通道 · 100MHz · USB';
    tip = '双通道数字示波器 · USB (USBTMC) 直连 · 需已绑定 WinUSB 驱动';
  } else if (d.range) {
    spec = `${d.range.max_v}V ${d.range.max_i}A ${d.range.max_p}W`;
    tip = `直流电子负载 · 量程 ${d.range.max_v}V / ${d.range.max_i}A / ${d.range.max_p}W · CC/CV/CR/CW`;
  } else {
    spec = ''; tip = '';
  }
  return `<button type="button" class="dev" data-dev="${d.id}" data-role="${d.role}" draggable="true" title="${tip}<br>点击打开视图，拖动可调整顺序">
    <span class="dev-ico">${d.role === 'power' ? 'P' : (d.role === 'scope' ? 'S' : 'L')}</span>
    <span class="dev-txt">
      <b><span class="dev-name">${escapeHtml(d.name)}</span><i class="dev-model">${d.model}</i></b>
      <em>${spec}</em>
    </span>
    <span class="dev-state"><i class="dot"></i><s>未连接</s></span>
    <span class="dev-del" data-del="${d.id}" title="从清单删除该仪器">×</span>
  </button>`;
}
function bindDelBadge(d) {
  let timer = null;
  const dev = d.closest('.dev');
  const reset = () => { d.classList.remove('arm'); d.textContent = '×'; dev.classList.remove('armed'); };
  d.onclick = async ev => {
    ev.stopPropagation();
    if (!d.classList.contains('arm')) {
      d.classList.add('arm');
      d.textContent = '删除';
      dev.classList.add('armed');
      timer = setTimeout(reset, 2600);
      return;
    }
    clearTimeout(timer);
    reset();
    try { await api('/api/instrument/remove', { dev: d.dataset.del }); toast('已从清单删除仪器'); }
    catch (e) { toast(e.message, true); }
  };
  // 鼠标移出仪器条目即取消删除（iOS 通知式）
  dev.addEventListener('mouseleave', () => { if (dev.classList.contains('armed')) { clearTimeout(timer); reset(); } });
}

/* 侧栏仪器条目拖动排序 */
function bindDevDrag(el) {
  el.addEventListener('dragstart', ev => {
    el.classList.add('dragging');
    ev.dataTransfer.effectAllowed = 'move';
    try { ev.dataTransfer.setData('text/plain', el.dataset.dev); } catch (e) { /* 忽略 */ }
  });
  el.addEventListener('dragend', () => {
    el.classList.remove('dragging');
    $$('#dev-list .dev').forEach(x => x.classList.remove('drop-above', 'drop-below'));
  });
  el.addEventListener('dragover', ev => {
    const from = document.querySelector('#dev-list .dev.dragging');
    if (!from || from === el) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = 'move';
    const r = el.getBoundingClientRect();
    const below = ev.clientY > r.top + r.height / 2;
    el.classList.toggle('drop-above', !below);
    el.classList.toggle('drop-below', below);
  });
  el.addEventListener('dragleave', () => el.classList.remove('drop-above', 'drop-below'));
  el.addEventListener('drop', async ev => {
    ev.preventDefault();
    const r = el.getBoundingClientRect();
    const below = ev.clientY > r.top + r.height / 2;
    el.classList.remove('drop-above', 'drop-below');
    const fromEl = document.querySelector('#dev-list .dev.dragging');
    if (!fromEl || fromEl === el || !STATUS) return;
    const from = fromEl.dataset.dev, to = el.dataset.dev;
    const ids = STATUS.devices.map(d => d.id).filter(i => i !== from);
    const idx = ids.indexOf(to);
    ids.splice(below ? idx + 1 : idx, 0, from);
    try { await api('/api/instrument/reorder', { ids }); toast('已调整仪器顺序'); }
    catch (e) { toast(e.message, true); }
  });
}

let navStamp = '';
function renderNav(st) {
  const list = $('#dev-list');
  const stamp = st.devices.map(d => `${d.id}:${d.model}:${d.name}:${d.connected ? 1 : 0}${d.sim ? 's' : ''}`).join('|');
  if (navStamp !== stamp) {
    navStamp = stamp;
    list.innerHTML = st.devices.map(devEntryHtml).join('');
    $$('#dev-list .dev').forEach(el => {
      el.onclick = () => setView(el.dataset.dev);
      bindDevDrag(el);
    });
    $$('#dev-list .dev-del').forEach(bindDelBadge);
    st.devices.forEach(d => {
      if (!S.cfg[d.id]) S.cfg[d.id] = { port: '', baud: 0 };
      // 已连接设备: 用后端报告的实际端口/波特率同步显示 (sim 除外)
      if (d.connected && !d.sim && d.port) {
        S.cfg[d.id].port = d.port;
        if (d.baud) S.cfg[d.id].baud = d.baud;
      }
      if (S.loadMode[d.id] == null) S.loadMode[d.id] = 'CC';
      if (S.combo[d.id] == null) S.combo[d.id] = 'none';
      if (S.comboLive[d.id] == null) S.comboLive[d.id] = null;
    });
    if (S.view !== 'sweep' && !st.devices.some(d => d.id === S.view)) {
      setView(st.devices.length ? st.devices[0].id : 'sweep');
    }
  }
  st.devices.forEach(d => {
    const el = list.querySelector(`.dev[data-dev="${d.id}"]`);
    if (!el) return;
    const s = deviceState(d);
    // 保留 armed（删除确认中），避免 700ms 轮询重建 className 时丢失
    el.className = 'dev' + (el.classList.contains('armed') ? ' armed' : '')
      + (S.view === d.id ? ' sel' : '') + (s.cls ? ' ' + s.cls : '');
    el.querySelector('.dev-state s').textContent = s.text;
  });

  // 扫描导航状态
  const nav = $('.dev[data-role="sweep"]');
  if (nav) {
    const sw = st.sweep;
    const pct = sw.total ? Math.round(sw.progress / sw.total * 100) : 0;
    const s = nav.querySelector('.dev-state s');
    if (sw.running) s.textContent = `${pct}%`;
    else if (sw.points.length) s.textContent = '已完成';
    else s.textContent = '就绪';
    nav.classList.toggle('sel', S.view === 'sweep');
    nav.classList.toggle('running', !!sw.running);
    nav.classList.toggle('done', !sw.running && !!sw.points.length);
  }

  $('#pills').innerHTML = st.devices.map(d => {
    const s = deviceState(d);
    return `<div class="pill ${s.cls}"><span class="dot"></span>${escapeHtml(d.name)} <b>${s.text}</b></div>`;
  }).join('');
}

function setView(id) {
  const dev = STATUS ? STATUS.devices.find(d => d.id === id) : null;
  if (id !== 'sweep' && !dev) return;
  const changed = S.view !== id;
  S.view = id;

  $$('.view').forEach(v => v.classList.toggle('active', v.dataset.view === id));
  $$('.dev').forEach(el => el.classList.toggle('sel',
    el.dataset.dev === id || (id === 'sweep' && el.dataset.role === 'sweep')));

  const isDev = !!dev;
  $('#dev-cfg').style.display = isDev ? '' : 'none';
  $('#link-cfg').style.display = isDev ? 'none' : '';
  $('#ttl-hint').style.display = isDev ? '' : 'none';

  if (isDev) {
    $('#cfg-title').textContent = `${dev.name} · ${dev.model} · 连接设置`;
    const mf = $('#dev-model-field');
    mf.style.display = dev.role === 'load' ? '' : 'none';
    // 示波器走 USB, 没有串口/波特率可选项
    const isUsb = dev.role === 'scope';
    const pf = $('#port-field');
    const bf = $('#baud-field');
    const sf = $('#safe-start-field');
    if (pf) pf.style.display = isUsb ? 'none' : '';
    if (bf) bf.style.display = isUsb ? 'none' : '';
    if (sf) sf.style.display = isUsb ? 'none' : '';
    // 串口相关提示与刷新按钮对 USB 示波器无意义
    const hint = $('#ttl-hint');
    const rp = $('#refresh-ports');
    if (hint) hint.style.display = isUsb ? 'none' : '';
    if (rp) rp.style.display = isUsb ? 'none' : '';
    if (dev.role === 'load') {
      const sel = $('#dev-model');
      sel.innerHTML = ((STATUS.models || {}).load || []).map(m => `<option>${m}</option>`).join('');
      sel.value = dev.model;
    }
    S.cfg[id] = S.cfg[id] || { port: '', baud: 0 };
    fillBaudSelect();
    fillPortSelect();
  } else if (STATUS) {
    renderLink(STATUS);
  }

  if (changed) {
    // 视图刚显示出来，等一帧拿到真实尺寸再画
    S.curveStamp = '';
    S.lastSweepKey = '';
    requestAnimationFrame(() => {
      if (!STATUS) return;
      if (isDev) renderCurves(STATUS); else renderSweep(STATUS);
    });
  }
}

/* 联动视图左侧：所有设备在线状态 */
function renderLink(st) {
  const box = $('#link-rows');
  if (!box) return;
  const stamp = st.devices.map(d => d.id + (d.connected ? '1' : '0')).join('|');
  if (box.dataset.stamp !== stamp) {
    box.dataset.stamp = stamp;
    box.innerHTML = st.devices.map(d =>
      `<div class="lk-row" data-lk="${d.id}"><i class="dot"></i>
       <div class="lk-txt"><b>${escapeHtml(d.name)} · ${d.model}</b><em></em></div>
       <button type="button" class="tiny ghost lk-go" data-go="${d.id}">去连接</button></div>`).join('');
    $$('.lk-go', box).forEach(b => { b.onclick = () => setView(b.dataset.go); });
  }
  st.devices.forEach(d => {
    const row = box.querySelector(`.lk-row[data-lk="${d.id}"]`);
    if (!row) return;
    const s = deviceState(d);
    row.className = 'lk-row' + (s.cls ? ' ' + s.cls : '');
    row.querySelector('.lk-txt em').textContent = s.text;
  });
}

/* ------------------------------------------------------------------ */
/* 设备面板（动态 section）                                            */
/* ------------------------------------------------------------------ */
const PX_OPTIONS = [30, 60, 120, 300, 600];
const PY_POWER_OPTIONS = [2, 5, 8, 10, 15, 20, 24, 30];
const PY_LOAD_OPTIONS = [5, 10, 20, 30, 50, 100, 150];

function axisSelectHtml(key, title, opts, unit) {
  return `<label class="ax-ctl">${key.startsWith('p') && key === 'px' || key === 'lx' ? '横轴' : '纵轴'}
    <select data-axis="${key}" title="${title}">
      <option value="0" selected>自动</option>
      ${opts.map(v => `<option value="${v}">${v} ${unit}</option>`).join('')}
    </select>
  </label>`;
}

function powerPanelHtml(d) {
  return `
      <div class="view-head">
        <h2>直流电源 <span class="model">${d.model}</span></h2>
        <span class="badge dev-idn">未连接</span>
        <div class="spacer"></div>
        <div class="combo-line" title="通道联合输出：接线按仪器手册手动完成；切换时受影响的通道会先关断">
          <div class="combo-seg">
            <button type="button" class="seg-btn sel" data-c="none">单路</button>
            <button type="button" class="seg-btn" data-c="combo">组合</button>
          </div>
          <select class="combo-mode-sel" data-combo-mode style="display:none" title="选择组合方式">
            <option value="s12" selected>CH1+CH2 串联</option>
            <option value="p12">CH1∥CH2 并联</option>
            <option value="s13">CH1+CH3 串联</option>
            <option value="s23">CH2+CH3 串联</option>
          </select>
        </div>
        <button class="tiny" data-act="all-on">全部 ON</button>
        <button class="tiny" data-act="all-off">全部 OFF</button>
      </div>

      <div class="ch-grid"></div>

      <div class="power-sum">
        <span>总输出功率</span><b class="sum-total">0.00</b><span>W</span>
        <span class="sep"></span>
        <span>输出中 <b class="oncount">0</b><span class="ontotal"> / 3 路</span></span>
        <span class="combo-info"></span>
      </div>

      <div class="rec-zone">
        <button class="tiny" data-act="rec" title="选择通道与文件后开始记录，结束记录时导出 CSV">开始记录</button>
        <div class="rec-bar" style="display:none"></div>
      </div>

      <div class="curves">
        <div class="curves-head">
          <h3>三通道曲线 · 每通道一图 (U / I / W)</h3>
          <div class="legend">
            <span class="ls"><i class="s-solid" style="border-top-color:#4f9cf9"></i>电压 V</span>
            <span class="ls"><i class="s-solid" style="border-top-color:#2dd4bf"></i>电流 A</span>
            <span class="ls"><i class="s-solid" style="border-top-color:#f0a83c"></i>功率 W</span>
          </div>
          <div class="spacer"></div>
          ${axisSelectHtml('px', '横轴时间窗口：自动=按缓存最长时间显示', PX_OPTIONS, 's')}
          ${axisSelectHtml('py', '纵轴电压满量程：自动=按数据最大值分度；电流/功率轴始终自动', PY_POWER_OPTIONS, 'V')}
          <span class="badge curve-win">最近 0 s</span>
          <button class="tiny ghost" data-act="clear-curves">清空</button>
        </div>
        <div class="curve-row"></div>
        <div class="cell-drag" title="拖动同时调整数据表高度"></div>
        <div class="curve-row table-row"></div>
      </div>`;
}

function loadPanelHtml(d) {
  return `
      <div class="view-head">
        <h2>电子负载 <span class="model model-tag">${d.model}</span></h2>
        <span class="badge dev-idn">未连接</span>
        <div class="spacer"></div>
      </div>

      <div class="load-top">
        <div class="ch load-ch">
          <div class="ch-head">
            <span class="ch-name card-name">电子负载 · ${d.model}</span>
            <label class="switch xl" title="输出开关"><input type="checkbox" data-load-input><span></span></label>
          </div>
          <div class="readout">
            <div class="big"><span class="val rv">0.000</span><span class="unit">V</span></div>
            <div class="big"><span class="val ri">0.000</span><span class="unit">A</span></div>
            <div class="big"><span class="val rp">0.00</span><span class="unit">W</span></div>
          </div>
          <div class="setters">
            <div class="mode-group">
              <button type="button" data-mode="CC" class="sel">CC</button>
              <button type="button" data-mode="CV">CV</button>
              <button type="button" data-mode="CR">CR</button>
              <button type="button" data-mode="CW" title="恒功率 Constant Wattage">CW</button>
            </div>
            <label class="field" style="margin:0">
              <span class="value-label">负载电流</span>
              <input type="number" class="load-value" step="0.01" min="0" value="0.5">
              <i class="u unit-tag">A</i>
            </label>
          </div>
          <div class="ch-foot"><span class="range-tag">量程 —</span><span class="state-tag">—</span></div>
        </div>
      </div>

      <div class="rec-zone">
        <button class="tiny" data-act="rec" title="选择文件后开始记录，结束记录时导出 CSV">开始记录</button>
        <div class="rec-bar" style="display:none"></div>
      </div>

      <div class="curves">
        <div class="curves-head">
          <h3>负载曲线 · U / I / W</h3>
          <div class="legend">
            <span class="ls"><i class="s-solid" style="border-top-color:#4f9cf9"></i>电压 V</span>
            <span class="ls"><i class="s-solid" style="border-top-color:#2dd4bf"></i>电流 A</span>
            <span class="ls"><i class="s-solid" style="border-top-color:#f0a83c"></i>功率 W</span>
          </div>
          <div class="spacer"></div>
          ${axisSelectHtml('lx', '横轴时间窗口：自动=按缓存最长时间显示', PX_OPTIONS, 's')}
          ${axisSelectHtml('ly', '电压轴满量程：自动=按数据最大值分度；电流/功率轴始终自动', PY_LOAD_OPTIONS, 'V')}
          <span class="badge curve-win">最近 0 s</span>
          <button class="tiny ghost" data-act="clear-curves">清空</button>
        </div>
        <div class="curve-single">
          <canvas></canvas>
          <div class="empty-tip">连接设备后开始采集</div>
        </div>
        <div class="cell-drag" title="拖动调整表格高度"></div>
        <div class="cell-table load-table">
          <table>
            <thead><tr><th>时间 s</th><th>U/V</th><th>I/A</th><th>P/W</th></tr></thead>
            <tbody><tr><td colspan="4" class="td-empty">—</td></tr></tbody>
          </table>
        </div>
      </div>`;
}

let panelStamp = '';
/* 角色→面板注册表: 新增仪器角色时在此注册 {html, render, curves}
   三件套即可接入界面 (面板 DOM / 实时刷新 / 曲线绘制), 不用改分发逻辑 */
const ROLE_PANELS = {
  power: { html: powerPanelHtml, render: renderPowerPanel, curves: renderPowerCurves },
  load:  { html: loadPanelHtml,  render: renderLoadPanel,  curves: renderLoadCurves },
  scope: { html: scopePanelHtml, render: renderScopePanel, curves: renderScopeCurves },
};

function ensurePanels(st) {
  const stamp = st.devices.map(d => `${d.id}:${d.model}:${d.role}`).join('|');
  if (panelStamp === stamp) return;
  panelStamp = stamp;
  $$('.view[data-view]').forEach(v => {
    if (v.dataset.view === 'sweep') return;
    if (!st.devices.some(d => d.id === v.dataset.view)) v.remove();
  });
  st.devices.forEach(d => {
    let sec = $('#view-' + d.id);
    if (!sec) {
      const spec = ROLE_PANELS[d.role];
      sec = document.createElement('section');
      sec.className = 'view' + (d.role === 'scope' ? ' view-scope' : '');
      sec.dataset.view = d.id;
      sec.id = 'view-' + d.id;
      const cls = 'panel vpanel' + (d.role === 'scope' ? ' scope-panel' : '');
      sec.innerHTML = `<div class="${cls}">${spec ? spec.html(d) : ''}</div>`;
      if (d.role === 'scope') {
        sec.querySelectorAll('[data-sact]').forEach(btn => {
          btn.onclick = () => scopeAction(d.id, btn.dataset.sact);
        });
        sec.querySelectorAll('[data-bdg]').forEach(btn => {
          btn.onclick = () => scopePopToggle(sec, btn.dataset.bdg);
        });
        bindScopePopGlobal();
        const sel = $('[data-srate]', sec);
        if (sel) {
          sel.value = S.scopeRate || 'mid';
          sel.onchange = () => {
            S.scopeRate = sel.value;
            scopeAction(d.id, 'rate:' + sel.value);
          };
        }
      }
      $('main').appendChild(sec);
    } else {
      const tag = $('.view-head .model', sec);
      if (tag) tag.textContent = d.model;
    }
  });
  S.curveStamp = '';
  S.lastSweepKey = '';
}

/* ------------------------------------------------------------------ */
/* 渲染：面板实时值                                                    */
/* ------------------------------------------------------------------ */
function renderPowerPanel(st, d) {
  const sec = $('#view-' + d.id);
  if (!sec) return;
  const grid = $('.ch-grid', sec);
  const outs = logicalOutputs(d.id);
  const stamp = (S.combo[d.id] || 'none') + ':' + (d.connected ? '1' : '0');
  if (grid.dataset.stamp !== stamp) {
    grid.dataset.stamp = stamp;
    grid.style.gridTemplateColumns = `repeat(${outs.length}, minmax(0, 1fr))`;
    grid.innerHTML = outs.map(cardHtml).join('');
  }
  let total = 0, onCount = 0;
  const live = liveComboOf(d.id);
  outs.forEach((o, k) => {
    const card = grid.children[k];
    if (!card) return;
    const membersOn = o.chs.filter(c => d.channels[c] && d.channels[c].on);
    // 占用/接通判定：
    //  组合卡：当前结构已按组合接通（comboLive=本结构）→ ON；成员有独立输出但未接通 → 占用
    //  单路卡：通道正作为已接通组合的成员 → 占用 + OFF；否则按通道实际状态
    let engaged, occupied, on;
    if (o.combo) {
      engaged = S.comboLive[d.id] === o.mode;
      occupied = !engaged && membersOn.length > 0;
      on = engaged && membersOn.length === o.chs.length;
    } else {
      const c = o.chs[0];
      occupied = !!(live && live.chs.includes(c) && d.channels[c] && d.channels[c].on);
      on = !occupied && membersOn.length === 1;
    }
    const [v, i, pw] = cardPoint(d, o);
    card.classList.toggle('active', on);
    card.querySelector('[data-k="v"]').textContent = fmtV(v);
    card.querySelector('[data-k="i"]').textContent = fmtI(i);
    card.querySelector('[data-k="p"]').textContent = fmtP(pw);

    const occ = card.querySelector('.occupy-tag');
    if (occ) occ.hidden = !occupied;

    const out = card.querySelector('[data-out]');
    if (out && !out.matches(':focus')) out.checked = on;
    if (out) out.disabled = !d.connected;

    const vi = card.querySelector('[data-set="v"]');
    const ii = card.querySelector('[data-set="i"]');
    const ri = card.querySelector('[data-irange]');
    const sliderBusy = !!ri && document.activeElement === ri;   // 正在拖滑动条: 别把数字框顶回去
    const [vs, is] = cardSetpoints(d, o);
    if (vi && document.activeElement !== vi) vi.value = Number(vs).toFixed(2);
    if (ii && document.activeElement !== ii && !sliderBusy) ii.value = Number(is).toFixed(3);
    // 滑动条回位: 手输的小数(如 0.25)按 0.1 吸附显示, 浏览器自动取最近一档
    if (ri && !sliderBusy) ri.value = String(Math.round(Number(is) * 10) / 10);

    total += Number(pw) || 0;
    if (on) onCount += 1;
  });

  $('.sum-total', sec).textContent = fmtP(total);
  $('.oncount', sec).textContent = onCount;
  $('.ontotal', sec).textContent = ` / ${outs.length} 路`;

  const ci = $('.combo-info', sec);
  if (ci) {
    const m = comboMeta(d.id);
    if (!m) { ci.textContent = ''; }
    else {
      const [v, i] = cardPoint(d, logicalOutputs(d.id)[0]);
      ci.textContent = `${m.label} · ${Number(v).toFixed(2)}V / ${Number(i).toFixed(3)}A`;
    }
  }

  const idn = $('.dev-idn', sec);
  if (idn) {
    idn.textContent = d.connected ? (d.idn || '已连接') : (d.error ? '通信异常' : '未连接');
    idn.className = 'badge dev-idn' + (d.error ? ' warn' : (d.connected ? ' ok' : ''));
  }
}

function renderLoadPanel(st, d) {
  const sec = $('#view-' + d.id);
  if (!sec) return;
  const r = d.range || { max_v: 150, max_i: 30, max_p: 150, max_r: 7500 };
  $('.model-tag', sec).textContent = d.model;
  $('.card-name', sec).textContent = `电子负载 · ${d.model}`;
  $('.range-tag', sec).textContent = `量程 ${r.max_v}V / ${r.max_i}A / ${r.max_p}W`;

  const mode = S.loadMode[d.id] || 'CC';
  const meta = MODE_META[mode];
  const maxFor = { CC: r.max_i, CV: r.max_v, CR: r.max_r, CW: r.max_p }[mode];
  const valInp = $('.load-value', sec);
  valInp.max = maxFor;

  $('.rv', sec).textContent = Number(d.v).toFixed(3);
  $('.ri', sec).textContent = Number(d.i).toFixed(3);
  $('.rp', sec).textContent = Number(d.p).toFixed(3);

  const card = $('.load-ch', sec);
  card.classList.toggle('active', !!d.on);
  $('.state-tag', sec).textContent = d.connected ? `${d.mode} · ${Number(d.level).toFixed(3)} ${meta.unit}` : '—';

  const inp = $('[data-load-input]', sec);
  if (!inp.matches(':focus')) inp.checked = !!d.on;
  inp.disabled = !d.connected;

  if (d.mode && d.mode !== S.loadMode[d.id] && d.connected) {
    S.loadMode[d.id] = d.mode;
    syncLoadPanelMode(sec, d, false);
  }

  const idn = $('.dev-idn', sec);
  if (idn) {
    idn.textContent = d.connected ? (d.idn || '已连接') : (d.error ? '通信异常' : '未连接');
    idn.className = 'badge dev-idn' + (d.error ? ' warn' : (d.connected ? ' ok' : ''));
  }
}

function syncLoadPanelMode(sec, d, send) {
  const mode = S.loadMode[d.id] || 'CC';
  const meta = MODE_META[mode];
  const r = d.range || { max_v: 150, max_i: 30, max_p: 150, max_r: 7500 };
  const maxFor = { CC: r.max_i, CV: r.max_v, CR: r.max_r, CW: r.max_p }[mode];
  $('.value-label', sec).textContent = meta.label;
  $('.unit-tag', sec).textContent = meta.unit;
  const inp = $('.load-value', sec);
  inp.step = meta.step;
  inp.min = meta.min;
  inp.max = maxFor;
  $$('.mode-group button', sec).forEach(b => b.classList.toggle('sel', b.dataset.mode === mode));

  let v = parseFloat(inp.value);
  if (!isFinite(v) || v < meta.min || v > maxFor) { v = meta.def; inp.value = v; }
  if (send) {
    const wasOn = !!d.on;
    api('/api/load/set', { dev: d.id, mode, value: v })
      .then(() => { if (wasOn) toast('输入已自动关闭（改设定需先关输出），请手动重新开启', true); })
      .catch(e => toast(e.message, true));
  }
}

/* ------------------------------------------------------------------ */
/* 渲染：曲线 / 数据表（按设备）                                       */
/* ------------------------------------------------------------------ */
/* ------------------------------------------------------------------ */
/* 渲染：示波器面板                                                    */
/* ------------------------------------------------------------------ */
/* 通道配色与示波器面板一致: CH1 黄 / CH2 绿 (Keysight 1000X 出厂配色)。
   深色底用高亮色, 浅色底换成同色系的深色版, 保证白底上也看得清。 */
const SCOPE_CH_COLORS = {
  dark: { 1: '#ffd60a', 2: '#3ddc5b' },
  light: { 1: '#a88000', 2: '#127a3a' },
};
const SCOPE_CH = {
  1: { color: SCOPE_CH_COLORS.dark[1], name: 'CH1' },
  2: { color: SCOPE_CH_COLORS.dark[2], name: 'CH2' },
};

function applyScopeChColors() {
  const light = document.documentElement.classList.contains('light');
  const c = light ? SCOPE_CH_COLORS.light : SCOPE_CH_COLORS.dark;
  SCOPE_CH[1].color = c[1];
  SCOPE_CH[2].color = c[2];
}

function fmtScopeV(v) {
  if (v == null || !isFinite(v)) return '—';
  const a = Math.abs(v);
  if (a && a < 0.001) return (v * 1e6).toFixed(1) + 'µV';
  if (a < 1) return (v * 1e3).toFixed(2) + 'mV';
  return v.toFixed(3) + 'V';
}

function fmtSaRate(v) {
  if (!isFinite(v) || v <= 0) return '—';
  if (v >= 1e9) return (v / 1e9).toFixed(2) + ' GSa/s';
  if (v >= 1e6) return (v / 1e6).toFixed(v / 1e6 >= 10 ? 1 : 2) + ' MSa/s';
  if (v >= 1e3) return (v / 1e3).toFixed(1) + ' kSa/s';
  return v.toFixed(0) + ' Sa/s';
}

function fmtScopeFreq(f) {
  if (f == null || !isFinite(f) || f <= 0 || f > 1e30) return '—';
  if (f >= 1e6) return (f / 1e6).toFixed(2) + 'M';
  if (f >= 1e3) return (f / 1e3).toFixed(2) + 'k';
  return f.toFixed(2);
}

/* 仪器设置值 → 中文显示 (仪器返回缩写: POS / AUTO / CENT / NORM …) */
const SCOPE_TXT = {
  tmode: { MAIN: '主时基', WIND: '缩放', ZOOM: '缩放', XY: 'X-Y', ROLL: '滚动' },
  tref: { CENT: '中心', LEFT: '左边缘', RIGHT: '右边缘' },
  ttype: { EDGE: '边沿', PULS: '脉宽', GLIT: '毛刺', RUNT: '矮波', PATT: '码型', PAT: '码型',
           TRAN: '建立/保持', SHOL: '建立/保持', DEL: '延迟', TV: '视频', OR: '逻辑或' },
  slope: { POS: '上升沿', NEG: '下降沿', EITH: '双沿' },
  sweep: { AUTO: '自动', NORM: '正常', SING: '单次' },
  tstat: { run: '运行中', wait: '等待触发', stop: '已停止' },
  atype: { NORM: '普通', AVER: '平均', PEAK: '峰值检测', HRES: '高分辨率' },
  amode: { RTIM: '实时', SEGM: '分段' },
};

function scopeMapTxt(map, raw) {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) return '—';
  const up = s.toUpperCase();
  const keys = Object.keys(map).sort((a, b) => b.length - a.length);   // 长键优先
  for (const k of keys) {
    const ku = k.toUpperCase();
    if (up === ku || up.startsWith(ku)) return map[k];
  }
  return s;
}

function scopeTrigSrcTxt(raw) {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) return '—';
  const up = s.toUpperCase();
  if (up.startsWith('CHAN')) {
    const d = up.replace(/[^0-9]/g, '');
    return d ? 'CH' + d : s;
  }
  if (up.startsWith('EXT')) return 'EXT';
  if (up.startsWith('LINE')) return '市电';
  return s;
}

function fmtBw(v) {
  if (!(v > 0)) return '';
  if (v >= 1e9) return (v / 1e9).toFixed(0) + 'GHz';
  if (v >= 1e6) return (v / 1e6).toFixed(0) + 'MHz';
  if (v >= 1e3) return (v / 1e3).toFixed(0) + 'kHz';
  return v + 'Hz';
}

function fmtPoints(n) {
  if (!(n > 0)) return '—';
  if (n >= 1e6) return (n / 1e6).toFixed(n % 1e6 ? 2 : 0) + ' M 点';
  if (n >= 1e3) return (n / 1e3).toFixed(n % 1e3 ? 1 : 0) + ' k 点';
  return n + ' 点';
}

/* 通道设置摘要行: 100 mV/div · 偏置 0V · DC · 10× · 200 MHz · 1MΩ · 反相 */
function scopeChSetText(c) {
  if (!c) return '—';
  const parts = [];
  if (c.vdiv > 0) parts.push(fmtDivV(c.vdiv) + '/div');
  parts.push('偏置' + fmtDivV(Number(c.off) || 0));
  const cp = String(c.coupling || '').toUpperCase();
  if (cp) parts.push(cp.startsWith('DC') ? 'DC' : (cp.startsWith('AC') ? 'AC' : (cp.startsWith('GND') ? '接地' : cp)));
  if (c.probe > 0) parts.push((+Number(c.probe).toFixed(2)) + '×');
  if (c.bw > 0) parts.push(fmtBw(c.bw));
  const imp = String(c.imp || '').toUpperCase();
  if (imp) parts.push(imp.startsWith('ONEM') ? '1MΩ' : (imp.startsWith('FIFT') ? '50Ω' : c.imp));
  if (c.invert) parts.push('反相');
  return parts.join(' · ');
}

/* 通道设置拆分: { vdiv, off, coupling, probe, bw, imp, invert, vd, rest, ... } —— 底部徽章 + 设置弹层用 */
function scopeChParts(c) {
  const out = { vdiv: '—', off: '—', coupling: '—', probe: '—', bw: '—', imp: '—', invert: '—', vd: '', rest: '—' };
  if (!c) return out;
  if (c.vdiv > 0) out.vdiv = fmtDivV(c.vdiv) + '/div';
  out.off = fmtDivV(Number(c.off) || 0);
  const cp = String(c.coupling || '').toUpperCase();
  if (cp) out.coupling = cp.startsWith('DC') ? 'DC' : (cp.startsWith('AC') ? 'AC' : (cp.startsWith('GND') ? '接地' : cp));
  if (c.probe > 0) out.probe = (+Number(c.probe).toFixed(2)) + '×';
  if (c.bw > 0) out.bw = fmtBw(c.bw);
  const imp = String(c.imp || '').toUpperCase();
  if (imp) out.imp = imp.startsWith('ONEM') ? '1MΩ' : (imp.startsWith('FIFT') ? '50Ω' : c.imp);
  out.invert = c.invert ? '开' : '关';
  const rest = [];
  if (out.coupling !== '—') rest.push(out.coupling);
  if (out.probe !== '—') rest.push(out.probe);
  if (out.bw !== '—') rest.push(out.bw);
  if (out.imp !== '—') rest.push(out.imp);
  if (c.invert) rest.push('反相');
  out.vd = out.vdiv === '—' ? '' : out.vdiv + ' · 偏置 ' + out.off;
  out.rest = rest.join(' · ') || '—';
  return out;
}

/* 底部设置徽章弹层: 点按展开/切换, 点空白/按 Esc/切窗口大小关闭 */
function scopePopClose(sec) {
  $$('.scope-pop', sec).forEach(p => { p.hidden = true; });
  $$('.sc-bdg', sec).forEach(b => b.classList.remove('open'));
}

function scopePopToggle(sec, key) {
  const wrap = $('.scope-barbox', sec);
  if (!wrap) return;
  const pop = $(`.scope-pop[data-pop="${key}"]`, sec);
  const bdg = $(`.sc-bdg[data-bdg="${key}"]`, sec);
  if (!pop || !bdg) return;
  const wasOpen = !pop.hidden;
  scopePopClose(sec);
  if (wasOpen) return;
  pop.hidden = false;
  bdg.classList.add('open');
  // 对齐到对应徽章, 并夹在面板宽度内
  const bw = wrap.clientWidth, pw = pop.offsetWidth;
  let left = bdg.offsetLeft + (bdg.offsetWidth - pw) / 2;
  left = Math.max(0, Math.min(left, Math.max(0, bw - pw)));
  pop.style.left = Math.round(left) + 'px';
}

let scopePopBound = false;
function bindScopePopGlobal() {
  if (scopePopBound) return;
  scopePopBound = true;
  const closeOpen = () => {
    const open = document.querySelector('.scope-pop:not([hidden])');
    if (!open) return;
    const sec = open.closest('.view');
    if (sec) scopePopClose(sec);
  };
  document.addEventListener('mousedown', e => {
    if (e.target.closest('.scope-pop') || e.target.closest('.sc-bdg')) return;
    closeOpen();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeOpen();
  });
  window.addEventListener('resize', closeOpen);
}

function scopePanelHtml(d) {
  const srcTag = kind => (kind === 'ins'
    ? '<i class="src ins" title="仪器自动测量直读（:MEASure:RESults?，约每 1.2 秒刷新，与示波器面板 MEASURE 区一致）">仪器</i>'
    : '<i class="src calc" title="本机按当前帧回读波形计算（波形为 8 位量化，作补充显示）">本机</i>');
  const meas = [
    ['vpp', 'Pk-Pk', 'ins'], ['freq', '频率', 'ins'],
    ['vrms', 'Vrms', 'calc'], ['vavg', 'Vavg', 'calc'],
    ['vmax', 'Vmax', 'calc'], ['vmin', 'Vmin', 'calc'],
  ];
  const chPop = ch => `
      <div class="scope-pop" data-pop="ch${ch}" hidden>
        <div class="sp-h"><i data-ch="${ch}"></i>CH${ch} 通道设置<span>SCPI 直读 · 滞后 ≤1 s</span></div>
        <div class="sp-rows">
          <span><em>显示</em><b class="pv pv-ch${ch}-on">—</b></span>
          <span><em>垂直档位</em><b class="pv pv-ch${ch}-vdiv">—</b></span>
          <span><em>偏置</em><b class="pv pv-ch${ch}-off">—</b></span>
          <span><em>耦合</em><b class="pv pv-ch${ch}-cp">—</b></span>
          <span><em>探头</em><b class="pv pv-ch${ch}-probe">—</b></span>
          <span><em>带宽</em><b class="pv pv-ch${ch}-bw">—</b></span>
          <span><em>输入阻抗</em><b class="pv pv-ch${ch}-imp">—</b></span>
          <span><em>反相</em><b class="pv pv-ch${ch}-inv">—</b></span>
        </div>
      </div>`;

  /* 方案 A: 顶部快捷键 + 左波形 + 右侧测量结果栏 + 底部设置徽章条(点按弹出该组全部设置) */
  return `
      <div class="view-head">
        <h2>示波器 <span class="model">${d.model}</span></h2>
        <span class="badge dev-idn">未连接</span>
        <div class="spacer"></div>
        <button class="tiny" data-sact="run" title="开始采集">RUN</button>
        <button class="tiny" data-sact="stop" title="停止采集">STOP</button>
        <button class="tiny ghost" data-sact="single" title="单次触发（Single）：等待一次触发后停止采集">单次</button>
        <button class="tiny ghost" data-sact="auto" title="自动设置量程与时基">Auto</button>
        <button class="tiny ghost" data-sact="fit" title="纵轴放大：按本帧幅度铺满屏幕（默认关闭，此时严格按仪器 V/div 与偏置显示，与示波器面板一致）">自适应</button>
        <button class="tiny ghost" data-sact="shot" title="读取示波器原始记录（最多 10 万点 / 50 MSa/s）并保存高清 PNG（3000×1800）。运行中会短暂停采约 0.3 秒后自动恢复 RUN">高清截图</button>
        <select class="tiny-select" data-srate title="回读频率：越高越流畅，但对仪器自身屏幕的干扰越大">
          <option value="fast">回读 快</option>
          <option value="mid">回读 标准</option>
          <option value="slow">回读 慢</option>
          <option value="pause">回读 暂停</option>
        </select>
      </div>

      <div class="scope-main">
        <div class="scope-stage">
          <div class="scope-wave">
            <div class="scope-screen">
              <canvas class="scope-canvas"></canvas>
            </div>
            <div class="scope-empty">未连接 · 左侧选择「USB 直连」后点连接</div>
          </div>
        </div>

        <aside class="scope-results" aria-label="测量结果">
          <div class="sr-h"><b>测量结果</b><span>仪器直读 / 本机计算</span></div>
          ${[1, 2].map(ch => `
          <button type="button" class="scope-ch" data-sact="ch${ch}" data-ch="${ch}"
                  title="点击开关 CH${ch} 显示">
            <span class="scope-rcard-h">
              <span class="scope-ch-name"><i data-ch="${ch}"></i>CH${ch}</span>
              <span class="scope-ch-set">—</span>
            </span>
            <span class="scope-ch-vals">
              ${meas.map(([k, label, kind]) => `<span><b class="${k}">—</b><em>${label}${srcTag(kind)}</em></span>`).join('')}
            </span>
          </button>`).join('')}
          <div class="sr-note">仪器槽位 4/4：CH1/CH2 峰峰值、频率<br>其余为本机按当前帧计算</div>
        </aside>
      </div>

      <div class="scope-barbox">
        <div class="scope-badges">
          <button type="button" class="sc-bdg c1" data-bdg="ch1" title="点按查看 CH1 通道全部设置">
            <u>▾</u><em>CH1</em><b class="scb-ch1-vd">—</b><span class="scb-ch1-rest">—</span>
          </button>
          <button type="button" class="sc-bdg c2" data-bdg="ch2" title="点按查看 CH2 通道全部设置">
            <u>▾</u><em>CH2</em><b class="scb-ch2-vd">—</b><span class="scb-ch2-rest">—</span>
          </button>
          <button type="button" class="sc-bdg" data-bdg="h" title="点按查看水平（时基）全部设置">
            <u>▾</u><em>时基</em><b class="scb-tdiv">—</b><span class="scb-tdiv2">—</span>
          </button>
          <button type="button" class="sc-bdg" data-bdg="t" title="点按查看触发全部设置">
            <u>▾</u><em>触发</em><b class="scb-trig">—</b><span class="scb-trig2">—</span>
          </button>
          <button type="button" class="sc-bdg" data-bdg="a" title="点按查看采集全部设置">
            <u>▾</u><em>采集</em><b class="scb-acq">—</b><span class="scb-acq2">—</span>
          </button>
        </div>

        ${chPop(1)}
        ${chPop(2)}

        <div class="scope-pop" data-pop="h" hidden>
          <div class="sp-h">水平（时基）<span>SCPI 直读 · 滞后 ≤1 s</span></div>
          <div class="sp-rows">
            <span><em>时基/div</em><b class="cfg-tdiv">—</b></span>
            <span><em>水平延迟</em><b class="cfg-tpos">—</b></span>
            <span><em>参考点</em><b class="cfg-tref">—</b></span>
            <span><em>时基模式</em><b class="cfg-tmode">—</b></span>
          </div>
        </div>

        <div class="scope-pop" data-pop="t" hidden>
          <div class="sp-h">触发<span>SCPI 直读 · 滞后 ≤1 s</span></div>
          <div class="sp-rows">
            <span><em>类型</em><b class="cfg-ttype">—</b></span>
            <span><em>源</em><b class="cfg-tsrc">—</b></span>
            <span><em>斜率</em><b class="cfg-tslope">—</b></span>
            <span><em>电平</em><b class="cfg-tlev">—</b></span>
            <span><em>扫描</em><b class="cfg-tsweep">—</b></span>
            <span><em>状态</em><b class="cfg-tstat">—</b></span>
          </div>
        </div>

        <div class="scope-pop" data-pop="a" hidden>
          <div class="sp-h">采集<span>SCPI 直读 · 滞后 ≤1 s</span></div>
          <div class="sp-rows">
            <span><em>类型</em><b class="cfg-atype">—</b></span>
            <span><em>仪器采样</em><b class="cfg-srate">—</b></span>
            <span><em>记录长度</em><b class="cfg-apts">—</b></span>
            <span><em>存储模式</em><b class="cfg-amode">—</b></span>
          </div>
        </div>
      </div>

      <div class="scope-foot">
        <span class="sf-item sf-run">—</span>
        <span class="spacer"></span>
        <span class="sf-item sf-rate">—</span>
      </div>

      <details class="hint-fold">
        <summary>说明 / 提示</summary>
        <p class="hint" style="margin:4px 0 0">
          栅格与仪器面板一一对应：横 10 格 = 时基 ×10，竖 8 格 = 每通道 V/div ×8；栅格铺满画布，横纵轴的分度值统一写在画布顶部（<b>CH1/CH2 x.xx V/div</b> 与 <b>时基 x/div</b>）。
          纵轴默认直接用仪器的 V/div 与偏置，各通道 0V（偏置）位置用同色虚线贯穿，并在栅格左侧画 <b>通道号 + 接地符号 + 小箭头</b>（与示波器面板一致），箭头尖指的高度就是该通道的 0V；水平延迟 ≠ 0 时触发点 ▼（t=0）和波形一起按仪器偏移；信号太小时可点「自适应」仅放大本机显示。
          右侧「测量结果」里的 <b>Pk-Pk / 频率</b> 是仪器自动测量直读（4 个测量槽位，约每 1.2 秒刷新），
          <b>Vrms / Vavg / Vmax / Vmin</b> 由本机按当前帧回读波形计算（8 位量化，作补充）；点按通道读数卡可开关该通道显示。
          底部的 <b>CH1 / CH2 / 时基 / 触发 / 采集</b> 徽章显示关键设置，<b>点按任一徽章</b>展开该组全部设置
          （全部由 SCPI 查询从仪器直读，前面板改动后最多滞后约 1 秒显示；点空白处或按 Esc 关闭）。
          <b>实时（RUN）</b>按测量记录绘制（约 6.25 万点 / 31 MSa/s，700 桶包络，实测 200µs/div 约 6–9 帧/秒）；
          <b>STOP 或单次触发完成</b>后自动改读原始记录（最多 10 万点 / 50 MSa/s，2400 桶）高清重绘；
          <b>「高清截图」</b>随时取一帧原始记录保存 3000×1800 PNG（运行中短暂停采后自动恢复 RUN）。
        </p>
      </details>`;
}

function renderScopePanel(st, d) {
  const sec = $('#view-' + d.id);
  if (!sec) return;
  const idn = $('.dev-idn', sec);
  if (idn) {
    idn.textContent = d.connected
      ? (d.idn ? String(d.idn).split(',').slice(0, 2).join(' ') : '已连接')
      : (d.error ? '通信异常' : '未连接');
    idn.className = 'badge dev-idn' + (d.error ? ' warn' : (d.connected ? ' ok' : ''));
    idn.title = d.idn || d.error || '';
  }
  const sc = d.scope || {};
  const chcfg = sc.ch || {};
  [1, 2].forEach(ch => {
    const card = $(`.scope-ch[data-ch="${ch}"]`, sec);
    if (!card) return;
    const c = (d.channels || {})[ch] || {};
    const on = !!c.on && !!d.connected;
    card.classList.toggle('on', on);
    card.classList.toggle('off', !on);
    const setEl = card.querySelector('.scope-ch-set');
    if (setEl) {
      const setTxt = on ? scopeChSetText(chcfg[String(ch)] || chcfg[ch]) : '—';
      setEl.textContent = setTxt;
      setEl.title = on ? setTxt : '';
    }
    const setv = (sel, txt) => { const el = card.querySelector(sel); if (el) el.textContent = txt; };
    setv('.vpp', on ? fmtScopeV(c.vpp) : '—');
    setv('.freq', on ? fmtScopeFreq(c.freq) : '—');
    setv('.vrms', on ? fmtScopeV(c.vrms) : '—');
    setv('.vavg', on ? fmtScopeV(c.vavg) : '—');
    setv('.vmax', on ? fmtScopeV(c.vmax) : '—');
    setv('.vmin', on ? fmtScopeV(c.vmin) : '—');

    // 通道设置: 底部徽章两行摘要 + 弹层全部字段
    const cfg = chcfg[String(ch)] || chcfg[ch];
    const p = scopeChParts(cfg);
    const setB = (sel, txt) => { const el = $(sel, sec); if (el) el.textContent = txt; };
    setB(`.scb-ch${ch}-vd`, p.vd || '—');
    setB(`.scb-ch${ch}-rest`, p.rest || '—');
    const vdEl = $(`.scb-ch${ch}-vd`, sec);
    if (vdEl) vdEl.title = p.vd || '';
    const setPv = (k, txt) => setB(`.pv-ch${ch}-${k}`, txt);
    setPv('on', d.connected ? (on ? '开' : '关') : '—');
    setPv('vdiv', p.vdiv); setPv('off', p.off); setPv('cp', p.coupling);
    setPv('probe', p.probe); setPv('bw', p.bw); setPv('imp', p.imp); setPv('inv', p.invert);
  });
  const runBtn = $('[data-sact="run"]', sec);
  const stopBtn = $('[data-sact="stop"]', sec);
  if (runBtn) runBtn.classList.toggle('sel', !!d.run && d.connected);
  if (stopBtn) stopBtn.classList.toggle('sel', !!d.connected && !d.run);

  // 设置面板: 水平(时基) / 触发 / 采集 —— 全部读自仪器
  const setCfg = (sel, txt) => { const el = $(sel, sec); if (el) el.textContent = txt; };
  setCfg('.cfg-tdiv', sc.tdiv > 0 ? fmtTime(sc.tdiv) + '/div' : '—');
  setCfg('.cfg-tpos', !d.connected ? '—'
    : (Math.abs(Number(sc.tpos) || 0) > 1e-12
      ? ((sc.tpos > 0 ? '+' : '') + fmtTime(sc.tpos)) : '0s'));
  setCfg('.cfg-tref', scopeMapTxt(SCOPE_TXT.tref, sc.tref));
  setCfg('.cfg-tmode', scopeMapTxt(SCOPE_TXT.tmode, sc.tmode));
  setCfg('.cfg-ttype', scopeMapTxt(SCOPE_TXT.ttype, sc.trig_mode));
  setCfg('.cfg-tsrc', scopeTrigSrcTxt(sc.trig_src));
  setCfg('.cfg-tslope', scopeMapTxt(SCOPE_TXT.slope, sc.trig_slope));
  setCfg('.cfg-tlev', isFinite(sc.trig) ? fmtDivV(sc.trig) : '—');
  setCfg('.cfg-tsweep', scopeMapTxt(SCOPE_TXT.sweep, sc.trig_sweep));
  const tstat = $('.cfg-tstat', sec);
  if (tstat) {
    const stt = sc.trig_status || (d.connected ? (d.run ? 'run' : 'stop') : '');
    tstat.textContent = scopeMapTxt(SCOPE_TXT.tstat, stt);
    tstat.className = 'cfg-tstat' + (stt === 'wait' ? ' wait' : '');
  }
  setCfg('.cfg-atype', scopeMapTxt(SCOPE_TXT.atype, sc.acq_type));
  setCfg('.cfg-srate', sc.srate > 0 ? fmtSaRate(sc.srate) : '—');
  setCfg('.cfg-apts', fmtPoints(sc.acq_points));
  setCfg('.cfg-amode', scopeMapTxt(SCOPE_TXT.amode, sc.acq_mode));

  // 底部设备徽章: 时基 / 触发 / 采集 (关键值 + 摘要; 完整字段在弹层里)
  const setBadge = (sel, txt) => { const el = $(sel, sec); if (el) el.textContent = txt; };
  setBadge('.scb-tdiv', sc.tdiv > 0 ? fmtTime(sc.tdiv) + '/div' : '—');
  const tposN = Number(sc.tpos) || 0;
  setBadge('.scb-tdiv2', d.connected
    ? `延迟 ${Math.abs(tposN) > 1e-12 ? (tposN > 0 ? '+' : '') + fmtTime(tposN) : '0s'} · 参考点 ${scopeMapTxt(SCOPE_TXT.tref, sc.tref)}`
    : '—');
  let trigMain = '—', trigSub = '—';
  if (d.connected) {
    const sl = String(sc.trig_slope || '').toUpperCase();
    const arrow = sl.startsWith('POS') ? '↑' : (sl.startsWith('NEG') ? '↓' : (sl.startsWith('EITH') ? '↕' : ''));
    const src = scopeTrigSrcTxt(sc.trig_src);
    const lv = isFinite(sc.trig) ? fmtDivV(sc.trig) : '—';
    trigMain = `${src}${arrow ? ' ' + arrow : ''} ${lv}`;
    const stt = sc.trig_status || (d.run ? 'run' : 'stop');
    trigSub = [scopeMapTxt(SCOPE_TXT.ttype, sc.trig_mode), scopeMapTxt(SCOPE_TXT.sweep, sc.trig_sweep), scopeMapTxt(SCOPE_TXT.tstat, stt)]
      .filter(x => x && x !== '—').join(' · ') || '—';
  }
  setBadge('.scb-trig', trigMain);
  setBadge('.scb-trig2', trigSub);
  setBadge('.scb-acq', sc.srate > 0 ? fmtSaRate(sc.srate) : '—');
  const acqSub = [scopeMapTxt(SCOPE_TXT.atype, sc.acq_type), fmtPoints(sc.acq_points)].filter(x => x && x !== '—').join(' · ');
  setBadge('.scb-acq2', d.connected ? (acqSub || '—') : '—');

  // 底部信息条: 采集状态 / 时基 / 触发电平 / 帧率
  const fitOn = S.scopeFit === true;
  const fitBtn = $('[data-sact="fit"]', sec);
  if (fitBtn) fitBtn.classList.toggle('sel', fitOn);
  const rateSel = $('[data-srate]', sec);
  if (rateSel && S.scopeRate && rateSel.value !== S.scopeRate) rateSel.value = S.scopeRate;
  const setTxt = (sel, txt) => { const el = $(sel, sec); if (el) el.textContent = txt; };
  const rateMode = S.scopeRate || 'mid';
  const wStop = (d.wave || {})['ch1'] || (d.wave || {})['ch2'];
  const nStop = wStop ? (wStop.n0 || (wStop.y || []).length) : 0;
  setTxt('.sf-run', !d.connected ? '未连接'
    : (rateMode === 'pause' ? '已暂停回读（仪器屏幕不受打扰）'
      : (d.run ? `RUN · ${(sc.fps || 0).toFixed(1)} 帧/秒${rateMode === 'slow' ? ' · 慢档' : ''}`
               : `STOP · 已冻结${nStop ? `（高清原始记录 ${nStop} 点）` : ''}`)));
  const tposVal = Number(sc.tpos) || 0;
  let tdivTxt = sc.tdiv ? `时基 ${fmtTime(sc.tdiv)}/div` : '时基 —';
  if (sc.tdiv && Math.abs(tposVal) > 1e-12) {
    tdivTxt += ` · 水平延迟 ${tposVal > 0 ? '+' : ''}${fmtTime(tposVal)}`;
  }
  setTxt('.sf-tdiv', tdivTxt);
  setTxt('.sf-trig', (d.connected && isFinite(sc.trig)) ? `触发 ${fmtDivV(sc.trig)}` : '触发 —');
  const w1 = (d.wave || {})['ch1'], w2 = (d.wave || {})['ch2'];
  const wv = w1 || w2;
  let rate = '采样 —';
  if (wv && wv.dx0 > 0) {
    const n0 = wv.n0 || wv.y.length;
    rate = `回读采样 ${fmtSaRate(1 / wv.dx0)}（${n0} 点 / ${fmtTime(wv.dx0 * Math.max(1, n0 - 1))}）`;
  }
  if (sc.srate > 0) rate += ` · 仪器 ${fmtSaRate(sc.srate)}`;
  setTxt('.sf-rate', rate);
}

function renderScopeCurves(st) {
  const d = curDev();
  if (!d || d.role !== 'scope') return;
  drawScope(d);
}

function fmtTime(s) {
  const a = Math.abs(s);
  if (a < 1e-9) return '0s';
  if (a >= 1) return s.toFixed(2) + 's';
  if (a >= 1e-3) return (s * 1e3).toFixed(Math.abs(s * 1e3) >= 10 ? 0 : 1) + 'ms';
  if (a >= 1e-6) return (s * 1e6).toFixed(0) + 'µs';
  return (s * 1e9).toFixed(0) + 'ns';
}

/* 刻度标签: 每格电压值, 兼顾短标签与有效数字 */
function fmtDivV(v) {
  const a = Math.abs(v);
  if (a < 1e-12) return '0V';
  if (a >= 1) return (Math.round(v * 100) / 100).toFixed(a >= 10 ? 1 : 2) + 'V';
  if (a >= 1e-3) return (v * 1e3).toFixed(Math.abs(v * 1e3) >= 100 ? 0 : (Math.abs(v * 1e3) >= 10 ? 1 : 2)) + 'mV';
  return (v * 1e6).toFixed(0) + 'µV';
}

function drawScope(d) {
  const sec = $('#view-' + d.id);
  if (!sec) return;
  const cv = $('.scope-canvas', sec);
  if (!cv) return;
  const wrap = cv.parentElement;              // .scope-screen (显示画面 5:3)
  const box = wrap.parentElement;             // .scope-wave (带内边距/边框的屏幕外框)
  const stage = box ? box.parentElement : null;   // .scope-stage (可用区域)
  const empty = $('.scope-empty', sec);
  if (empty) empty.style.display = d.connected ? 'none' : '';

  // 画面 = 可用区域里最大的 5:3 矩形; 外框(.scope-wave)同时缩到画面大小 ——
  // 外框始终就是示波器屏幕本身, 里面不再留空边 (窗口放大/全屏时整体跟着放大)。
  if (!stage) return;
  const csBox = box ? getComputedStyle(box) : null;
  const padX = csBox ? (parseFloat(csBox.paddingLeft) || 0) + (parseFloat(csBox.paddingRight) || 0)
                     + (parseFloat(csBox.borderLeftWidth) || 0) + (parseFloat(csBox.borderRightWidth) || 0) : 0;
  const padY = csBox ? (parseFloat(csBox.paddingTop) || 0) + (parseFloat(csBox.paddingBottom) || 0)
                     + (parseFloat(csBox.borderTopWidth) || 0) + (parseFloat(csBox.borderBottomWidth) || 0) : 0;
  const availW = Math.floor(stage.clientWidth - padX);
  const availH = Math.floor(stage.clientHeight - padY);
  if (availW < 200 || availH < 120) return;   // 视图尚未布局 (隐藏/尺寸为 0)
  // 始终落在可用区之内 (5:3 优先); 极端矮窗口下宁可按高度定尺寸也不溢出被裁
  let W = Math.max(240, Math.min(availW, Math.round(availH * 5 / 3)));
  let H = Math.round(W * 3 / 5);
  if (H > availH || W > availW) {
    H = Math.max(90, Math.min(availH, Math.round(availW * 3 / 5)));
    W = Math.min(availW, Math.round(H * 5 / 3));
  }
  wrap.style.width = W + 'px';
  wrap.style.height = H + 'px';
  box.style.width = Math.round(W + padX) + 'px';
  box.style.height = Math.round(H + padY) + 'px';

  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
  if (cv.width !== bw || cv.height !== bh) {
    cv.width = bw;
    cv.height = bh;
  }
  cv.style.width = W + 'px';
  cv.style.height = H + 'px';
  const g = cv.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  const sc = d.scope || {};
  const wave = d.wave || {};
  const w0 = wave.ch1 || wave.ch2;
  const npts = w0 ? (w0.n0 || (w0.y || []).length) : 0;
  const hudRight = (d.run ? (sc.fps ? `${sc.fps.toFixed(1)} 帧/秒` : '') : '高清')
    + (npts ? (d.run && !sc.fps ? '' : ' · ') + `${npts} 点` : '');
  paintScope(g, W, H, {
    wave, sc, connected: !!d.connected, run: !!d.run, fit: S.scopeFit === true,
    hudRight, bg: '',
  });
}

/* 把示波器画面画到任意 2D 上下文 —— 可见画布与「高清截图」共用同一套绘制。
   o = { wave, sc, connected, run, fit, hudRight, bg } */
function paintScope(g, W, H, o) {
  applyScopeChColors();          // 画布颜色跟随当前主题 (深/浅底各一套)
  g.clearRect(0, 0, W, H);
  if (o.bg) { g.fillStyle = o.bg; g.fillRect(0, 0, W, H); }

  const css = getComputedStyle(document.documentElement);
  const cGrid = css.getPropertyValue('--line-hi').trim() || '#2e4055';
  const cText = css.getPropertyValue('--dim-1').trim() || '#a7b7c8';
  const cText2 = css.getPropertyValue('--dim-2').trim() || '#6d8093';

  // 真实示波器栅格: 横向 10 格 × 纵向 8 格
  const COLS = 10, ROWS = 8;
  // 画布越大, 字号/边距/线宽按比例放大 (基准 980px 宽, 上限 1.8 倍), 全屏后不至于字太小
  const k = Math.max(1, Math.min(1.8, W / 980));
  const font = `${(11 * k).toFixed(1)}px "JetBrains Mono", Consolas, monospace`;
  // 边距只留一点余量: 刻度文字已全部挪到顶部 HUD / 去掉, 栅格铺满画布 (左右不再留空白)
  // 左边留 32k 给似真机的「通道号 + 接地符号 + 小箭头」0V 标记, 右边 10k; 其余铺满
  const padL = 32 * k, padR = 10 * k, padT = 22 * k, padB = 10 * k;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const cw = pw / COLS, chh = ph / ROWS;
  const px = div => padL + pw / 2 + div * cw;      // 横向 -5..+5 格
  const py = div => padT + ph / 2 - div * chh;     // 纵向 -4..+4 格

  // 主网格 (实机没有次网格点阵, 只在中心十字主轴上刻 1/4 格短刻度, 见下)
  g.strokeStyle = cGrid;
  g.lineWidth = 1;
  g.globalAlpha = 0.45;
  for (let i = 0; i <= COLS; i++) {
    const x = Math.round(padL + cw * i) + 0.5;
    g.beginPath(); g.moveTo(x, padT); g.lineTo(x, padT + ph); g.stroke();
  }
  for (let j = 0; j <= ROWS; j++) {
    const y = Math.round(padT + chh * j) + 0.5;
    g.beginPath(); g.moveTo(padL, y); g.lineTo(padL + pw, y); g.stroke();
  }
  // 屏幕中心竖线 = 仪器的「显示参考点」(水平延迟 :TIMebase:POSition 指向的时间, 可非 0);
  // 延迟为 0 时它就是触发点, 非 0 时触发点由顶部 ▼ 标记另画 (见横轴刻度段)
  g.globalAlpha = 0.9;
  const cx0 = Math.round(padL + pw / 2) + 0.5, cy0 = Math.round(padT + ph / 2) + 0.5;
  g.beginPath(); g.moveTo(cx0, padT); g.lineTo(cx0, padT + ph); g.stroke();
  g.beginPath(); g.moveTo(padL, cy0); g.lineTo(padL + pw, cy0); g.stroke();
  // 主轴刻度标 (对照实机 :DISPlay:DATA? 截屏): 中心水平轴 / 中心垂直轴上每 1/4 格一道短刻度,
  // 十字交点正好落在格线上不重复画 —— 与面板上的栅格刻度一致
  g.lineWidth = Math.max(1, 1.3 * Math.min(1.4, k));
  const tk = 3.4 * k;
  g.beginPath();
  for (let i = 1; i < COLS * 4; i++) {
    if (i % 4 === 0) continue;
    const x = Math.round(padL + (pw * i) / (COLS * 4)) + 0.5;
    g.moveTo(x, cy0 - tk); g.lineTo(x, cy0 + tk);
  }
  for (let j = 1; j < ROWS * 4; j++) {
    if (j % 4 === 0) continue;
    const y = Math.round(padT + (ph * j) / (ROWS * 4)) + 0.5;
    g.moveTo(cx0 - tk, y); g.lineTo(cx0 + tk, y);
  }
  g.stroke();
  g.globalAlpha = 1;

  const wave = o.wave || {};
  const sc = o.sc || {};
  const tdiv = sc.tdiv > 0 ? sc.tdiv : 0;
  const chs = [1, 2].filter(ch => wave['ch' + ch] && wave['ch' + ch].y && wave['ch' + ch].y.length > 1);
  // 横轴时间锚点: 显示窗口宽 10 格, 中心是显示参考点(水平延迟); 记录左边缘时间 = x0(相对触发点)。
  // 仪器设了水平延迟 (:TIMebase:POSition ≠ 0) 时 x0 不再是 -5×tdiv, 触发点也不在正中 ——
  // 刻度、触发标记、波形都必须按 x0 定位, 不能把 0s 固定在屏幕中心 (否则一侧多出空白/另一侧被裁)。
  const wRef = chs.length ? wave['ch' + chs[0]] : null;
  const tL = (wRef && isFinite(wRef.x0)) ? Number(wRef.x0) : -(COLS / 2) * tdiv;

  g.font = font;
  if (!chs.length) {
    if (!o.connected) return;             // 未连接的提示交给 DOM 遮罩, 避免重复
    g.fillStyle = cText;
    g.textAlign = 'center';
    g.fillText(o.run ? '等待波形数据…' : '已停止采集（点 RUN 继续）',
      padL + pw / 2, padT + ph / 2);
    return;
  }

  // 纵轴默认严格跟随仪器 (V/div 与偏置直接取 :CHANnel<n>:SCALe?/OFFSet?),
  // 这样每一格代表的电压、0V 线的位置都与示波器面板完全一致;
  // 信号很小时可手动开「自适应」放大, 仅影响本机显示, 不改变仪器设置。
  const fitUser = !!o.fit;
  const view = {};
  chs.forEach(ch => {
    const w = wave['ch' + ch];
    const ys = w.y;
    let vdiv = w.vdiv > 0 ? w.vdiv : 0;
    let off = w.off || 0;
    let fit = fitUser;
    if (!vdiv && ys.length) fit = true;      // 没读到仪器档位时兜底自适应
    if (fit && ys.length) {
      // 用 0.5%–99.5% 分位定幅: 单个毛刺不会把整体压扁, 极值仍会被裁到边缘
      const sorted = ys.slice().sort((a, b) => a - b);
      const lo = sorted[Math.floor(sorted.length * 0.005)];
      const hi = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.995))];
      const span = Math.max(hi - lo, 1e-9);
      vdiv = span / (ROWS * 0.9);         // 留一点上下余量
      off = (hi + lo) / 2;
    }
    view[ch] = { y: ys, x0: w.x0 || 0, dx: w.dx || 0, vdiv, off, fit };
  });

  // ---- 纵轴: 不带文字标注 —— 每通道的 V/div 已写在画布顶部 HUD (CH1/CH2 x.xxV/div) 和下方设置徽章里 ----
  const axes = [
    { ch: 1, side: 'left' },
    { ch: 2, side: 'right' },
  ];
  const zeroMarks = [];
  axes.forEach(ax => {
    const vw = view[ax.ch];
    if (!vw) return;
    const vdiv = vw.vdiv > 0 ? vw.vdiv : 0;
    if (!vdiv) return;
    // 0V(通道偏置) 位置: 贯穿的虚线 + 边缘色标三角 + `CHx 0V` 文字, 让零轴一目了然
    const zd = py((0 - vw.off) / vdiv);
    if (zd > padT - 1 && zd < padT + ph + 1) {
      zeroMarks.push({ zd, color: SCOPE_CH[ax.ch].color, ch: ax.ch });
    }
  });


  // ---- 横轴: 不再在轴边写文字 (时基/div 已挪到顶部 HUD), 只保留触发点 0s 的顶部 ▼ 标记 ----
  if (tdiv) {
    g.font = font;
    // 触发点标记 (仪器顶部的小 ▼ 标记): t=0 的位置; 水平延迟为 0 时正好在屏幕中心
    const tx = padL + cw * ((0 - tL) / tdiv);
    if (tx >= padL - 1 && tx <= padL + pw + 1) {
      g.fillStyle = cText2;
      g.beginPath();
      g.moveTo(tx - 4 * k, padT + 0.5);
      g.lineTo(tx + 4 * k, padT + 0.5);
      g.lineTo(tx, padT + 6.5 * k);
      g.closePath();
      g.fill();
    }
  }

  // ---- 波形 (按各自 v/div 与偏置换算成格数, 与真机一致) ----
  g.save();
  g.beginPath();
  g.rect(padL, padT, pw, ph);
  g.clip();
  chs.forEach(ch => {
    const vw = view[ch];
    if (!vw || !(vw.vdiv > 0) || !tdiv) return;
    const ys = vw.y;
    g.strokeStyle = SCOPE_CH[ch].color;
    g.lineWidth = 1.25 * Math.min(1.6, k);
    g.lineJoin = 'round';
    g.beginPath();
    for (let i = 0; i < ys.length; i++) {
      // x 以记录起点 tL (窗口左边缘) 为 0 格, 保证波形与横轴刻度同一坐标系
      const x = padL + cw * ((vw.x0 + i * vw.dx - tL) / tdiv);
      const y = py((ys[i] - vw.off) / vw.vdiv);
      i ? g.lineTo(x, y) : g.moveTo(x, y);
    }
    g.stroke();
  });

  // 触发电平: 虚线 + 右侧三角
  if (tdiv && isFinite(sc.trig) && view[1]) {
    const w1 = view[1];
    const vdiv1 = w1.vdiv > 0 ? w1.vdiv : 0;
    if (vdiv1) {
      const ty = py((sc.trig - w1.off) / vdiv1);
      if (ty > padT && ty < padT + ph) {
        g.save();
        g.strokeStyle = SCOPE_CH[1].color;
        g.globalAlpha = 0.5;
        g.setLineDash([5 * k, 4 * k]);
        g.lineWidth = 1 * Math.min(1.5, k);
        g.beginPath(); g.moveTo(padL, ty); g.lineTo(padL + pw, ty); g.stroke();
        g.restore();
      }
    }
  }
  g.restore();

  // 零轴 (各通道 0V/偏置位置) 最后画, 压在波形上面才看得见:
  // 参照示波器面板实拍 (:DISPlay:DATA? PNG): 栅格左边界处「通道号 + 接地符号(三横) + 右指小三角」,
  // 外加同色虚线沿 0V 高度贯穿绘图区
  zeroMarks.forEach(m => {
    // 1) 零轴虚线
    g.save();
    g.strokeStyle = m.color;
    g.globalAlpha = 0.65;
    g.setLineDash([5 * k, 5 * k]);
    g.lineWidth = 1.2 * Math.min(1.5, k);
    g.beginPath();
    g.moveTo(padL, m.zd);
    g.lineTo(padL + pw, m.zd);
    g.stroke();
    g.restore();

    // 2) 左侧接地标记 (接地符号+箭头), 贴在栅格左边界外侧
    //    零位太靠下时把接地符号翻到线的上方, 不跑出画布
    const flip = (m.zd + 19 * k > padT + ph) ? -1 : 1;
    g.save();
    g.strokeStyle = m.color;
    g.fillStyle = m.color;
    g.lineWidth = 1.7 * Math.min(1.5, k);
    g.lineCap = 'butt';
    // 小三角箭头: 尖端顶着栅格左边界, 指向零位高度
    g.beginPath();
    g.moveTo(padL, m.zd);
    g.lineTo(padL - 6.5 * k, m.zd - 3.8 * k);
    g.lineTo(padL - 6.5 * k, m.zd + 3.8 * k);
    g.closePath();
    g.fill();
    // 连接线: 箭头尾部 → 左折 → 竖杆向下到接地第一横
    g.beginPath();
    g.moveTo(padL - 6.5 * k, m.zd);
    g.lineTo(padL - 12 * k, m.zd);
    g.lineTo(padL - 12 * k, m.zd + flip * 9 * k);
    g.stroke();
    // 接地符号三横: 上宽下窄
    [[9 * k, 7 * k], [12.4 * k, 4.4 * k], [15.8 * k, 1.8 * k]].forEach(([dy, hw]) => {
      g.beginPath();
      g.moveTo(padL - 12 * k - hw, m.zd + flip * dy);
      g.lineTo(padL - 12 * k + hw, m.zd + flip * dy);
      g.stroke();
    });
    // 通道号 (实机是 "1"/"2" 放在接地符号左侧)
    g.font = `700 ${(12 * k).toFixed(1)}px "JetBrains Mono", Consolas, monospace`;
    g.textAlign = 'right';
    g.textBaseline = 'middle';
    g.fillText(String(m.ch), padL - 21.5 * k, m.zd + 1 * k);
    g.restore();
  });

  // ---- 角落读数 (像真机的 HUD) ----
  g.textAlign = 'left';
  g.font = font;
  let hx = padL + 2 * k;
  chs.forEach(ch => {
    const vw = view[ch];
    g.fillStyle = SCOPE_CH[ch].color;
    // 跟随仪器时顺带给出波形占几格 —— 与面板上看到的高度一致, 也解释为什么线这么平
    let tag = vw.fit ? ' 适配' : '';
    if (!vw.fit && vw.vdiv > 0 && vw.y.length) {
      let lo2 = Infinity, hi2 = -Infinity;
      for (const v of vw.y) { if (v < lo2) lo2 = v; if (v > hi2) hi2 = v; }
      const spanDiv = (hi2 - lo2) / vw.vdiv;
      if (isFinite(spanDiv) && spanDiv > 0) tag += ` · ${spanDiv.toFixed(spanDiv < 10 ? 1 : 0)}格`;
    }
    const label = `${SCOPE_CH[ch].name} ${fmtDivV(vw.vdiv || 0)}/div${tag}`;
    g.fillText(label, hx, padT - 7 * k);
    hx += g.measureText(label).width + 16 * k;      // 按实际文字宽度推进, 窄画面也不会挤成一团
  });
  // 横轴分度值（时基/div）与纵轴 V/div 一起放在图表顶部 HUD
  if (tdiv) {
    const tlabel = `时基 ${fmtTime(tdiv)}/div`;
    g.fillStyle = cText;
    g.fillText(tlabel, hx, padT - 7 * k);
    hx += g.measureText(tlabel).width + 16 * k;
  }
  if (o.hudRight) {
    g.textAlign = 'right';
    const rx = padL + pw;
    const room = rx - (hx + 4 * k);                 // 右侧文本可用的宽度
    let txt = o.hudRight;
    if (g.measureText(txt).width > room && txt.includes(' · ')) {
      txt = txt.split(' · ')[0];                    // 挤不下时只保留第一段 (高清 / 帧率)
    }
    if (g.measureText(txt).width <= room) {
      g.fillStyle = cText2;
      g.fillText(txt, rx, padT - 7 * k);
    }
  }

}

async function scopeAction(devId, action) {
  if (action === 'shot') return scopeShot(devId);
  if (action === 'fit') {
    S.scopeFit = !(S.scopeFit === true);
    const sec = $('#view-' + devId);
    const btn = sec && $('[data-sact="fit"]', sec);
    if (btn) btn.classList.toggle('sel', S.scopeFit === true);
    const d = curDev();
    if (d) drawScope(d);
    return;
  }
  try {
    const r = await api('/api/scope/action', { dev: devId, action });
    render(r);
  } catch (e) {
    toast(e.message, true);
  }
}

/* ------------------------------------------------------------------ */
/* 示波器高清截图：取一帧原始记录（停采后最多 10 万点 / 50 MSa/s）      */
/* 运行中会短暂停采约 0.3 秒再自动恢复 RUN（后端 /api/scope/capture）  */
/* ------------------------------------------------------------------ */
const SCOPE_SHOT_W = 1500, SCOPE_SHOT_H = 900, SCOPE_SHOT_SCALE = 2;  // 输出 3000×1800 PNG

function buildScopeShotCanvas(cap) {
  // 后端通道帧 → 与 d.wave 相同的绘图结构 (ch1/ch2)
  const wave = {};
  Object.keys(cap.channels || {}).forEach(k => {
    const c = cap.channels[k];
    if (!c || !c.y || !c.y.length) return;
    wave['ch' + k] = {
      y: c.y, x0: c.x0 || 0, dx: c.dx || 0, dx0: c.dx || 0,
      n0: c.n_original || c.n || c.y.length, vdiv: c.vdiv || 0, off: c.off || 0,
    };
  });
  const cv = document.createElement('canvas');
  cv.width = SCOPE_SHOT_W * SCOPE_SHOT_SCALE;
  cv.height = SCOPE_SHOT_H * SCOPE_SHOT_SCALE;
  const g = cv.getContext('2d');
  g.setTransform(SCOPE_SHOT_SCALE, 0, 0, SCOPE_SHOT_SCALE, 0, 0);
  const css = getComputedStyle(document.documentElement);
  const bg = css.getPropertyValue('--panel').trim() || '#111821';
  const d = new Date();
  const p2 = n => String(n).padStart(2, '0');
  const stamp = `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} `
    + `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
  const w0 = wave.ch1 || wave.ch2;
  const npts = w0 ? (w0.n0 || 0) : 0;
  const chs = Object.keys(wave).map(k => k.slice(2)).join('/');
  paintScope(g, SCOPE_SHOT_W, SCOPE_SHOT_H, {
    wave,
    sc: { tdiv: cap.tdiv || 0, trig: cap.trig || 0, srate: cap.srate || 0, fps: 0 },
    connected: true, run: !!cap.run, fit: S.scopeFit === true,
    hudRight: `高清 · CH${chs} · 原始记录 ${npts} 点 · ${stamp}`,
    bg,
  });
  return cv;
}

function canvasToBlob(cv) {
  return new Promise((resolve, reject) => {
    cv.toBlob(b => (b ? resolve(b) : reject(new Error('生成图片失败'))), 'image/png');
  });
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result || '').split(',').pop() || '');
    fr.onerror = () => reject(fr.error || new Error('读取图片失败'));
    fr.readAsDataURL(blob);
  });
}

async function savePng(blob, fileName) {
  const bridge = window.pywebview && window.pywebview.api;
  if (bridge && bridge.save_png) {
    const b64 = await blobToBase64(blob);
    const r = await bridge.save_png(b64, fileName);
    if (!r || r.cancelled) return null;
    if (!r.ok) throw new Error(r.error || '保存失败');
    return r.path;
  }
  // 浏览器模式：触发下载
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
  return fileName;
}

async function scopeShot(devId) {
  const sec = $('#view-' + devId);
  const btn = sec && $('[data-sact="shot"]', sec);
  if (btn && btn.disabled) return;
  const dev = STATUS && STATUS.devices.find(x => x.id === devId);
  if (dev && !dev.connected) { toast('示波器未连接', true); return; }
  if (btn) { btn.disabled = true; btn.textContent = '抓取中…'; }
  try {
    const cap = await api('/api/scope/capture', { dev: devId, max_points: 0 });
    const cv = buildScopeShotCanvas(cap);
    const blob = await canvasToBlob(cv);
    const d = new Date();
    const p2 = n => String(n).padStart(2, '0');
    const name = `示波器截图_${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}_`
      + `${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}.png`;
    const saved = await savePng(blob, name);
    if (saved) {
      toast(`高清截图已保存${cap.was_run ? '（已自动恢复 RUN）' : ''}\n${saved}`);
    }
  } catch (e) {
    toast(e.message || String(e), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '高清截图'; }
  }
}

function renderCurves(st) {
  const dev = curDev();
  if (!dev) return;
  const spec = ROLE_PANELS[dev.role];
  if (spec) spec.curves(st);
}

/* 原始数据表取样：最新在上，行间隔 >=0.75s，最多 n 行 */
function sampleRows(hist, n) {
  const rows = [];
  for (let i = hist.length - 1; i >= 0 && rows.length < n; i--) {
    const h = hist[i];
    if (rows.length && rows[rows.length - 1].t - h.t < 0.75) continue;
    rows.push(h);
  }
  return rows;
}

const pad2 = n => String(n).padStart(2, '0');
function fmtClock(t) {
  const d = new Date(t * 1000);
  return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
}

/* 电压/电流/功率显示：统一固定 6 位小数补零——所有通道、卡片、游标、
   数据表、总功率位数完全一致（后端数据不截断，显示格式统一 6 位） */
function fmtV(x) {
  if (x == null || !isFinite(x)) return '—';
  return Number(x).toFixed(6);
}
function fmtI(x) {
  if (x == null || !isFinite(x)) return '—';
  return Number(x).toFixed(6);
}
function fmtP(x) {
  if (x == null || !isFinite(x)) return '—';
  return Number(x).toFixed(6);
}

function rowsHtml(rows, get, t0) {
  if (!rows.length) return '<tr><td colspan="4" class="td-empty">—</td></tr>';
  // 固定 6 位小数补零，列内位数一致；CSS 左对齐
  const f = x => (x == null ? '—' : Number(x).toFixed(6));
  return rows.map(h => {
    const a = get ? get(h) : null;
    return '<tr><td>' + fmtClock(h.t) + '</td>'
      + '<td class="col-v">' + f(a ? a[0] : null) + '</td>'
      + '<td class="col-i">' + f(a ? a[1] : null) + '</td>'
      + '<td class="col-p">' + f(a ? a[2] : null) + '</td></tr>';
  }).join('');
}

/* 横轴固定窗口：只取最近 secs 秒数据；secs=0 表示自动 */
function windowHist(hist, secs) {
  if (!secs || hist.length < 2) return hist;
  const cut = hist[hist.length - 1].t - secs;
  let start = 0;
  while (start < hist.length - 2 && hist[start].t < cut) start++;
  return hist.slice(start);
}

/* 电源曲线单元：按逻辑输出动态创建（组合模式下成员合并为一格） */
const powerCellStamps = {};
function ensurePowerCells(d) {
  const devStamp = S.combo[d.id] || 'none';
  if (powerCellStamps[d.id] === devStamp) return;
  powerCellStamps[d.id] = devStamp;
  const sec = $('#view-' + d.id);
  const row = $('.curve-row', sec), trow = $('.table-row', sec);
  row.innerHTML = '';
  trow.innerHTML = '';
  S.powerCells[d.id] = logicalOutputs(d.id).map((o, k) => {
    const cell = document.createElement('div');
    cell.className = 'curve-cell';
    cell.innerHTML = `<div class="cell-head"><b>${o.label}</b><span class="cell-state"></span></div>`
      + '<div class="cell-body"><canvas></canvas><div class="empty-tip">输出未开启</div></div>';
    const tcell = document.createElement('div');
    tcell.className = 'cell-table';
    tcell.innerHTML = '<table><thead><tr><th>时间 s</th><th>U/V</th><th>I/A</th><th>P/W</th></tr></thead>'
      + '<tbody><tr><td colspan="4" class="td-empty">—</td></tr></tbody></table>';
    row.appendChild(cell);
    trow.appendChild(tcell);
    const ref = {
      out: o,
      cv: cell.querySelector('canvas'),
      tip: cell.querySelector('.empty-tip'),
      st: cell.querySelector('.cell-state'),
      tbody: tcell.querySelector('tbody'),
    };
    bindCursor(ref.cv, 'power', d.id, k + 1);
    return ref;
  });
  S.cursor = { dev: '', kind: '', idx: -1, cell: 0 };
  S.curveStamp = '';
}

/* 电源：每台设备每逻辑输出一张横向小图 */
function renderPowerCurves(st) {
  const hist = st.history || [];
  const last = hist.length ? hist[hist.length - 1] : null;
  const span = last && hist.length > 1 ? Math.max(0, last.t - hist[0].t) : 0;
  const devs = st.devices.filter(x => x.role === 'power');

  const onMask = devs.map(d =>
    [1, 2, 3].map(c => (d.channels[c] && d.channels[c].on) ? 1 : 0).join('')).join('');
  const stamp = `power:${hist.length}:${last ? last.t : 0}:${onMask}:${S.axis.px}:${S.axis.py}:`
    + devs.map(d => S.combo[d.id] + ':' + (S.comboLive[d.id] || 'n')).join(',');
  if (stamp === S.curveStamp) return;
  S.curveStamp = stamp;

  const view = windowHist(hist, S.axis.px);
  const xs = view.map(h => h.t - view[0].t);

  devs.forEach(d => {
    ensurePowerCells(d);
    const sec = $('#view-' + d.id);
    const winEl = $('.curve-win', sec);
    if (winEl) {
      winEl.textContent = S.axis.px > 0
        ? `窗口 ${S.axis.px} s · 缓存 ${span.toFixed(0)} s`
        : `最近 ${span.toFixed(0)} s`;
    }
    const cells = S.powerCells[d.id] || [];
    const live = liveComboOf(d.id);
    cells.forEach((cd, k) => {
      const o = cd.out;
      const cv = cd.cv, tip = cd.tip, stEl = cd.st;
      const membersOn = o.chs.filter(c => d.channels[c] && d.channels[c].on);
      let engaged, occupied, on;
      if (o.combo) {
        engaged = S.comboLive[d.id] === o.mode;
        occupied = !engaged && membersOn.length > 0;
        on = engaged && membersOn.length === o.chs.length;
      } else {
        const c = o.chs[0];
        occupied = !!(live && live.chs.includes(c) && d.channels[c] && d.channels[c].on);
        on = !occupied && membersOn.length === 1;
      }
      if (stEl) {
        stEl.textContent = !d.connected ? '未连接'
          : occupied ? '成员占用中'
          : on ? '输出中' : '输出未开启';
        stEl.className = 'cell-state' + (on ? ' on' : (occupied ? ' occ' : ''));
      }
      if (cd.tbody) {
        // 表格用最近的原始点（recent），曲线才用降采样后的 history
        const recent = (st.recent && st.recent.length) ? st.recent : hist;
        cd.tbody.innerHTML = rowsHtml(sampleRows(recent, 200),
          h => combinedPoint(histPayload(h, d.id), o), recent.length ? recent[0].t : 0);
      }
      if (hist.length < 2) {
        const ctx = cv.getContext('2d');
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, cv.width, cv.height);
        if (tip) {
          tip.style.display = 'flex';
          tip.textContent = !d.connected ? '未连接' : '正在采集…';
        }
        S.geom[`p:${d.id}:${k + 1}`] = null;
        return;
      }
      if (tip) tip.style.display = 'none';
      const g = plot(cv, {
        xs,
        ymax: S.axis.py,
        units: { l: 'V', r: 'A', r2: 'W' },
        panels: [{
          label: '',
          names: ['电压 V', '电流 A', '功率 W'],
          lc: '#4f9cf9', rc: '#2dd4bf', wc: '#f0a83c',
          series: [
            { vals: view.map(h => combinedPoint(histPayload(h, d.id), o)[0]), color: '#4f9cf9', width: 1.9 },
            { vals: view.map(h => combinedPoint(histPayload(h, d.id), o)[1]), color: '#2dd4bf', width: 1.7, axis: 'right' },
            { vals: view.map(h => combinedPoint(histPayload(h, d.id), o)[2]), color: '#f0a83c', axis: 'right2', width: 1.6 },
          ],
        }],
      });
      S.geom[`p:${d.id}:${k + 1}`] = g;
      if (!g || S.cursor.kind !== 'power' || S.cursor.dev !== d.id) return;
      drawCursor(g, S.cursor.idx, S.cursor.cell === k + 1);
    });
  });
}

/* 负载：每台设备一张图，同表 U/I/W */
function renderLoadCurves(st) {
  const hist = st.history || [];
  const last = hist.length ? hist[hist.length - 1] : null;
  const span = last && hist.length > 1 ? Math.max(0, last.t - hist[0].t) : 0;
  const devs = st.devices.filter(x => x.role === 'load');

  const onMask = devs.map(d => (d.on ? 1 : 0)).join('');
  const stamp = `load:${hist.length}:${last ? last.t : 0}:${onMask}:${S.axis.lx}:${S.axis.ly}`;
  if (stamp === S.curveStamp) return;
  S.curveStamp = stamp;

  const view = windowHist(hist, S.axis.lx);
  const xs = view.map(h => h.t - view[0].t);
  const pick = (arr, i) => (arr && arr[i] != null ? Number(arr[i]) : null);

  devs.forEach(d => {
    const sec = $('#view-' + d.id);
    if (!sec) return;
    const canvas = $('.curve-single canvas', sec);
    const tip = $('.curve-single .empty-tip', sec);
    const winEl = $('.curve-win', sec);
    const ltb = $('.load-table tbody', sec);
    const recent = (st.recent && st.recent.length) ? st.recent : hist;
    if (ltb) ltb.innerHTML = rowsHtml(sampleRows(recent, 200), h => histPayload(h, d.id).load, recent.length ? recent[0].t : 0);

    if (hist.length < 2) {
      const ctx = canvas.getContext('2d');
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (tip) {
        tip.style.display = 'flex';
        tip.textContent = d.connected ? '正在采集…' : '连接设备后开始采集';
      }
      if (winEl) winEl.textContent = '最近 0 s';
      S.geom[`l:${d.id}`] = null;
      return;
    }
    if (tip) tip.style.display = 'none';
    if (winEl) {
      winEl.textContent = S.axis.lx > 0
        ? `窗口 ${S.axis.lx} s · 缓存 ${span.toFixed(0)} s`
        : `最近 ${span.toFixed(0)} s`;
    }

    const g = plot(canvas, {
      xs,
      ymax: S.axis.ly,
      units: { l: 'V', r: 'A', r2: 'W' },
      panels: [{
        label: '',
        names: ['电压 V', '电流 A', '功率 W'],
        lc: '#4f9cf9', rc: '#2dd4bf', wc: '#f0a83c',
        series: [
          { vals: view.map(h => pick(histPayload(h, d.id).load, 0)), color: '#4f9cf9', width: 2 },
          { vals: view.map(h => pick(histPayload(h, d.id).load, 1)), color: '#2dd4bf', width: 1.8, axis: 'right' },
          { vals: view.map(h => pick(histPayload(h, d.id).load, 2)), color: '#f0a83c', axis: 'right2', width: 1.7 },
        ],
      }],
    });
    S.geom[`l:${d.id}`] = g;
    if (g && S.cursor.kind === 'load' && S.cursor.dev === d.id) drawCursor(g, S.cursor.idx, true);
  });
}

/* ------------------------------------------------------------------ */
/* 渲染：日志 / 扫描                                                   */
/* ------------------------------------------------------------------ */
function renderLogs(st) {
  const alerts = st.alerts || [];
  $('#log-badge').textContent = alerts.length || 0;
  $('#log-count').textContent = alerts.length ? `${alerts.length} 条` : '0 条';

  const newest = alerts.length ? alerts[0].t : 0;
  if (newest === S.lastAlertsTs) return;
  S.lastAlertsTs = newest;
  $('#logList').innerHTML = alerts.slice(0, 60).map(a => {
    const d = new Date(a.t * 1000);
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const ss = String(d.getSeconds()).padStart(2, '0');
    return `<div class="item ${a.level}"><span class="t">${hh}:${mm}:${ss}</span><span class="m">${escapeHtml(a.text)}</span></div>`;
  }).join('');
}

function fillDevSelect(sel, devs) {
  if (!sel) return;
  const keep = sel.value;
  sel.innerHTML = devs.length
    ? devs.map(d => `<option value="${d.id}">${escapeHtml(d.name)} · ${d.model}</option>`).join('')
    : '<option value="">（无可用设备）</option>';
  if (devs.some(d => d.id === keep)) sel.value = keep;
}

function renderSweep(st) {
  const sw = st.sweep;
  const pct = sw.total ? Math.round(sw.progress / sw.total * 100) : 0;
  $('#sweep-progress').style.width = pct + '%';
  $('#sweep-text').textContent = sw.running
    ? `${sw.progress} / ${sw.total} 点 (${pct}%) · ${sw.message || '扫描中'}`
    : (sw.points.length ? `${sw.points.length} 点 · ${sw.message || '就绪'}` : '—');

  $('#sweep-start').disabled = sw.running;
  $('#sweep-stop').disabled = !sw.running;
  $('#sweep-badge').textContent = sw.running ? '扫描中' : (sw.points.length ? '已完成' : '就绪');
  $('#sweep-badge').className = 'badge' + (sw.running ? ' warn' : (sw.points.length ? ' ok' : ''));
  $('#sweep-csv').disabled = !sw.points.length;

  fillDevSelect($('#sweep-pdev'), st.devices.filter(d => d.role === 'power'));
  fillDevSelect($('#sweep-ldev'), st.devices.filter(d => d.role === 'load'));

  // 扫描类型决定横轴含义
  const typeSel = $('#sweep-type');
  if (typeSel) {
    $('#sweep-src').textContent = typeSel.value === 'psu' ? '横轴：电源电压 V' : '横轴：负载电流 A';
  }

  const showP = !!S.showP.sweep;
  const tg = $('#sweep-ptoggle');
  if (tg) {
    tg.classList.toggle('on', showP);
    tg.setAttribute('aria-pressed', String(showP));
  }
  const lgI = $('#sweep-ilg'), lgP = $('#sweep-plg');
  if (lgI) lgI.classList.toggle('off', showP);
  if (lgP) lgP.classList.toggle('off', !showP);

  const key = `${sw.points.length}:${showP}`;
  if (key === S.lastSweepKey) return;
  S.lastSweepKey = key;
  if (!sw.points.length) {
    $('#sweep-tip').style.display = 'flex';
    return;
  }

  $('#sweep-tip').style.display = 'none';
  const right = showP
    ? { vals: sw.points.map(p => p.p), color: '#f0a83c', axis: 'right', width: 1.9, dash: [3, 3] }
    : { vals: sw.points.map(p => p.i), color: '#2dd4bf', axis: 'right', width: 2, dash: [7, 4] };
  plot($('#sweepCanvas'), {
    xs: sw.points.map(p => p.set),
    xUnit: typeSel && typeSel.value === 'psu' ? ' V' : ' A',
    panels: [{
      label: '',
      ru: showP ? 'W' : 'A',
      series: [
        { vals: sw.points.map(p => p.v), color: '#4f9cf9', axis: 'left', width: 2.2 },
        right,
      ],
    }],
  });
}

/* ------------------------------------------------------------------ */
let STATUS = null;

function render(st) {
  STATUS = st;
  S.ports = st.ports || [];
  const verEl = $('#app-ver');
  if (verEl && st.app_version && !manualCheckBusy) verEl.textContent = 'v' + st.app_version;
  maybeShowUpdateDialog(st.update);
  ensurePanels(st);
  if (!S.booted) {
    S.booted = true;
    setView(st.devices.length ? st.devices[0].id : 'sweep');
  }
  renderNav(st);
  st.devices.forEach(d => {
    const spec = ROLE_PANELS[d.role];
    if (spec) spec.render(st, d);
  });
  renderCurves(st);
  renderLogs(st);
  renderRecordings(st);
  renderSweep(st);
  if (S.view === 'sweep') renderLink(st);
}

/* ---------------- 自动更新 ---------------- */
let updateCtx = null;      // 当次弹窗对应的 update 状态
let updateBusy = false;

function maybeShowUpdateDialog(up, force) {
  if (!up || !up.available || updateBusy) return;
  const mask = $('#update-mask');
  if (mask.style.display === 'flex') return;
  if (!force) {
    let ignored = null;
    try { ignored = localStorage.getItem('itech.update.ignore'); } catch (e) { /* 忽略 */ }
    if (ignored === up.latest) return;        // 用户已忽略此版本
  }
  if (updateCtx && updateCtx.latest === up.latest) return;
  updateCtx = up;
  $('#update-body').innerHTML =
    `当前版本 <b>v${STATUS.app_version}</b> → 最新版本 <b>v${up.latest}</b><br>` +
    `更新将通过 GitHub 下载安装包，<b>不会强制更新</b>；` +
    `便携版更新完成后需关闭并重新打开程序。`;
  mask.style.display = 'flex';
}

function closeUpdateDialog() {
  $('#update-mask').style.display = 'none';
  updateCtx = null;
}

async function confirmUpdate() {
  if (!updateCtx || updateBusy) return;
  const btn = $('#update-ok');
  updateBusy = true;
  btn.disabled = true;
  btn.textContent = '下载中…';
  try {
    const r = await api('/api/update/download', {});
    closeUpdateDialog();
    if (r.mode === 'dev' && r.url) { window.open(r.url, '_blank'); }
    toast(r.message);
  } catch (e) {
    toast(e.message, true);
  } finally {
    updateBusy = false;
    btn.disabled = false;
    btn.textContent = '立即更新';
  }
}

function skipUpdate() {
  if (updateCtx) {
    try { localStorage.setItem('itech.update.ignore', updateCtx.latest); } catch (e) { /* 忽略 */ }
  }
  closeUpdateDialog();
}

/* 手动检查更新: 点击顶栏版本徽章触发, 结果即时反馈 */
let manualCheckBusy = false;
async function manualCheckUpdate() {
  if (manualCheckBusy) return;
  const verEl = $('#app-ver');
  manualCheckBusy = true;
  const old = verEl ? verEl.textContent : '';
  if (verEl) verEl.textContent = '检测中…';
  try {
    const up = await api('/api/update/check', {});
    if (STATUS) STATUS.update = up;
    if (up.available) {
      maybeShowUpdateDialog(up, true);        // 手动检查: 即使此前忽略过也弹
    } else if (up.error) {
      toast(up.error, true);
    } else if (up.latest) {
      toast(`当前已是最新版本 v${STATUS.app_version}（GitHub 最新 v${up.latest}）`);
    } else {
      toast(`当前已是最新版本 v${STATUS.app_version}`);
    }
  } catch (e) {
    toast('检查更新失败：' + e.message, true);
  } finally {
    manualCheckBusy = false;
    if (verEl) verEl.textContent = old;
  }
}

async function tick() {
  let delay = 700;
  try {
    const dev0 = curDev();
    const watching = dev0 && dev0.role === 'scope' && dev0.connected;
    const st = await api(watching ? `/api/status?watch=${dev0.id}` : '/api/status');
    render(st);
    // 正在看运行中的示波器 → 高频拉取, 别让 700ms 的状态轮询成为刷新瓶颈
    const dev = curDev();
    const rate = S.scopeRate || 'mid';
    if (dev && dev.role === 'scope' && dev.connected && dev.run && rate !== 'pause') {
      delay = rate === 'fast' ? 100 : (rate === 'slow' ? 300 : 150);
    }
  } catch (e) {
    console.warn(e);
  }
  setTimeout(tick, delay);
}

/* ------------------------------------------------------------------ */
/* 串口                                                               */
/* ------------------------------------------------------------------ */
function fillPortSelect() {
  const sel = $('#dev-port');
  const dev = curDev();
  const role = dev ? dev.role : 'power';
  const ports = S.ports || [];
  const cfg = dev ? (S.cfg[dev.id] || {}) : {};

  if (!ports.length) {
    sel.innerHTML = '<option value="">未发现串口</option>';
    return;
  }
  sel.innerHTML = ports.map(p =>
    `<option value="${p.device}">${p.device}${p.description ? ' — ' + p.description : ''}</option>`
  ).join('');

  const want = cfg.port;
  const exists = ports.some(p => p.device === want);
  if (exists) {
    sel.value = want;
  } else {
    // 未指定时：电源取第一个口，负载取第二个口（如果存在）
    const idx = role === 'load' && ports.length > 1 ? 1 : 0;
    sel.value = ports[idx].device;
    if (dev) S.cfg[dev.id].port = sel.value;
  }
}

// 波特率下拉按当前设备型号渲染 (型号支持的档位来自后端 model_specs;
// IT8510 老款仅 4800, IT8500+ 系列无 115200, IT6302 无 115200/19200)
function modelSpec(dev) {
  if (!dev) return null;
  return ((STATUS || {}).model_specs || {})[dev.role]?.[dev.model] || null;
}

function fillBaudSelect() {
  const sel = $('#dev-baud');
  const dev = curDev();
  const cfg = dev ? (S.cfg[dev.id] || {}) : {};
  const spec = modelSpec(dev);
  const rates = (spec && spec.baud_rates?.length) ? spec.baud_rates : [4800, 9600, 19200, 38400];
  const defBaud = spec?.baud_default || rates[0];
  sel.innerHTML = rates.map(b => `<option value="${b}">${b}</option>`).join('');
  // 上次记住的波特率仍在该型号支持列表内则沿用, 否则取型号默认
  const want = cfg.baud && rates.includes(cfg.baud) ? cfg.baud : defBaud;
  sel.value = String(want);
  if (dev) S.cfg[dev.id].baud = want;
}

async function refreshPorts(notify) {
  try {
    const r = await api('/api/ports');
    S.ports = r.ports || [];
    fillPortSelect();
    if (notify) toast(S.ports.length ? `发现 ${S.ports.length} 个串口` : '未发现串口', !S.ports.length);
  } catch (e) {
    if (notify) toast(e.message, true);
  }
}

/* ------------------------------------------------------------------ */
/* 导出                                                               */
/* ------------------------------------------------------------------ */
async function exportCsv(role) {
  const labels = { sweep: '扫描数据' };
  const bridge = window.pywebview && window.pywebview.api;

  if (bridge && bridge.save_csv) {
    try {
      const r = await bridge.save_csv(role);
      if (!r || r.cancelled) return;
      if (r.ok) toast(`${labels[role] || role}已保存\n${r.path}`);
      else toast(r.error || '保存失败', true);
    } catch (e) {
      toast('保存失败：' + e, true);
    }
    return;
  }
  window.location.href = `/api/export.csv?role=${role}`;
}

/* ------------------------------------------------------------------ */
/* 数据记录：开始记录 → 记录条目 → 结束记录时写出 CSV                   */
/* ------------------------------------------------------------------ */
let recCtx = null;      // {dev, role, devName}
let recMode = 'single'; // single=单路（仅单选） / multi=多路

function renderRecChans() {
  const chans = $('#rec-chans');
  if (!recCtx || recCtx.role !== 'power') {
    chans.innerHTML = '<div class="rec-role-tip">电子负载 · 电压 / 电流 / 功率（含工作模式）</div>';
    return;
  }
  // 按当前输出结构（独立三路 / 组合+独立）生成记录对象
  const outs = logicalOutputs(recCtx.dev);
  chans.innerHTML = outs.map((o, k) => {
    const type = recMode === 'single' ? 'radio' : 'checkbox';
    const checked = recMode === 'single' ? (k === 0 ? ' checked' : '') : ' checked';
    return `<label class="check"><input type="${type}" name="rec-ch" value="${k}"${checked}><span>${o.label}</span></label>`;
  }).join('');
}

function openRecDialog(devId) {
  const dev = STATUS ? STATUS.devices.find(d => d.id === devId) : null;
  if (!dev) return;
  recCtx = { dev: devId, role: dev.role, devName: dev.name };
  recMode = 'single';
  $$('#rec-mode-row .rec-mode').forEach(b => b.classList.toggle('sel', b.dataset.m === 'single'));
  $('#rec-mode-row').style.display = dev.role === 'power' ? '' : 'none';
  renderRecChans();
  const d = new Date();
  const pad = n => String(n).padStart(2, '0');
  const stamp = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  $('#rec-path').value = `${dev.name.replace(' ', '')}记录_${stamp}.xlsx`;
  let dir = '';
  try { dir = localStorage.getItem('itech.recdir') || ''; } catch (e) { /* 忽略 */ }
  $('#rec-dir').value = dir;
  try { $('#rec-iv').value = localStorage.getItem('itech.reciv') || '0.8'; } catch (e) { /* 忽略 */ }
  $('#rec-mask').style.display = 'flex';
  $('#rec-path').focus();
}

function closeRecDialog() {
  $('#rec-mask').style.display = 'none';
  recCtx = null;
}

async function confirmRec() {
  if (!recCtx) return;
  let outputs = null;
  if (recCtx.role === 'power') {
    const outs = logicalOutputs(recCtx.dev);
    const sel = $$('#rec-chans input:checked').map(c => parseInt(c.value, 10));
    if (!sel.length) { toast('请至少选择一个记录对象', true); return; }
    outputs = sel.map(k => ({
      chs: outs[k].chs,
      series: outs[k].combo ? outs[k].combo.series : false,
      label: outs[k].label,
    }));
  }
  const name = $('#rec-path').value.trim();
  if (!name) { toast('请填写保存文件名', true); return; }
  const dir = $('#rec-dir').value.trim();
  const path = dir ? dir.replace(/[\\/]+$/, '') + '/' + name : name;
  const interval = parseFloat($('#rec-iv').value) || 0.8;
  try {
    await api('/api/record/start', { dev: recCtx.dev, outputs, path, interval });
    try { localStorage.setItem('itech.recdir', dir); } catch (e) { /* 忽略 */ }
    try { localStorage.setItem('itech.reciv', $('#rec-iv').value); } catch (e) { /* 忽略 */ }
    closeRecDialog();
    toast('记录已开始，点击「结束记录」导出 Excel');
  } catch (e) { toast(e.message, true); }
}

let exportCtx = null;   // {id, path, count, dev}

function openExportDialog(info) {
  exportCtx = info;   // {id, path, count, dev}
  const dev = STATUS ? STATUS.devices.find(d => d.id === info.dev) : null;
  $('#export-info').textContent =
    `记录 #${info.id} · ${dev ? dev.name : ''} · ${info.count} 点 → ${info.path}`;
  $('#export-overview').checked = true;
  $('#export-chart').checked = true;
  $('#export-mask').style.display = 'flex';
}

function closeExportDialog() {
  $('#export-mask').style.display = 'none';
  exportCtx = null;
}

async function confirmExport() {
  if (!exportCtx) return;
  const btn = $('#export-ok');
  btn.disabled = true;
  btn.textContent = '导出中…';
  try {
    const r = await api('/api/record/export', {
      id: exportCtx.id,
      overview: $('#export-overview').checked,
      chart: $('#export-chart').checked,
    });
    toast(`已导出 Excel（${r.count} 点）\n${r.path}`);
    closeExportDialog();
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = '导出 Excel';
  }
}

async function discardPending(id) {
  try { await api('/api/record/discard', { id }); } catch (e) { toast(e.message, true); }
}

async function stopRecording(id, btn) {
  btn.disabled = true;
  btn.textContent = '结束中…';
  try {
    const r = await api('/api/record/stop', { id });
    toast(`记录 #${r.id} 已结束（${r.count} 点），请选择导出内容`);
    openExportDialog({ id: r.id, path: r.path, count: r.count, dev: r.dev });
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false;
    btn.textContent = '结束记录';
  }
}

function renderRecordings(st) {
  const recs = st.recordings || [];
  const pendings = st.pending || [];
  st.devices.forEach(d => {
    const sec = $('#view-' + d.id);
    if (!sec) return;
    const bar = $('.rec-bar', sec);
    if (!bar) return;                // 示波器面板没有记录条 (不支持记录导出)
    const list = recs.filter(r => r.dev === d.id);
    const pends = pendings.filter(r => r.dev === d.id);
    // 负载只有一路：记录中直接隐藏「开始记录」按钮，防止重复开启
    if (d.role === 'load') {
      const btn = $('[data-act="rec"]', sec);
      if (btn) btn.style.display = list.length ? 'none' : '';
    }
    // 服务端已结束/已丢弃的条目自动移除
    bar.querySelectorAll('.rec-item').forEach(el => {
      const keep = list.some(r => String(r.id) === el.dataset.id)
        || pends.some(r => 'p' + r.id === el.dataset.id);
      if (!keep) el.remove();
    });
    if (!list.length && !pends.length) { bar.style.display = 'none'; return; }
    bar.style.display = 'flex';
    list.forEach(r => {
      let el = bar.querySelector(`.rec-item[data-id="${r.id}"]`);
      if (!el) {
        el = document.createElement('div');
        el.className = 'rec-item';
        el.dataset.id = String(r.id);
        const what = r.role === 'power' && r.outputs && r.outputs.length
          ? r.outputs.map(o => o.label).join(' + ')
          : escapeHtml(d.name);
        const t0 = new Date(r.t0 * 1000);
        const pad = n => String(n).padStart(2, '0');
        el.innerHTML =
          `<i class="rec-dot"></i>` +
          `<span class="rec-txt">记录中 · ${what} · ${Math.round((r.interval || 0.8) * 10) / 10}s/点 · 自 ${pad(t0.getHours())}:${pad(t0.getMinutes())}:${pad(t0.getSeconds())} · <b class="rec-count">0</b> 点</span>` +
          `<button class="tiny ghost rec-stop">结束记录</button>`;
        el.querySelector('.rec-stop').onclick = ev => stopRecording(r.id, ev.target);
        bar.appendChild(el);
      }
      const cnt = el.querySelector('.rec-count');
      if (cnt) cnt.textContent = r.count;
    });
    // 已结束待导出的条目
    pends.forEach(r => {
      const pid = 'p' + r.id;
      let el = bar.querySelector(`.rec-item[data-id="${pid}"]`);
      if (!el) {
        el = document.createElement('div');
        el.className = 'rec-item done';
        el.dataset.id = pid;
        el.innerHTML =
          `<i class="rec-dot" style="background:var(--dim-3,#888)"></i>` +
          `<span class="rec-txt">记录 #${r.id} 已结束 · ${r.count} 点 · 未导出</span>` +
          `<button class="tiny ghost pend-discard">丢弃</button>` +
          `<button class="tiny pend-export">导出 Excel</button>`;
        el.querySelector('.pend-export').onclick = () =>
          openExportDialog({ id: r.id, path: r.path, count: r.count, dev: r.dev });
        el.querySelector('.pend-discard').onclick = () => discardPending(r.id);
        bar.appendChild(el);
      }
    });
  });
}

/* ------------------------------------------------------------------ */
/* 事件绑定（面板动态生成，事件委托到 document）                        */
/* ------------------------------------------------------------------ */
function bind() {
  // 主题切换
  $('#theme-toggle').onclick = () => {
    THEME = THEME === 'light' ? 'dark' : 'light';
    try { localStorage.setItem('itech.theme', THEME); } catch (e) { /* 忽略 */ }
    applyTheme(THEME);
    S.curveStamp = '';                 // 画布配色随主题重绘
    if (STATUS) renderCurves(STATUS);
  };

  // 接线指引对话框：确认已接线后执行挂起的"开启组合输出"
  let pendingWireOn = null;
  $('#wire-cancel').onclick = () => {
    $('#wire-mask').style.display = 'none';
    pendingWireOn = null;
    toast('已取消：输出状态未改变');
  };
  $('#wire-ok').onclick = async () => {    $('#wire-mask').style.display = 'none';
    const p = pendingWireOn; pendingWireOn = null;
    if (!p) return;
    try {
      // 成员通道原有输出先关闭，再开启组合输出
      for (const c of p.chs) {
        try { await api('/api/power/output', { dev: p.devId, ch: c, on: false }); } catch (e) { /* 忽略 */ }
      }
      for (const c of p.chs) await api('/api/power/output', { dev: p.devId, ch: c, on: true });
      S.comboLive[p.devId] = p.mode;   // 标记：这些通道现已按该组合接通
      saveComboState();
      toast(`${p.label} 输出已开启`);
    } catch (e) { toast(e.message, true); }
  };

  // 组合占用弹窗：关闭组合输出（保留接线），之后可按单路方式开启
  $('#combooff-cancel').onclick = () => {
    $('#combooff-mask').style.display = 'none';
    comboOffCtx = null;
  };
  $('#combooff-ok').onclick = async () => {
    const p = comboOffCtx; comboOffCtx = null;
    $('#combooff-mask').style.display = 'none';
    if (!p) return;
    const members = COMBO[p.mode] ? COMBO[p.mode].chs.slice() : [];
    const st = STATUS && STATUS.devices.find(d => d.id === p.devId);
    try {
      // 1) 关闭组合输出的全部成员通道
      for (const c of members) {
        try { await api('/api/power/output', { dev: p.devId, ch: c, on: false }); } catch (e) { /* 忽略 */ }
      }
      S.comboLive[p.devId] = null;
      saveComboState();
      // 本地同步关闭状态，避免下一次渲染仍用旧 STATUS 把开关闪成 ON
      if (st) members.forEach(c => { if (st.channels[c]) st.channels[c].on = false; });
      // 2) 继续完成用户原本的操作：按单路开启其请求的通道
      let onMsg = '';
      if (p.chs && p.chs.length) {
        for (const c of p.chs) await api('/api/power/output', { dev: p.devId, ch: c, on: true });
        if (st) p.chs.forEach(c => { if (st.channels[c]) st.channels[c].on = true; });
        onMsg = `，${p.chs.map(c => 'CH' + c).join('、')} 已按单路开启`;
      }
      S.curveStamp = '';
      if (STATUS) { renderPowerPanel(STATUS, STATUS.devices.find(d => d.id === p.devId)); renderCurves(STATUS); }
      toast(`已退出组合输出${onMsg}`);
    } catch (e) { toast(e.message, true); }
  };

  // 静态导航：联动测试
  const sweepNav = $('.dev[data-role="sweep"]');
  if (sweepNav) sweepNav.onclick = () => setView('sweep');

  // 添加仪器对话框
  $('#add-inst').onclick = () => {
    if (!STATUS) return;
    const typeSel = $('#add-type'), modelSel = $('#add-model');
    const fillModels = () => {
      const list = (STATUS.models || {})[typeSel.value] || [];
      modelSel.innerHTML = list.map(m => `<option>${m}</option>`).join('');
    };
    typeSel.onchange = fillModels;
    fillModels();
    $('#add-mask').style.display = 'flex';
  };
  $('#add-cancel').onclick = () => { $('#add-mask').style.display = 'none'; };
  $('#add-ok').onclick = async () => {
    const role = $('#add-type').value, model = $('#add-model').value;
    try {
      await api('/api/instrument/add', { role, model });
      $('#add-mask').style.display = 'none';
      toast(`已添加 ${model}，请在连接设置中选择串口连接`);
    } catch (e) { toast(e.message, true); }
  };

  // 点击委托：面板动作 / 组合按钮 / 常用值 / 负载模式
  document.addEventListener('click', ev => {
    // 接线指引警示条内：手动关闭正在输出的成员通道
    const woff = ev.target.closest('[data-wire-off]');
    if (woff && wireCtx) {
      const ch = Number(woff.dataset.wireOff);
      woff.disabled = true;
      api('/api/power/output', { dev: wireCtx.devId, ch, on: false })
        .then(() => {
          toast(`CH${ch} 输出已关闭`);
          const st = STATUS && STATUS.devices.find(d => d.id === wireCtx.devId);
          if (st && st.channels[ch]) st.channels[ch].on = false;   // 本地同步，免等下一轮轮询
          const warn = $('#wire-body .wire-warn');
          if (warn) warn.outerHTML = wireWarnHtml(wireCtx.mode, wireCtx.devId);
        })
        .catch(e => { woff.disabled = false; toast(e.message, true); });
      return;
    }

    const actEl = ev.target.closest('[data-act]');
    if (actEl) {
      const sec = actEl.closest('.view');
      const devId = sec ? sec.dataset.view : null;
      const act = actEl.dataset.act;
      if (act === 'all-on' && devId) {
        api('/api/power/output', { dev: devId, ch: null, on: true })
          .then(() => {
            if (comboMeta(devId)) { S.comboLive[devId] = S.combo[devId]; saveComboState(); }   // 全部 ON 视为按当前结构接通
            toast('三路输出已开启');
          }).catch(e => toast(e.message, true));
      } else if (act === 'all-off' && devId) {
        api('/api/power/output', { dev: devId, ch: null, on: false })
          .then(() => { S.comboLive[devId] = null; saveComboState(); toast('三路输出已关闭'); }).catch(e => toast(e.message, true));
      } else if (act === 'rec' && devId) {
        openRecDialog(devId);
      } else if (act === 'clear-curves') {
        api('/api/history/clear', {})
          .then(() => { S.curveStamp = ''; toast('曲线已清空'); })
          .catch(e => toast(e.message, true));
      }
      return;
    }

    const seg = ev.target.closest('.seg-btn');
    if (seg) {
      const sec = seg.closest('.view');
      const devId = sec.dataset.view;
      const wantCombo = seg.dataset.c === 'combo';
      if (wantCombo === (S.combo[devId] !== 'none')) return;
      const prev = S.combo[devId] || 'none';
      S.combo[devId] = wantCombo ? ($('[data-combo-mode]', sec).value || 's12') : 'none';
      applyCombo(devId, prev, wantCombo);
      return;
    }

    const preset = ev.target.closest('.v-presets button');
    if (preset) {
      const inp = preset.closest('.v-field').querySelector('input');
      inp.value = Number(preset.dataset.v).toFixed(2);
      inp.dispatchEvent(new Event('change', { bubbles: true }));
      return;
    }

    const modeBtn = ev.target.closest('.mode-group button');
    if (modeBtn) {
      const sec = modeBtn.closest('.view');
      const dev = STATUS && STATUS.devices.find(x => x.id === sec.dataset.view);
      if (!dev) return;
      const next = modeBtn.dataset.mode;
      if (next === S.loadMode[dev.id]) return;
      S.loadMode[dev.id] = next;
      $('.load-value', sec).value = MODE_META[next].def;
      syncLoadPanelMode(sec, dev, true);
      return;
    }

    const del = ev.target.closest('.dev-del');
    if (del) {
      // 侧栏重建后由 bindDelBadge 接管；此处兜底
      return;
    }
  });

  // 组合输出切换：不改变电源当前输出状态
  const applyCombo = async (devId, prevCombo, wantCombo) => {
    const segBtns = $$(`#view-${devId} .seg-btn`);
    const comboSel = $(`#view-${devId} [data-combo-mode]`);
    const combo = S.combo[devId] !== 'none';
    segBtns.forEach(b => b.classList.toggle('sel', b.dataset.c === (combo ? 'combo' : 'none')));
    comboSel.style.display = combo ? '' : 'none';
    if (combo) comboSel.value = S.combo[devId];

    // 切换单路/组合仅改变视图与结构选择，不改变电源输出状态，也不清除组合接通标记
    // （comboLive 保留：单路视图下被组合接通的成员通道会显示"占用"）
    try {
      saveComboState();
    } catch (e) { /* 忽略 */ }
    if (wantCombo) {
      const m = COMBO[S.combo[devId]];
      toast(`已切换到${m.label}（输出状态未改变）。开启组合输出时会先提示接线方式`);
    } else {
      toast('已切换到单路输出（输出状态未改变）。如之前接了组合跳线，请拆除后再单路使用');
    }
    S.curveStamp = '';
    if (STATUS) { renderPowerPanel(STATUS, STATUS.devices.find(d => d.id === devId)); renderCurves(STATUS); }
  };

  // 限流滑动条：拖动过程中只回显到数字框（不发请求），松手触发 change 再统一设定
  document.addEventListener('input', ev => {
    const t = ev.target;
    if (!t.matches || !t.matches('[data-irange]')) return;
    const card = t.closest('.ch');
    const ii = card && card.querySelector('[data-set="i"]');
    if (ii) ii.value = Number(t.value).toFixed(1);
  });

  // change 委托：电源卡 / 组合下拉 / 负载 / 轴选择
  document.addEventListener('change', async ev => {
    const t = ev.target;

    // 滑动条松手：把吸附后的值写回限流输入框, 再走一次既有的设定流程
    // (校验、组合分解、输出开启时先关断、未连接时预置, 全部复用)
    if (t.matches('[data-irange]')) {
      const card = t.closest('.ch');
      const ii = card && card.querySelector('[data-set="i"]');
      if (ii) {
        ii.value = Number(t.value).toFixed(1);
        ii.dispatchEvent(new Event('change', { bubbles: true }));
      }
      return;
    }

    if (t.matches('[data-combo-mode]')) {
      const sec = t.closest('.view');
      const devId = sec.dataset.view;
      if (t.value === S.combo[devId]) return;
      const prev = S.combo[devId];
      S.combo[devId] = t.value;
      applyCombo(devId, prev, true);
      return;
    }

    const card = t.closest('.ch');
    if (card && (t.matches('[data-out]') || t.matches('[data-set]'))) {
      const sec = card.closest('.view');
      const devId = sec.dataset.view;
      const chs = card.dataset.chs.split(',').map(Number);
      // 只看这张卡本身是不是组合卡（.combo），不能按视图判断——
      // 组合视图里的 CH3 等非成员卡仍是单路卡，走错分支会误弹接线指引/误分解设定
      const m = card.classList.contains('combo') ? comboMeta(devId) : null;

      if (t.matches('[data-out]')) {
        const on = t.checked;
        const live = liveComboOf(devId);
        // 组合卡开启输出：先弹接线指引，确认已接线后才真正开启
        if (on && m) {
          t.checked = false;
          pendingWireOn = { devId, chs, mode: S.combo[devId], label: card.querySelector('.ch-name').textContent };
          showWireGuide(S.combo[devId], devId);
          return;
        }
        // 单路卡开启输出：该通道正作为已接通组合的成员被占用，需先关闭组合输出
        if (on && !m && live && chs.some(c => live.chs.includes(c))) {
          t.checked = false;
          showComboOffDialog(devId, live, chs);
          return;
        }
        try {
          for (const c of chs) await api('/api/power/output', { dev: devId, ch: c, on });
          // 成员通道被关闭 → 组合占用解除（组合卡 OFF 或单路下关掉成员）
          if (!on && (m || (live && chs.some(c => live.chs.includes(c))))) { S.comboLive[devId] = null; saveComboState(); }
        } catch (e) { t.checked = !on; toast(e.message, true); }
        return;
      }

      if (t.matches('[data-set]')) {
        const v = parseFloat(card.querySelector('[data-set="v"]').value);
        const i = parseFloat(card.querySelector('[data-set="i"]').value);
        // 输出开启时修改设定：先把输出关闭（防止带载改压/误触直接影响输出），
        // 用户确认设定无误后手动重新开启
        const live = liveComboOf(devId);
        const devNow = STATUS && STATUS.devices.find(x => x.id === devId);
        const wasOn = chs.filter(c => devNow && devNow.channels[c] && devNow.channels[c].on);
        let offMsg = '';
        if (wasOn.length) {
          try {
            for (const c of wasOn) await api('/api/power/output', { dev: devId, ch: c, on: false });
            if (m || (live && chs.some(c => live.chs.includes(c)))) { S.comboLive[devId] = null; saveComboState(); }
            if (devNow) wasOn.forEach(c => { if (devNow.channels[c]) devNow.channels[c].on = false; });
            offMsg = '；输出已关闭，请确认后重新开启';
          } catch (e) { toast(e.message, true); return; }
        }
        // 组合设定分解到成员通道
        let plan = [];
        if (!m) {
          plan = chs.map(c => ({ ch: c, v: isFinite(v) ? v : null, i: isFinite(i) ? i : null }));
        } else if (m.series) {
          let v1 = null, v2 = null;
          if (isFinite(v)) {
            if (S.combo[devId] === 's12') { v1 = v / 2; v2 = v / 2; }
            else {                   // s13/s23：30V 通道吃满，余量给 5V 通道
              v1 = Math.min(30, v); v2 = v - v1;
              if (v2 > 5 + 1e-9) { toast('总电压超出 35V 上限', true); return; }
            }
          }
          plan = m.chs.map((c, idx) => ({ ch: c, v: idx === 0 ? v1 : v2, i: isFinite(i) ? i : null }));
        } else {                     // 并联：电压相同，电流对半
          plan = m.chs.map(c => ({ ch: c, v: isFinite(v) ? v : null, i: isFinite(i) ? i / 2 : null }));
        }
        try {
          for (const a of plan) {
            const body = { dev: devId, ch: a.ch };
            if (a.v != null) body.v = a.v;
            if (a.i != null) body.i = a.i;
            await api('/api/power/set', body);
          }
          const preset = devNow && !devNow.connected;
          toast(`${card.querySelector('.ch-name').textContent} `
            + (preset ? '已预置 ' : '已设定 ')
            + `${isFinite(v) ? v.toFixed(2) + 'V' : '—'} / ${isFinite(i) ? i.toFixed(3) + 'A' : '—'}`
            + (preset ? '（连接后自动写入仪器）' : offMsg));
        } catch (e) { toast(e.message, true); }
        return;
      }
    }

    if (t.matches('[data-load-input]')) {
      const sec = t.closest('.view');
      const devId = sec.dataset.view;
      try { await api('/api/load/input', { dev: devId, on: t.checked }); }
      catch (e) { t.checked = !t.checked; toast(e.message, true); }
      return;
    }

    if (t.matches('.load-value')) {
      const sec = t.closest('.view');
      const dev = STATUS && STATUS.devices.find(x => x.id === sec.dataset.view);
      if (!dev) return;
      const v = parseFloat(t.value);
      if (!isFinite(v)) return toast('请输入有效数值', true);
      const mode = S.loadMode[dev.id] || 'CC';
      const wasOn = !!dev.on;
      try {
        await api('/api/load/set', { dev: dev.id, mode, value: v });
        toast(`${dev.name} ${mode} = ${v}`);
        if (wasOn) toast('输入已自动关闭（改设定需先关输出），请手动重新开启', true);
      }
      catch (e) { toast(e.message, true); }
      return;
    }

    if (t.matches('[data-axis]')) {
      S.axis[t.dataset.axis] = parseFloat(t.value) || 0;
      S.curveStamp = '';
      if (STATUS) renderCurves(STATUS);
      return;
    }
  });

  // 表格高度拖动（面板动态生成，委托 mousedown）
  document.addEventListener('mousedown', ev => {
    const hd = ev.target.closest('.cell-drag');
    if (!hd) return;
    ev.preventDefault();
    const curves = hd.closest('.curves');
    const tables = hd.nextElementSibling && hd.nextElementSibling.classList.contains('cell-table')
      ? [hd.nextElementSibling]
      : $$('.table-row .cell-table', curves);
    if (!tables.length) return;
    const startH = tables[0].getBoundingClientRect().height;
    const startY = ev.clientY;
    hd.classList.add('on');
    document.body.style.cursor = 'row-resize';
    document.body.style.userSelect = 'none';
    const onMove = e => {
      const h = Math.round(Math.min(560, Math.max(70, startH - (e.clientY - startY))));
      if (tables[0].style.height !== h + 'px') {
        tables.forEach(tb => { tb.style.height = h + 'px'; });
        S.curveStamp = '';
        if (STATUS) renderCurves(STATUS);
      }
    };
    const onUp = () => {
      hd.classList.remove('on');
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  });

  window.__reflow = () => { S.curveStamp = ''; if (STATUS) renderCurves(STATUS); };

  // 侧栏连接设置（作用于当前选中的设备）
  $('#dev-port').onchange = ev => {
    const dev = curDev();
    if (dev) S.cfg[dev.id].port = ev.target.value;
  };
  $('#dev-baud').onchange = ev => {
    const dev = curDev();
    if (dev) S.cfg[dev.id].baud = parseInt(ev.target.value, 10);
  };
  $('#dev-model').onchange = () => {
    // 换型号: 波特率档位跟着型号变, 取该型号默认值
    const dev = curDev();
    if (!dev) return;
    dev.model = $('#dev-model').value;
    fillBaudSelect();
  };

  $('#dev-connect').onclick = async () => {
    const dev = curDev();
    if (!dev) return;
    const cfg = S.cfg[dev.id] || (S.cfg[dev.id] = { port: '', baud: 0 });
    const isUsb = dev.role === 'scope';
    const port = isUsb ? 'USB' : ($('#dev-port').value || cfg.port);
    const baud = isUsb ? 0 : (parseInt($('#dev-baud').value, 10) || 0);
    if (!port && !$('#sim-mode').checked) return toast('请选择串口，或勾选模拟模式', true);
    try {
      await api('/api/connect', {
        dev: dev.id, port, baud,
        sim: $('#sim-mode').checked,
        safe_start: $('#safe-start').checked,
        model: dev.role === 'load' ? $('#dev-model').value : undefined,
      });
      toast(`${dev.name} 已连接`);
    } catch (e) { toast(e.message, true); }
  };

  $('#dev-disconnect').onclick = async () => {
    const dev = curDev();
    if (!dev) return;
    try {
      await api('/api/disconnect', { dev: dev.id });
      toast('已断开');
    } catch (e) { toast(e.message, true); }
  };

  $('#refresh-ports').onclick = () => refreshPorts(true);

  $('#selftest').onclick = async () => {
    const dev = curDev();
    if (!dev || !STATUS) return;
    if (!dev.connected) return toast('请先连接该设备', true);
    try {
      const r = await api('/api/selftest', { dev: dev.id });
      toast(r.ok ? '通信自检通过，详见运行日志' : '自检存在异常，详见运行日志', !r.ok);
    } catch (e) { toast(e.message, true); }
  };

  // 急停
  $('#estop').onclick = async () => {
    const btn = $('#estop');
    // 本地立即反馈：不等轮询，直接把界面上所有输出开关置 OFF
    $$('[data-out]').forEach(c => { c.checked = false; });
    $$('[data-load-input]').forEach(c => { c.checked = false; });
    Object.keys(S.comboLive).forEach(k => { S.comboLive[k] = null; });   // 全部关断后组合占用解除
    saveComboState();
    btn.classList.add('fired');
    btn.textContent = '已全部关断';
    setTimeout(() => { btn.classList.remove('fired'); btn.textContent = '急停 · 全部关断'; }, 2600);
    try { await api('/api/estop', {}); toast('已执行急停：所有输出关闭'); }
    catch (e) { toast(e.message, true); }
  };

  // 日志抽屉
  $('#log-open').onclick = toggleLog;
  $('#log-close').onclick = closeLog;

  document.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && document.body.classList.contains('log-open')) closeLog();
  });

  // 扫描右轴切换
  const ptoggle = $('#sweep-ptoggle');
  if (ptoggle) {
    ptoggle.onclick = () => {
      S.showP.sweep = !S.showP.sweep;
      S.lastSweepKey = '';
      if (STATUS && S.view === 'sweep') renderSweep(STATUS);
    };
  }

  $('#sweep-type').onchange = ev => {
    const t = ev.target.value;
    $$('[data-grp]').forEach(el => { el.style.display = el.dataset.grp === t ? '' : 'none'; });
    const src = $('#sweep-src');
    if (src) src.textContent = t === 'psu' ? '横轴：电源电压 V' : '横轴：负载电流 A';
  };

  $('#sweep-start').onclick = async () => {
    if (!STATUS) return;
    const pdev = STATUS.devices.find(d => d.id === $('#sweep-pdev').value);
    const ldev = STATUS.devices.find(d => d.id === $('#sweep-ldev').value);
    if (!pdev || !ldev || !pdev.connected || !ldev.connected) {
      return toast('扫描需要所选电源与负载同时连接', true);
    }
    const type = $('#sweep-type').value;
    const body = {
      type,
      pdev: pdev.id,
      ldev: ldev.id,
      ch: parseInt($('#sweep-ch').value, 10),
      dwell_ms: parseFloat($('[data-name="dwell_ms"]').value) || 300,
      safe_end: $('#sweep-safe').checked,
    };
    $$(`[data-grp="${type}"] [data-name]`).forEach(el => {
      body[el.dataset.name] = parseFloat(el.value);
    });
    try { await api('/api/sweep/start', body); toast('扫描已开始'); }
    catch (e) { toast(e.message, true); }
  };

  $('#sweep-stop').onclick = async () => {
    try { await api('/api/sweep/stop'); toast('正在停止…'); }
    catch (e) { toast(e.message, true); }
  };

  // 记录 / 导出
  $('#sweep-csv').onclick = () => exportCsv('sweep');

  // 记录对话框
  $$('#rec-mode-row .rec-mode').forEach(b => {
    b.onclick = () => {
      recMode = b.dataset.m;
      $$('#rec-mode-row .rec-mode').forEach(x => x.classList.toggle('sel', x === b));
      $('#rec-mode-tip').textContent = recMode === 'single' ? '单路：只记录一个对象' : '多路：可同时勾选多个对象';
      renderRecChans();
    };
  });
  $('#rec-cancel').onclick = closeRecDialog;
  $('#rec-ok').onclick = confirmRec;
  $('#export-cancel').onclick = closeExportDialog;
  $('#export-ok').onclick = confirmExport;
  $('#update-skip').onclick = skipUpdate;
  $('#update-view').onclick = () => {
    const u = updateCtx || (STATUS && STATUS.update);
    if (u && u.html_url) window.open(u.html_url, '_blank');
  };
  $('#update-ok').onclick = confirmUpdate;
  $('#app-ver').onclick = manualCheckUpdate;
  $('#rec-browse').onclick = async () => {
    const bridge = window.pywebview && window.pywebview.api;
    if (bridge && bridge.pick_dir) {
      // 桌面版：系统原生目录选择
      try {
        const r = await bridge.pick_dir();
        if (r && r.ok && r.path) $('#rec-dir').value = r.path;
      } catch (e) { toast(e.message, true); }
      return;
    }
    // 浏览器模式：自制目录浏览选择器
    openDirPicker($('#rec-dir').value.trim());
  };

  /* ---------- 目录浏览选择器（浏览器模式） ---------- */
  let dirCur = '';
  const dirJoin = (base, name) => (base ? base.replace(/[\\/]+$/, '') + '\\' + name : name);
  async function fetchDirs(p) {
    const r = await fetch('/api/fs/list?path=' + encodeURIComponent(p));
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || '读取目录失败');
    return d;
  }
  async function renderDirs() {
    const list = $('#dir-list');
    list.innerHTML = '<div class="dir-empty">读取中…</div>';
    try {
      const d = await fetchDirs(dirCur);
      dirCur = d.path;
      $('#dir-cur').textContent = d.path || '（程序目录 — 选择此目录即存到程序所在目录）';
      $('#dir-up').disabled = d.parent == null && !d.path;
      if (!d.dirs.length) {
        list.innerHTML = '<div class="dir-empty">（空目录）</div>';
        return;
      }
      list.innerHTML = d.dirs.map(n =>
        `<div class="dir-item" data-dir="${dirJoin(d.path, n).replace(/"/g, '&quot;')}">` +
        `<span class="ico">▸</span><span>${n.replace(/&/g, '&amp;').replace(/</g, '&lt;')}</span></div>`
      ).join('');
    } catch (e) {
      list.innerHTML = `<div class="dir-empty">${e.message}</div>`;
    }
  }
  function openDirPicker(start) {
    dirCur = start || '';
    $('#dir-mask').style.display = 'flex';
    renderDirs();
  }
  $('#dir-list').addEventListener('click', ev => {
    const item = ev.target.closest('[data-dir]');
    if (!item) return;
    dirCur = item.dataset.dir;
    renderDirs();
  });
  $('#dir-up').onclick = async () => {
    try {
      const d = await fetchDirs(dirCur);
      dirCur = d.parent == null ? '' : d.parent;
      renderDirs();
    } catch (e) { toast(e.message, true); }
  };
  $('#dir-new').onclick = async () => {
    const name = prompt('新文件夹名称：');
    if (!name || !name.trim()) return;
    try {
      const r = await fetch('/api/fs/mkdir', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: dirJoin(dirCur, name.trim()) }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || '创建失败');
      dirCur = d.path;
      renderDirs();
    } catch (e) { toast(e.message, true); }
  };
  $('#dir-cancel').onclick = () => { $('#dir-mask').style.display = 'none'; };
  $('#dir-ok').onclick = () => {
    $('#rec-dir').value = dirCur;
    $('#dir-mask').style.display = 'none';
  };

  // 左右栏宽度拖动
  const split = $('#col-split');
  if (split) {
    split.addEventListener('mousedown', ev => {
      ev.preventDefault();
      const shell = $('.shell');
      const side = $('.sidebar');
      const startX = ev.clientX;
      const startW = side.getBoundingClientRect().width;
      split.classList.add('on');
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
      let lastPaint = 0;
      const onMove = e => {
        const w = Math.round(Math.min(460, Math.max(230, startW + (e.clientX - startX))));
        shell.style.gridTemplateColumns = `${w}px 6px minmax(0, 1fr)`;
        const now = performance.now();
        if (now - lastPaint > 120) {          // 拖动中节流重绘
          lastPaint = now;
          if (STATUS) { S.curveStamp = ''; S.lastSweepKey = ''; renderCurves(STATUS); renderSweep(STATUS); }
        }
      };
      const onUp = () => {
        split.classList.remove('on');
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        if (STATUS) { S.curveStamp = ''; S.lastSweepKey = ''; renderCurves(STATUS); renderSweep(STATUS); }
      };
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    });
  }

  let rzTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(rzTimer);
    rzTimer = setTimeout(() => {
      if (!STATUS) return;
      S.curveStamp = '';
      S.lastSweepKey = '';
      renderCurves(STATUS);
      renderSweep(STATUS);
    }, 120);
  });
}

function bindCursor(cv, kind, devId, cell) {
  if (!cv) return;
  const geomKey = kind === 'power' ? `p:${devId}:${cell}` : `l:${devId}`;
  const clear = () => {
    if (S.cursor.dev !== devId || S.cursor.kind !== kind) return;
    S.cursor = { dev: '', kind: '', idx: -1, cell: 0 };
    S.curveStamp = '';
    if (STATUS) renderCurves(STATUS);
  };
  cv.addEventListener('mousemove', ev => {
    const g = S.geom[geomKey];
    if (!g) return;
    const r = cv.getBoundingClientRect();
    const px = ev.clientX - r.left;
    if (px < g.padL - 6 || px > g.padL + g.pw + 6) { clear(); return; }
    const xv = g.xmin + (px - g.padL) / g.pw * (g.xmax - g.xmin);
    let lo = 0, hi = g.xs.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (g.xs[mid] < xv) lo = mid; else hi = mid;
    }
    const idx = Math.abs(g.xs[lo] - xv) <= Math.abs(g.xs[hi] - xv) ? lo : hi;
    if (S.cursor.kind === kind && S.cursor.dev === devId && S.cursor.idx === idx && S.cursor.cell === cell) return;
    S.cursor = { dev: devId, kind, idx, cell };
    S.curveStamp = '';
    if (STATUS) renderCurves(STATUS);
  });
  cv.addEventListener('mouseleave', clear);
}

/* 深链接：#sweep / #log；旧 #power/#load 落到对应角色第一台 */
function applyHash() {
  const h = (location.hash || '').replace('#', '');
  if (h === 'sweep') setView('sweep');
  else if (h === 'log') openLog();
  else if (h === 'power' || h === 'load') {
    const d = STATUS && STATUS.devices.find(x => x.role === h);
    if (d) setView(d.id);
  }
}

window.addEventListener('pywebviewready', () => {
  S.desktop = true;
  document.body.classList.add('desktop');
});

window.addEventListener('hashchange', applyHash);

function openLog() { document.body.classList.add('log-open'); }
function closeLog() { document.body.classList.remove('log-open'); }
function toggleLog() {
  if (document.body.classList.contains('log-open')) closeLog(); else openLog();
}

/* ---------------- 主题：深色 / 浅色 ---------------- */
function applyTheme(t) {
  document.documentElement.classList.toggle('light', t === 'light');
  applyScopeChColors();          // 画布用色随主题切换, 下一帧重绘即生效
  const b = $('#theme-toggle');
  if (b) b.textContent = t === 'light' ? '🌙 深色' : '☀️ 浅色';
}
let THEME = 'dark';
try { THEME = localStorage.getItem('itech.theme') === 'light' ? 'light' : 'dark'; } catch (e) { /* 忽略 */ }
applyTheme(THEME);

bind();
tick();
applyHash();



