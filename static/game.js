'use strict';
const TOKEN_KEY = 'dadNaghsheAccountToken_v1', SERVER_KEY = 'dadNaghsheActiveServer_v1';
const $ = id => document.getElementById(id);
const fa = n => new Intl.NumberFormat('fa-IR').format(n);
const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) {} }
};
let token = store.get(TOKEN_KEY), server = Number(store.get(SERVER_KEY)) || 1;
let MAP, CAT, S = null, paths = [], boxes = [], names = {};
let selected = null, tab = 'province', targeting = null, busy = false, dipTarget = '', adminToken = '';

/* ---------- helpers ---------- */
function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith('on')) n[k] = v;
    else if (k === 'class') n.className = v;
    else if (v !== false && v !== null && v !== undefined) n.setAttribute(k, v === true ? '' : v);
  }
  n.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return n;
}
const button = (text, fn, cls = '', off = false) => el('button', { type: 'button', class: 'btn ' + cls, onclick: fn, disabled: off }, text);
const line = (a, b) => el('div', { class: 'line' }, el('span', {}, a), el('b', {}, String(b)));
let toastTimer;
function toast(text) {
  const t = $('toast'); t.textContent = text; t.className = 'show';
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = '', 3200);
}
async function api(url, body, headers = {}) {
  const res = await fetch(url, {
    method: body ? 'POST' : 'GET', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: 'Bearer ' + token } : {}), ...headers },
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && token && !url.includes('/login')) { signOut(false); }
  if (!res.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'خطا در ارتباط با سرور');
  return data;
}
function modal(...content) { $('modalCard').replaceChildren(...content.flat().filter(Boolean)); $('modal').hidden = false; }
const closeModal = () => $('modal').hidden = true;
const countryName = c => (MAP.countries[c] || {}).name || c;
const owner = i => S.codes[S.owners[i]];

/* ---------- account and servers ---------- */
function loginScreen() {
  const user = el('input', { placeholder: 'نام کاربری', autocomplete: 'username' });
  const pass = el('input', { placeholder: 'رمز عبور (حداقل ۸ نویسه)', type: 'password', autocomplete: 'current-password' });
  const msg = el('div', { class: 'muted' });
  const send = async kind => {
    try {
      const d = await api('/api/account/' + kind, { username: user.value, password: pass.value });
      token = d.token; store.set(TOKEN_KEY, token); server = d.server_id || 1; serverScreen();
    } catch (e) { msg.textContent = e.message; }
  };
  modal(el('h2', {}, 'به داد نقشه خوش آمدی'),
    el('p', { class: 'muted' }, 'حساب تو دائمی است و با ریست سرورها پاک نمی‌شود.'),
    el('form', { onsubmit: e => { e.preventDefault(); send('login'); } }, user, pass,
      el('button', { class: 'btn gold', type: 'submit' }, 'ورود'),
      button('ساخت حساب جدید', () => send('register'))), msg);
}
async function serverScreen() {
  try {
    const d = await api('/api/servers');
    modal(el('h2', {}, 'انتخاب سرور'),
      el('p', { class: 'muted' }, 'هر سرور دنیای جداگانه‌ای دارد و هر ۳۰ روز ریست می‌شود.'),
      d.servers.map(s => button(`سرور ${fa(s.id)} — ${fa(s.days_remaining)} روز تا ریست`, async () => {
        try {
          await api('/api/account/server', { server_id: s.id });
          server = s.id; store.set(SERVER_KEY, server); S = null; selected = targeting = null;
          closeModal(); await refresh(true); goHome();
          if (!S.me) toast('یک کشور را روی نقشه انتخاب کن');
        } catch (e) { toast(e.message); }
      }, s.id === server ? 'gold' : '')));
  } catch (e) { toast(e.message); }
}
function signOut(callServer = true) {
  if (callServer) api('/api/account/logout', {}).catch(() => {});
  token = null; adminToken = ''; S = null; store.set(TOKEN_KEY, null); loginScreen(); render();
}

/* ---------- synchronisation ---------- */
async function refresh(force) {
  if (!token) return;
  const asked = server;
  const d = await api(`/api/game/state?server_id=${asked}&v=${!force && S ? S.version : -1}`);
  if (asked !== server) return;
  if (d.unchanged) { S.next_tick = d.next_tick; S.server = d.server; return; }
  S = d;
  if (!$('panel').contains(document.activeElement) || document.activeElement.tagName === 'BUTTON') renderPanel();
  renderStats(); draw();
}
async function act(type, data) {
  if (busy) return null;
  busy = true;
  try {
    const d = await api('/api/game/action', { server_id: server, type, data });
    if (d.message) toast(d.message);
    await refresh(true); render();
    return d;
  } catch (e) { toast(e.message); return null; } finally { busy = false; }
}

/* ---------- map ---------- */
const canvas = $('map'), ctx = canvas.getContext('2d');
let cam = { x: 2550, y: 640, z: 1.6 }, W = 0, H = 0, queued = false;
function hue(c) { let h = 0; for (const ch of c) h = (h * 31 + ch.charCodeAt(0)) % 360; return h; }
function fill(code) {
  const me = S && S.me;
  if (me && code === me.code) return '#c89b35';
  if (me && me.wars.includes(code)) return '#a93b3b';
  if (me && me.allies.includes(code)) return '#2f9b62';
  if (S && S.players[code]) return '#3274c4';
  return `hsl(${hue(code)},22%,38%)`;
}
function draw() { if (!queued) { queued = true; requestAnimationFrame(paint); } }
function paint() {
  queued = false;
  if (!MAP) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = '#0b3048'; ctx.fillRect(0, 0, canvas.width, canvas.height);
  const z = cam.z;
  ctx.setTransform(dpr * z, 0, 0, dpr * z, dpr * (W / 2 - cam.x * z), dpr * (H / 2 - cam.y * z));
  const x0 = cam.x - W / 2 / z, x1 = cam.x + W / 2 / z, y0 = cam.y - H / 2 / z, y1 = cam.y + H / 2 / z;
  const seen = [];
  ctx.lineJoin = 'round';
  MAP.provinces.forEach((p, i) => {
    const b = boxes[i];
    if (b[2] < x0 || b[0] > x1 || b[3] < y0 || b[1] > y1) return;
    seen.push(i);
    ctx.fillStyle = fill(S ? owner(i) : p.c);
    ctx.fill(paths[i], 'evenodd');
    ctx.lineWidth = .5 / z; ctx.strokeStyle = '#e7d49a88'; ctx.stroke(paths[i]);
  });
  if (targeting !== null) {
    ctx.lineWidth = 2.5 / z; ctx.strokeStyle = '#7ee0ff';
    MAP.provinces[targeting].adj.forEach(j => ctx.stroke(paths[j]));
  }
  if (selected !== null) { ctx.lineWidth = 3 / z; ctx.strokeStyle = '#fff'; ctx.stroke(paths[selected]); }

  // Labels and army badges are drawn in screen pixels.
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  const sx = x => (x - cam.x) * z + W / 2, sy = y => (y - cam.y) * z + H / 2;
  const used = [];
  const label = (text, x, y, size, color) => {
    ctx.font = `bold ${size}px Tahoma`;
    const w = ctx.measureText(text).width / 2 + 3, box = [x - w, y - size / 2 - 1, x + w, y + size / 2 + 1];
    if (used.some(u => box[0] < u[2] && box[2] > u[0] && box[1] < u[3] && box[3] > u[1])) return;
    used.push(box);
    ctx.lineWidth = 3; ctx.strokeStyle = '#101820'; ctx.strokeText(text, x, y);
    ctx.fillStyle = color; ctx.fillText(text, x, y);
  };
  if (S) for (const i of seen) {
    const army = S.armies[i];
    if (army && (z > 3 || (z > 1.4 && S.me && owner(i) === S.me.code))) {
      const n = Object.values(army).reduce((a, b) => a + b, 0), p = MAP.provinces[i];
      label('🛡' + fa(n), sx(p.xy[0]), sy(p.xy[1]) + 13, 11, '#ffe08a');
    }
  }
  if (z < 7) {
    const main = {};
    for (const i of seen) {
      const c = S ? owner(i) : MAP.provinces[i].c;
      if (!main[c] || MAP.provinces[i].a > MAP.provinces[main[c]].a) main[c] = i;
    }
    Object.entries(main).sort((a, b) => names[b[0]] - names[a[0]]).forEach(([c, i]) => {
      if (names[c] * z * z < 90) return;
      const p = MAP.provinces[i];
      label(countryName(c), sx(p.xy[0]), sy(p.xy[1]), 13, '#fff');
    });
  } else for (const i of seen) {
    const p = MAP.provinces[i];
    label(p.n.replace(/^استان /, ''), sx(p.xy[0]), sy(p.xy[1]), 12, '#fff');
  }
}
function resize() {
  const r = canvas.getBoundingClientRect(), dpr = Math.min(window.devicePixelRatio || 1, 2);
  W = r.width; H = r.height; canvas.width = W * dpr; canvas.height = H * dpr; draw();
}
function zoomAt(f, px = W / 2, py = H / 2) {
  const z = Math.max(Math.max(W / 4000, .15), Math.min(60, cam.z * f));
  const mx = cam.x + (px - W / 2) / cam.z, my = cam.y + (py - H / 2) / cam.z;
  cam = { x: mx - (px - W / 2) / z, y: my - (py - H / 2) / z, z }; draw();
}
function focusProvinces(list) {
  if (!list.length) return;
  // Centre on the largest province so far-away islands do not spoil the view.
  const big = list.reduce((a, b) => MAP.provinces[a].a > MAP.provinces[b].a ? a : b);
  const p = MAP.provinces[big];
  const near = list.filter(i => Math.hypot(MAP.provinces[i].xy[0] - p.xy[0], MAP.provinces[i].xy[1] - p.xy[1]) < 350);
  const xs = near.flatMap(i => [boxes[i][0], boxes[i][2]]), ys = near.flatMap(i => [boxes[i][1], boxes[i][3]]);
  const w = Math.max(...xs) - Math.min(...xs), h = Math.max(...ys) - Math.min(...ys);
  cam = { x: Math.min(...xs) + w / 2, y: Math.min(...ys) + h / 2, z: Math.max(.3, Math.min(14, .85 * Math.min(W / w, H / h))) };
  draw();
}
function goHome() {
  if (S && S.me) focusProvinces(MAP.provinces.map((_, i) => i).filter(i => owner(i) === S.me.code));
  else focusProvinces(MAP.provinces.map((_, i) => i).filter(i => MAP.provinces[i].c === 'IRN'));
}
function hit(px, py) {
  const x = cam.x + (px - W / 2) / cam.z, y = cam.y + (py - H / 2) / cam.z;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  for (let i = 0; i < paths.length; i++) {
    const b = boxes[i];
    if (x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3] && ctx.isPointInPath(paths[i], x, y, 'evenodd')) return i;
  }
  return null;
}
const pointers = new Map();
let moved = 0;
canvas.addEventListener('pointerdown', e => {
  canvas.setPointerCapture(e.pointerId); pointers.set(e.pointerId, [e.offsetX, e.offsetY]);
  if (pointers.size === 1) moved = 0; else moved = 99;
});
canvas.addEventListener('pointermove', e => {
  const old = pointers.get(e.pointerId); if (!old) return;
  const now = [e.offsetX, e.offsetY], other = [...pointers].find(([id]) => id !== e.pointerId);
  pointers.set(e.pointerId, now);
  moved += Math.abs(now[0] - old[0]) + Math.abs(now[1] - old[1]);
  if (other) {
    const o = other[1], d0 = Math.hypot(old[0] - o[0], old[1] - o[1]), d1 = Math.hypot(now[0] - o[0], now[1] - o[1]);
    cam.x -= (now[0] - old[0]) / 2 / cam.z; cam.y -= (now[1] - old[1]) / 2 / cam.z;
    if (d0 > 0) zoomAt(d1 / d0, (now[0] + o[0]) / 2, (now[1] + o[1]) / 2);
  } else { cam.x -= (now[0] - old[0]) / cam.z; cam.y -= (now[1] - old[1]) / cam.z; draw(); }
});
canvas.addEventListener('pointerup', e => {
  if (!pointers.delete(e.pointerId) || moved > 8 || pointers.size) return;
  const i = hit(e.offsetX, e.offsetY); draw();
  if (i === null) return;
  if (targeting !== null) { const from = targeting; targeting = null; $('hint').hidden = true; if (from !== i) orderDialog(from, i); draw(); return; }
  selected = i; tab = 'province'; renderPanel(); draw();
});
canvas.addEventListener('pointercancel', e => pointers.delete(e.pointerId));
canvas.addEventListener('wheel', e => { e.preventDefault(); zoomAt(e.deltaY < 0 ? 1.25 : .8, e.offsetX, e.offsetY); }, { passive: false });
$('zoomIn').onclick = () => zoomAt(1.5);
$('zoomOut').onclick = () => zoomAt(1 / 1.5);
$('zoomHome').onclick = goHome;

/* ---------- orders ---------- */
function readyOf(i) {
  const all = S.armies[i] || {}, tired = (S.me.tired || {})[i] || {}, out = {};
  for (const [k, n] of Object.entries(all)) if (n - (tired[k] || 0) > 0) out[k] = n - (tired[k] || 0);
  return out;
}
function orderDialog(from, to) {
  const own = owner(to) === S.me.code, ready = readyOf(from);
  const inputs = {};
  const rows = Object.entries(ready).map(([k, n]) => {
    inputs[k] = el('input', { class: 'num', type: 'number', min: 0, max: n, value: 0, inputmode: 'numeric' });
    return el('div', { class: 'row' }, el('span', { style: 'flex:1;font-size:13px' }, `${CAT.units[k].name} (${fa(n)})`),
      button('همه', () => inputs[k].value = n, 'small'), inputs[k]);
  });
  const send = async () => {
    const units = {};
    for (const [k, inp] of Object.entries(inputs)) { const v = Math.floor(Number(inp.value)); if (v > 0) units[k] = v; }
    const d = await act(own ? 'move' : 'attack', { from, to, units });
    if (d) { closeModal(); if (d.report) showReport(d.report); }
  };
  const war = own || S.me.wars.includes(owner(to));
  modal(el('h2', {}, own ? 'جابه‌جایی نیرو' : 'حمله'),
    el('div', { class: 'muted' }, `از ${MAP.provinces[from].n} به ${MAP.provinces[to].n} (${countryName(owner(to))})`),
    !war && el('div', { class: 'box' }, 'با این کشور در جنگ نیستی. ابتدا از بخش دیپلماسی اعلان جنگ کن.'),
    rows.length ? rows : el('div', { class: 'box' }, 'نیروی آماده‌ای در مبدأ نیست.'),
    button(own ? 'حرکت' : 'آغاز حمله', send, own ? 'gold' : 'danger', !war || !rows.length),
    button('انصراف', closeModal));
}
const unitList = u => Object.entries(u).map(([k, n]) => `${CAT.units[k].name} × ${fa(n)}`).join('، ') || 'هیچ';
function showReport(r) {
  const b = { infra: 'زیرساخت', factory: 'کارخانه', farm: 'مزرعه', well: 'چاه نفت', fort: 'استحکامات' };
  modal(el('h2', {}, r.captured ? '🏳 استان اشغال شد' : 'گزارش نبرد'),
    el('div', { class: 'box' }, el('b', {}, 'تلفات شما: '), unitList(r.lost_a)),
    el('div', { class: 'box' }, el('b', {}, 'تلفات دشمن: '), unitList(r.lost_d)),
    Object.keys(r.intercepted).length ? el('div', { class: 'box' }, el('b', {}, 'رهگیری‌شده با پدافند: '), unitList(r.intercepted)) : null,
    el('div', { class: 'box' }, el('b', {}, 'تخریب: '), Object.entries(r.buildings).map(([k, n]) => `${b[k]} ${fa(n)}`).join('، ') || 'هیچ'),
    button('بستن', closeModal, 'gold'));
}

/* ---------- panels ---------- */
function provincePanel() {
  if (selected === null) return [el('p', { class: 'muted' }, 'یک استان را روی نقشه لمس کن.')];
  const i = selected, p = MAP.provinces[i], c = owner(i), [infra, f, a, w, d] = S.info[i], me = S.me;
  const out = [el('h2', {}, p.n), line('کشور', countryName(c)),
    line('رهبر', S.players[c] ? '👤 ' + S.players[c] : '🤖 هوش مصنوعی'),
    line('زیرساخت', fa(infra) + '٪'), line('کارخانه / مزرعه', `${fa(f)} / ${fa(a)}`),
    line('چاه نفت / استحکامات', `${fa(w)} / ${fa(d)}`), line('ساحلی', p.co ? 'بله' : 'خیر')];
  const army = S.armies[i];
  out.push(el('div', { class: 'box' }, el('b', {}, 'نیروها: '),
    army ? unitList(army) : S.visible.includes(i) ? 'بدون نیرو' : 'نامشخص (نیاز به شناسایی)'));
  if (!me) {
    if (!S.players[c]) out.push(button('👑 رهبری ' + countryName(c), () => act('claim', { country: c }).then(x => x && goHome()), 'gold'));
  } else if (c === me.code) {
    out.push(button('⚔️ حمله / جابه‌جایی از اینجا', () => {
      targeting = i; $('hint').textContent = 'مقصد را روی نقشه لمس کن (خطوط آبی: استان‌های همسایه) — برای لغو همین‌جا بزن';
      $('hint').hidden = false; draw();
    }, 'danger'));
    const unit = el('select', {}, Object.entries(CAT.units).map(([k, u]) => el('option', { value: k }, u.name)));
    const amount = el('input', { class: 'num', type: 'number', min: 1, max: 100, value: 1, inputmode: 'numeric' });
    const cost = el('div', { class: 'muted' });
    const showCost = () => {
      const u = CAT.units[unit.value], n = Number(amount.value) || 0;
      cost.textContent = `هزینه: پول ${fa(u.money * n)} | صنعت ${fa(u.steel * n)} | نفت ${fa(u.oil * n)} — حمله ${fa(u.atk)}، دوام ${fa(u.hp)}${u.note ? ' — ' + u.note : ''}`;
    };
    unit.onchange = amount.oninput = showCost; showCost();
    out.push(el('h3', {}, 'استخدام و خرید ادوات'), el('div', { class: 'row' }, unit, amount), cost,
      button('خرید و استقرار', () => act('recruit', { province: i, unit: unit.value, count: Number(amount.value) }), 'gold'),
      el('h3', {}, 'ساخت‌وساز'),
      Object.entries(CAT.buildings).map(([k, b]) => button(`${b.name} — پول ${fa(b.money)}، صنعت ${fa(b.steel)}`,
        () => act('build', { province: i, building: k }))));
  } else {
    out.push(button('🤝 دیپلماسی با ' + countryName(c), () => { dipTarget = c; tab = 'diplomacy'; renderPanel(); }));
  }
  return out;
}
function countryPanel() {
  const me = S.me;
  if (!me) return [el('p', { class: 'muted' }, 'هنوز کشوری نداری. روی نقشه یک استان را لمس کن و «رهبری» را بزن. کشورهای بدون بازیکن را هوش مصنوعی اداره می‌کند.')];
  const mine = S.codes.indexOf(me.code), n = S.owners.filter(o => o === mine).length;
  const total = Object.entries(S.armies).filter(([i]) => owner(i) === me.code).reduce((s, [, u]) => {
    for (const [k, v] of Object.entries(u)) s[k] = (s[k] || 0) + v; return s;
  }, {});
  const count = {};
  S.owners.forEach(o => count[S.codes[o]] = (count[S.codes[o]] || 0) + 1);
  return [el('h2', {}, countryName(me.code)), line('استان‌ها', fa(n)), line('ثبات', fa(me.stab) + '٪'),
    me.protect ? line('حفاظت تازه‌وارد', fa(me.protect) + ' نوبت') : null,
    line('متحدان', me.allies.map(countryName).join('، ') || '—'), line('در جنگ با', me.wars.map(countryName).join('، ') || '—'),
    el('div', { class: 'box' }, el('b', {}, 'ارتش: '), unitList(total)),
    el('h3', {}, 'بزرگ‌ترین کشورها'),
    Object.entries(count).sort((a, b) => b[1] - a[1]).slice(0, 8).map(([c, v]) => line(countryName(c) + (S.players[c] ? ' 👤' : ''), fa(v)))];
}
function diplomacyPanel() {
  const me = S.me;
  if (!me) return [el('p', { class: 'muted' }, 'ابتدا یک کشور انتخاب کن.')];
  const res = { money: 'پول', oil: 'نفت', steel: 'صنعت', food: 'غذا' };
  const describe = o => o.type === 'trade'
    ? `می‌دهد: ${Object.entries(o.give).map(([r, v]) => res[r] + ' ' + fa(v)).join('، ') || 'هیچ'} | می‌خواهد: ${Object.entries(o.want).map(([r, v]) => res[r] + ' ' + fa(v)).join('، ') || 'هیچ'}`
    : o.type === 'alliance' ? 'پیشنهاد اتحاد' : 'پیشنهاد صلح';
  const out = [el('h2', {}, 'دیپلماسی')];
  me.offers.forEach(o => out.push(el('div', { class: 'box' }, el('b', {}, countryName(o.from) + ': '), describe(o),
    el('div', { class: 'row' }, button('پذیرش', () => act('answer', { offer: o.id, accept: true }), 'gold'),
      button('رد', () => act('answer', { offer: o.id, accept: false }))))));
  const list = [...new Set(S.owners.map(o => S.codes[o]))].filter(c => c !== me.code)
    .sort((a, b) => countryName(a).localeCompare(countryName(b), 'fa'));
  const pick = el('select', { onchange: e => { dipTarget = e.target.value; e.target.blur(); renderPanel(); } },
    el('option', { value: '' }, '— انتخاب کشور —'),
    list.map(c => el('option', { value: c, selected: c === dipTarget }, countryName(c) + (S.players[c] ? ' 👤' : ''))));
  out.push(pick);
  if (!dipTarget || !list.includes(dipTarget)) return out;
  const c = dipTarget, war = me.wars.includes(c), ally = me.allies.includes(c);
  const send = (action, give, want) => act('diplomacy', { target: c, action, give, want });
  out.push(line('روابط', fa(me.relations[c])), line('وضعیت', war ? 'جنگ' : ally ? 'متحد' : 'صلح'));
  if (war) out.push(button('🕊 پیشنهاد صلح', () => send('peace'), 'gold'));
  else {
    out.push(button('💬 بهبود روابط (۶۰ پول)', () => send('improve')),
      ally ? button('💔 لغو اتحاد', () => send('break')) : button('🤝 پیشنهاد اتحاد (روابط ۴۰+)', () => send('alliance')),
      button('⚔️ اعلان جنگ', () => modal(el('h2', {}, 'اعلان جنگ؟'),
        el('p', {}, 'به ' + countryName(c) + ' اعلان جنگ می‌کنی. اتحاد و روابط از بین می‌رود.'),
        button('بله، جنگ', () => { closeModal(); send('war'); }, 'danger'), button('انصراف', closeModal)), 'danger'));
    const give = {}, want = {};
    const fields = target => Object.entries(res).map(([k, label]) => {
      target[k] = el('input', { type: 'number', min: 0, inputmode: 'numeric', placeholder: label });
      return target[k];
    });
    const values = o => Object.fromEntries(Object.entries(o).map(([k, i]) => [k, Math.floor(Number(i.value) || 0)]).filter(x => x[1] > 0));
    out.push(el('h3', {}, 'تجارت و کمک'), el('div', { class: 'muted' }, 'می‌دهم:'), el('div', { class: 'row' }, fields(give)),
      el('div', { class: 'muted' }, 'می‌خواهم:'), el('div', { class: 'row' }, fields(want)),
      button('پیشنهاد تجارت', () => send('trade', values(give), values(want)), 'gold'),
      button('ارسال کمک بلاعوض', () => send('aid', values(give))));
  }
  return out;
}
= S && S.me;
  if (me && code === me.code) return '#c89b35';
  if (me && me.wars.includes(code)) return '#a93b3b';
  if (me && me.allies.includes(code)) return '#2f9b62';
  if (S && S.players[code]) return '#3274c4';
  return `hsl(${hue(code)},22%,38%)`;
}
function draw() { if (!queued) { queued = true; requestAnimationFrame(paint); } }
function paint() {
  queued = false;
  if (!MAP) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = '#0b3048'; ctx.fillRect(0, 0, canvas.width, canvas.height);
  const z = cam.z;
  ctx.setTransform(dpr * z, 0, 0, dpr * z, dpr * (W / 2 - cam.x * z), dpr * (H / 2 - cam.y * z));
  const x0 = cam.x - W / 2 / z, x1 = cam.x + W / 2 / z, y0 = cam.y - H / 2 / z, y1 = cam.y + H / 2 / z;
  const seen = [];
  ctx.lineJoin = 'round';
  MAP.provinces.forEach((p, i) => {
    const b = boxes[i];
    if (b[2] < x0 || b[0] > x1 || b[3] < y0 || b[1] > y1) return;
    seen.push(i);
    ctx.fillStyle = fill(S ? owner(i) : p.c);
    ctx.fill(paths[i], 'evenodd');
    ctx.lineWidth = .5 / z; ctx.strokeStyle = '#e7d49a88'; ctx.stroke(paths[i]);
  });
  if (targeting !== null) {
    ctx.lineWidth = 2.5 / z; ctx.strokeStyle = '#7ee0ff';
    MAP.provinces[targeting].adj.forEach(j => ctx.stroke(paths[j]));
  }
  if (selected !== null) { ctx.lineWidth = 3 / z; ctx.strokeStyle = '#fff'; ctx.stroke(paths[selected]); }

  // Labels and army badges are drawn in screen pixels.
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  const sx = x => (x - cam.x) * z + W / 2, sy = y => (y - cam.y) * z + H / 2;
  const used = [];
  const label = (text, x, y, size, color) => {
    ctx.font = `bold ${size}px Tahoma`;
    const w = ctx.measureText(text).width / 2 + 3, box = [x - w, y - size / 2 - 1, x + w, y + size / 2 + 1];
    if (used.some(u => box[0] < u[2] && box[2] > u[0] && box[1] < u[3] && box[3] > u[1])) return;
    used.push(box);
    ctx.lineWidth = 3; ctx.strokeStyle = '#101820'; ctx.strokeText(text, x, y);
    ctx.fillStyle = color; ctx.fillText(text, x, y);
  };
  if (S) for (const i of seen) {
    const army = S.armies[i];
    if (army && (z > 3 || (z > 1.4 && S.me && owner(i) === S.me.code))) {
      const n = Object.values(army).reduce((a, b) => a + b, 0), p = MAP.provinces[i];
      label('🛡' + fa(n), sx(p.xy[0]), sy(p.xy[1]) + 13, 11, '#ffe08a');
    }
  }
  if (z < 7) {
    const main = {};
    for (const i of seen) {
      const c = S ? owner(i) : MAP.provinces[i].c;
      if (!main[c] || MAP.provinces[i].a > MAP.provinces[main[c]].a) main[c] = i;
    }
    Object.entries(main).sort((a, b) => names[b[0]] - names[a[0]]).forEach(([c, i]) => {
      if (names[c] * z * z < 90) return;
      const p = MAP.provinces[i];
      label(countryName(c), sx(p.xy[0]), sy(p.xy[1]), 13, '#fff');
    });
  } else for (const i of seen) {
    const p = MAP.provinces[i];
    label(p.n.replace(/^استان /, ''), sx(p.xy[0]), sy(p.xy[1]), 12, '#fff');
  }
}
function resize() {
  const r = canvas.getBoundingClientRect(), dpr = Math.min(window.devicePixelRatio || 1, 2);
  W = r.width; H = r.height; canvas.width = W * dpr; canvas.height = H * dpr; draw();
}
function zoomAt(f, px = W / 2, py = H / 2) {
  const z = Math.max(Math.max(W / 4000, .15), Math.min(60, cam.z * f));
  const mx = cam.x + (px - W / 2) / cam.z, my = cam.y + (py - H / 2) / cam.z;
  cam = { x: mx - (px - W / 2) / z, y: my - (py - H / 2) / z, z }; draw();
}
function focusProvinces(list) {
  if (!list.length) return;
  // Centre on the largest province so far-away islands do not spoil the view.
  const big = list.reduce((a, b) => MAP.provinces[a].a > MAP.provinces[b].a ? a : b);
  const p = MAP.provinces[big];
  const near = list.filter(i => Math.hypot(MAP.provinces[i].xy[0] - p.xy[0], MAP.provinces[i].xy[1] - p.xy[1]) < 350);
  const xs = near.flatMap(i => [boxes[i][0], boxes[i][2]]), ys = near.flatMap(i => [boxes[i][1], boxes[i][3]]);
  const w = Math.max(...xs) - Math.min(...xs), h = Math.max(...ys) - Math.min(...ys);
  cam = { x: Math.min(...xs) + w / 2, y: Math.min(...ys) + h / 2, z: Math.max(.3, Math.min(14, .85 * Math.min(W / w, H / h))) };
  draw();
}
function goHome() {
  if (S && S.me) focusProvinces(MAP.provinces.map((_, i) => i).filter(i => owner(i) === S.me.code));
  else focusProvinces(MAP.provinces.map((_, i) => i).filter(i => MAP.provinces[i].c === 'IRN'));
}
function hit(px, py) {
  const x = cam.x + (px - W / 2) / cam.z, y = cam.y + (py - H / 2) / cam.z;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  for (let i = 0; i < paths.length; i++) {
    const b = boxes[i];
    if (x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3] && ctx.isPointInPath(paths[i], x, y, 'evenodd')) return i;
  }
  return null;
}
const pointers = new Map();
let moved = 0;
canvas.addEventListener('pointerdown', e => {
  canvas.setPointerCapture(e.pointerId); pointers.set(e.pointerId, [e.offsetX, e.offsetY]);
  if (pointers.size === 1) moved = 0; else moved = 99;
});
canvas.addEventListener('pointermove', e => {
  const old = pointers.get(e.pointerId); if (!old) return;
  const now = [e.offsetX, e.offsetY], other = [...pointers].find(([id]) => id !== e.pointerId);
  pointers.set(e.pointerId, now);
  moved += Math.abs(now[0] - old[0]) + Math.abs(now[1] - old[1]);
  if (other) {
    const o = other[1], d0 = Math.hypot(old[0] - o[0], old[1] - o[1]), d1 = Math.hypot(now[0] - o[0], now[1] - o[1]);
    cam.x -= (now[0] - old[0]) / 2 / cam.z; cam.y -= (now[1] - old[1]) / 2 / cam.z;
    if (d0 > 0) zoomAt(d1 / d0, (now[0] + o[0]) / 2, (now[1] + o[1]) / 2);
  } else { cam.x -= (now[0] - old[0]) / cam.z; cam.y -= (now[1] - old[1]) / cam.z; draw(); }
});
canvas.addEventListener('pointerup', e => {
  if (!pointers.delete(e.pointerId) || moved > 8 || pointers.size) return;
  const i = hit(e.offsetX, e.offsetY); draw();
  if (i === null) return;
  if (targeting !== null) { const from = targeting; targeting = null; $('hint').hidden = true; if (from !== i) orderDialog(from, i); draw(); return; }
  selected = i; tab = 'province'; renderPanel(); draw();
});
canvas.addEventListener('pointercancel', e => pointers.delete(e.pointerId));
canvas.addEventListener('wheel', e => { e.preventDefault(); zoomAt(e.deltaY < 0 ? 1.25 : .8, e.offsetX, e.offsetY); }, { passive: false });
$('zoomIn').onclick = () => zoomAt(1.5);
$('zoomOut').onclick = () => zoomAt(1 / 1.5);
$('zoomHome').onclick = goHome;

/* ---------- orders ---------- */
function readyOf(i) {
  const all = S.armies[i] || {}, tired = (S.me.tired || {})[i] || {}, out = {};
  for (const [k, n] of Object.entries(all)) if (n - (tired[k] || 0) > 0) out[k] = n - (tired[k] || 0);
  return out;
}
function orderDialog(from, to) {
  const own = owner(to) === S.me.code, ready = readyOf(from);
  const inputs = {};
  const rows = Object.entries(ready).map(([k, n]) => {
    inputs[k] = el('input', { class: 'num', type: 'number', min: 0, max: n, value: 0, inputmode: 'numeric' });
    return el('div', { class: 'row' }, el('span', { style: 'flex:1;font-size:13px' }, `${CAT.units[k].name} (${fa(n)})`),
      button('همه', () => inputs[k].value = n, 'small'), inputs[k]);
  });
  const send = async () => {
    const units = {};
    for (const [k, inp] of Object.entries(inputs)) { const v = Math.floor(Number(inp.value)); if (v > 0) units[k] = v; }
    const d = await act(own ? 'move' : 'attack', { from, to, units });
    if (d) { closeModal(); if (d.report) showReport(d.report); }
  };
  const war = own || S.me.wars.includes(owner(to));
  modal(el('h2', {}, own ? 'جابه‌جایی نیرو' : 'حمله'),
    el('div', { class: 'muted' }, `از ${MAP.provinces[from].n} به ${MAP.provinces[to].n} (${countryName(owner(to))})`),
    !war && el('div', { class: 'box' }, 'با این کشور در جنگ نیستی. ابتدا از بخش دیپلماسی اعلان جنگ کن.'),
    rows.length ? rows : el('div', { class: 'box' }, 'نیروی آماده‌ای در مبدأ نیست.'),
    button(own ? 'حرکت' : 'آغاز حمله', send, own ? 'gold' : 'danger', !war || !rows.length),
    button('انصراف', closeModal));
}
const unitList = u => Object.entries(u).map(([k, n]) => `${CAT.units[k].name} × ${fa(n)}`).join('، ') || 'هیچ';
function showReport(r) {
  const b = { infra: 'زیرساخت', factory: 'کارخانه', farm: 'مزرعه', well: 'چاه نفت', fort: 'استحکامات' };
  modal(el('h2', {}, r.captured ? '🏳 استان اشغال شد' : 'گزارش نبرد'),
    el('div', { class: 'box' }, el('b', {}, 'تلفات شما: '), unitList(r.lost_a)),
    el('div', { class: 'box' }, el('b', {}, 'تلفات دشمن: '), unitList(r.lost_d)),
    Object.keys(r.intercepted).length ? el('div', { class: 'box' }, el('b', {}, 'رهگیری‌شده با پدافند: '), unitList(r.intercepted)) : null,
    el('div', { class: 'box' }, el('b', {}, 'تخریب: '), Object.entries(r.buildings).map(([k, n]) => `${b[k]} ${fa(n)}`).join('، ') || 'هیچ'),
    button('بستن', closeModal, 'gold'));
}

/* ---------- panels ---------- */
function provincePanel() {
  if (selected === null) return [el('p', { class: 'muted' }, 'یک استان را روی نقشه لمس کن.')];
  const i = selected, p = MAP.provinces[i], c = owner(i), [infra, f, a, w, d] = S.info[i], me = S.me;
  const out = [el('h2', {}, p.n), line('کشور', countryName(c)),
    line('رهبر', S.players[c] ? '👤 ' + S.players[c] : '🤖 هوش مصنوعی'),
    line('زیرساخت', fa(infra) + '٪'), line('کارخانه / مزرعه', `${fa(f)} / ${fa(a)}`),
    line('چاه نفت / استحکامات', `${fa(w)} / ${fa(d)}`), line('ساحلی', p.co ? 'بله' : 'خیر')];
  const army = S.armies[i];
  out.push(el('div', { class: 'box' }, el('b', {}, 'نیروها: '),
    army ? unitList(army) : S.visible.includes(i) ? 'بدون نیرو' : 'نامشخص (نیاز به شناسایی)'));
  if (!me) {
    if (!S.players[c]) out.push(button('👑 رهبری ' + countryName(c), () => act('claim', { country: c }).then(x => x && goHome()), 'gold'));
  } else if (c === me.code) {
    out.push(button('⚔️ حمله / جابه‌جایی از اینجا', () => {
      targeting = i; $('hint').textContent = 'مقصد را روی نقشه لمس کن (خطوط آبی: استان‌های همسایه) — برای لغو همین‌جا بزن';
      $('hint').hidden = false; draw();
    }, 'danger'));
    const unit = el('select', {}, Object.entries(CAT.units).map(([k, u]) => el('option', { value: k }, u.name)));
    const amount = el('input', { class: 'num', type: 'number', min: 1, max: 100, value: 1, inputmode: 'numeric' });
    const cost = el('div', { class: 'muted' });
    const showCost = () => {
      const u = CAT.units[unit.value], n = Number(amount.value) || 0;
      cost.textContent = `هزینه: پول ${fa(u.money * n)} | صنعت ${fa(u.steel * n)} | نفت ${fa(u.oil * n)} — حمله ${fa(u.atk)}، دوام ${fa(u.hp)}${u.note ? ' — ' + u.note : ''}`;
    };
    unit.onchange = amount.oninput = showCost; showCost();
    out.push(el('h3', {}, 'استخدام و خرید ادوات'), el('div', { class: 'row' }, unit, amount), cost,
      button('خرید و استقرار', () => act('recruit', { province: i, unit: unit.value, count: Number(amount.value) }), 'gold'),
      el('h3', {}, 'ساخت‌وساز'),
      Object.entries(CAT.buildings).map(([k, b]) => button(`${b.name} — پول ${fa(b.money)}، صنعت ${fa(b.steel)}`,
        () => act('build', { province: i, building: k }))));
  } else {
    out.push(button('🤝 دیپلماسی با ' + countryName(c), () => { dipTarget = c; tab = 'diplomacy'; renderPanel(); }));
  }
  return out;
}
function countryPanel() {
  const me = S.me;
  if (!me) return [el('p', { class: 'muted' }, 'هنوز کشوری نداری. روی نقشه یک استان را لمس کن و «رهبری» را بزن. کشورهای بدون بازیکن را هوش مصنوعی اداره می‌کند.')];
  const mine = S.codes.indexOf(me.code), n = S.owners.filter(o => o === mine).length;
  const total = Object.entries(S.armies).filter(([i]) => owner(i) === me.code).reduce((s, [, u]) => {
    for (const [k, v] of Object.entries(u)) s[k] = (s[k] || 0) + v; return s;
  }, {});
  const count = {};
  S.owners.forEach(o => count[S.codes[o]] = (count[S.codes[o]] || 0) + 1);
  return [el('h2', {}, countryName(me.code)), line('استان‌ها', fa(n)), line('ثبات', fa(me.stab) + '٪'),
    me.protect ? line('حفاظت تازه‌وارد', fa(me.protect) + ' نوبت') : null,
    line('متحدان', me.allies.map(countryName).join('، ') || '—'), line('در جنگ با', me.wars.map(countryName).join('، ') || '—'),
    el('div', { class: 'box' }, el('b', {}, 'ارتش: '), unitList(total)),
    el('h3', {}, 'بزرگ‌ترین کشورها'),
    Object.entries(count).sort((a, b) => b[1] - a[1]).slice(0, 8).map(([c, v]) => line(countryName(c) + (S.players[c] ? ' 👤' : ''), fa(v)))];
}
function diplomacyPanel() {
  const me = S.me;
  if (!me) return [el('p', { class: 'muted' }, 'ابتدا یک کشور انتخاب کن.')];
  const res = { money: 'پول', oil: 'نفت', steel: 'صنعت', food: 'غذا' };
  const describe = o => o.type === 'trade'
    ? `می‌دهد: ${Object.entries(o.give).map(([r, v]) => res[r] + ' ' + fa(v)).join('، ') || 'هیچ'} | می‌خواهد: ${Object.entries(o.want).map(([r, v]) => res[r] + ' ' + fa(v)).join('، ') || 'هیچ'}`
    : o.type === 'alliance' ? 'پیشنهاد اتحاد' : 'پیشنهاد صلح';
  const out = [el('h2', {}, 'دیپلماسی')];
  me.offers.forEach(o => out.push(el('div', { class: 'box' }, el('b', {}, countryName(o.from) + ': '), describe(o),
    el('div', { class: 'row' }, button('پذیرش', () => act('answer', { offer: o.id, accept: true }), 'gold'),
      button('رد', () => act('answer', { offer: o.id, accept: false }))))));
  const list = [...new Set(S.owners.map(o => S.codes[o]))].filter(c => c !== me.code)
    .sort((a, b) => countryName(a).localeCompare(countryName(b), 'fa'));
  const pick = el('select', { onchange: e => { dipTarget = e.target.value; e.target.blur(); renderPanel(); } },
    el('option', { value: '' }, '— انتخاب کشور —'),
    list.map(c => el('option', { value: c, selected: c === dipTarget }, countryName(c) + (S.players[c] ? ' 👤' : ''))));
  out.push(pick);
  if (!dipTarget || !list.includes(dipTarget)) return out;
  const c = dipTarget, war = me.wars.includes(c), ally = me.allies.includes(c);
  const send = (action, give, want) => act('diplomacy', { target: c, action, give, want });
  out.push(line('روابط', fa(me.relations[c])), line('وضعیت', war ? 'جنگ' : ally ? 'متحد' : 'صلح'));
  if (war) out.push(button('🕊 پیشنهاد صلح', () => send('peace'), 'gold'));
  else {
    out.push(button('💬 بهبود روابط (۶۰ پول)', () => send('improve')),
      ally ? button('💔 لغو اتحاد', () => send('break')) : button('🤝 پیشنهاد اتحاد (روابط ۴۰+)', () => send('alliance')),
      button('⚔️ اعلان جنگ', () => modal(el('h2', {}, 'اعلان جنگ؟'),
        el('p', {}, 'به ' + countryName(c) + ' اعلان جنگ می‌کنی. اتحاد و روابط از بین می‌رود.'),
        button('بله، جنگ', () => { closeModal(); send('war'); }, 'danger'), button('انصراف', closeModal)), 'danger'));
    const give = {}, want = {};
    const fields = target => Object.entries(res).map(([k, label]) => {
      target[k] = el('input', { type: 'number', min: 0, inputmode: 'numeric', placeholder: label });
      return target[k];
    });
    const values = o => Object.fromEntries(Object.entries(o).map(([k, i]) => [k, Math.floor(Number(i.value) || 0)]).filter(x => x[1] > 0));
    out.push(el('h3', {}, 'تجارت و کمک'), el('div', { class: 'muted' }, 'می‌دهم:'), el('div', { class: 'row' }, fields(give)),
      el('div', { class: 'muted' }, 'می‌خواهم:'), el('div', { class: 'row' }, fields(want)),
      button('پیشنهاد تجارت', () => send('trade', values(give), values(want)), 'gold'),
      button('ارسال کمک بلاعوض', () => send('aid', values(give))));
  }
  return out;
}
function marketPanel() {
  if (!S.me) return [el('p', { class: 'muted' }, 'ابتدا یک کشور انتخاب کن.')];
  const names = { oil: 'نفت', steel: 'صنعت', food: 'غذا' };
  const lots = el('input', { class: 'num', type: 'number', min: 1, max: 100, value: 1, inputmode: 'numeric' });
  return [el('h2', {}, 'بازار جهانی'), el('div', { class: 'row' }, el('span', { style: 'flex:1' }, 'تعداد بسته‌ی ۱۰۰تایی'), lots),
    Object.entries(names).map(([k, n]) => el('div', { class: 'box' }, el('b', {}, n), el('div', { class: 'row' },
      button(`خرید (${fa(CAT.buy[k])} پول)`, () => act('market', { resource: k, side: 'buy', lots: Number(lots.value) }), 'gold'),
      button(`فروش (+${fa(CAT.sell[k])} پول)`, () => act('market', { resource: k, side: 'sell', lots: Number(lots.value) })))))];
}
function newsPanel() {
  const block = (title, list) => [el('h3', {}, title), list.length ? [...list].reverse().map(x => el('div', { class: 'box' }, x.text)) : el('p', { class: 'muted' }, 'خبری نیست.')];
  return [block(S.me ? 'رویدادهای کشور من' : 'رویدادها', S.log), block('اخبار جهان', S.news)];
}
const TABS = { province: ['استان', provincePanel], country: ['کشور من', countryPanel], diplomacy: ['دیپلماسی', diplomacyPanel], market: ['بازار', marketPanel], weapons: ['بازار تسلیحات', weaponsPanel], news: ['اخبار', newsPanel] };
function renderPanel() {
  const badge = S && S.me && S.me.offers.length ? ` (${fa(S.me.offers.length)})` : '';
  $('tabs').replaceChildren(...Object.entries(TABS).map(([k, [label]]) =>
    el('button', { type: 'button', class: k === tab ? 'on' : '', onclick: () => { tab = k; renderPanel(); $('panel').scrollTop = 0; } }, label + (k === 'diplomacy' ? badge : ''))));
  const scroll = $('panel').scrollTop;
  $('panel').replaceChildren(...(S ? TABS[tab][1]().flat(3).filter(Boolean) : []));
  $('panel').scrollTop = scroll;
}
function renderStats() {
  if (!S) return $('stats').replaceChildren();
  const me = S.me, stat = (label, value, inc) => el('div', { class: 'stat' }, label, el('b', {}, fa(value)),
    inc === undefined ? null : el('small', { class: inc < 0 ? 'neg' : '', dir: 'ltr' }, (inc >= 0 ? '+' : '') + fa(inc)));
  const clock = el('div', { class: 'stat' }, `سرور ${fa(server)} | ${fa(S.server.days_remaining)} روز`,
    el('b', { id: 'clock' }, ''), el('small', {}, 'نوبت ' + fa(S.tick)));
  $('stats').replaceChildren(...(me ? [stat('💰 پول', me.money, me.income.money), stat('🛢 نفت', me.oil, me.income.oil),
    stat('⚙ صنعت', me.steel, me.income.steel), stat('🌾 غذا', me.food, me.income.food)] : []), clock);
}
function render() { renderStats(); renderPanel(); draw(); }

/* ---------- menu and creator tools ---------- */
function menu() {
  if (!token) return loginScreen();
  modal(el('h2', {}, 'منو'), button('🌐 تغییر سرور', serverScreen),
    button('❓ راهنما', () => modal(el('h2', {}, 'راهنما'),
      el('div', { class: 'box' }, 'کشور خود را انتخاب کن. منابع در هر نوبت خودکار اضافه می‌شوند. برای حمله: اعلان جنگ، انتخاب استان خودت، «حمله/جابه‌جایی» و سپس لمس مقصد. نیروی تازه‌خریده یا تازه‌منتقل‌شده از نوبت بعد آماده است. نیروی زمینی به همسایه می‌رود؛ هواپیما و پهپاد بُرد دارند؛ حمله‌ی دریایی به ناو نیاز دارد.'),
      button('بستن', closeModal, 'gold'))),
    button('🛠 ابزار سازنده', creatorPanel), button('خروج از حساب', () => signOut()), button('بستن', closeModal, 'gold'));
}
function creatorPanel() {
  if (!S) return toast('ابتدا وارد یک سرور شو');
  // Secrets are checked by the server. Only a 15-minute token is kept, in memory.
  const totpCode = el('input', { inputmode: 'numeric', maxlength: 6, placeholder: 'کد ۶ رقمی Google Authenticator', autocomplete: 'one-time-code' });
  const key = el('input', { type: 'password', placeholder: 'کلید مدیریت', autocomplete: 'off' });
  const code = el('select', {}, [...new Set(S.owners.map(o => S.codes[o]))].map(c => el('option', { value: c, selected: c === (selected === null ? 'IRN' : owner(selected)) }, countryName(c))));
  const fields = {}, labels = { money: 'پول', oil: 'نفت', steel: 'صنعت', food: 'غذا', stab: 'ثبات' };
  const inputs = Object.entries(labels).map(([k, l]) => fields[k] = el('input', { type: 'number', min: 0, placeholder: l }));
  const out = el('div', { class: 'muted', style: 'white-space:pre-line' });
  const header = () => ({ 'X-Admin-Token': adminToken });
  const run = async (type, extra = {}) => {
    try {
      await api('/api/admin/world', { server_id: server, type, ...extra }, header());
      out.textContent = 'انجام شد ✓'; await refresh(true);
    } catch (e) { out.textContent = e.message; }
  };
  modal(el('h2', {}, 'ابزار سازنده — سرور ' + fa(server)), key, totpCode,
    button('باز کردن قفل (۱۵ دقیقه)', async () => {
      try {
        adminT function marketPanel() {
  if (!S.me) return [el('p', { class: 'muted' }, 'ابتدا یک کشور انتخاب کن.')];
  const names = { oil: 'نفت', steel: 'صنعت', food: 'غذا' };
  const lots = el('input', { class: 'num', type: 'number', min: 1, max: 100, value: 1, inputmode: 'numeric' });
  return [el('h2', {}, 'بازار جهانی'), el('div', { class: 'row' }, el('span', { style: 'flex:1' }, 'تعداد بسته‌ی ۱۰۰تایی'), lots),
    Object.entries(names).map(([k, n]) => el('div', { class: 'box' }, el('b', {}, n), el('div', { class: 'row' },
      button(`خرید (${fa(CAT.buy[k])} پول)`, () => act('market', { resource: k, side: 'buy', lots: Number(lots.value) }), 'gold'),
      button(`فروش (+${fa(CAT.sell[k])} پول)`, () => act('market', { resource: k, side: 'sell', lots: Number(lots.value) })))))];
}
function newsPanel() {
  const block = (title, list) => [el('h3', {}, title), list.length ? [...list].reverse().map(x => el('div', { class: 'box' }, x.text)) : el('p', { class: 'muted' }, 'خبری نیست.')];
  return [block(S.me ? 'رویدادهای کشور من' : 'رویدادها', S.log), block('اخبار جهان', S.news)];
}
const TABS = { province: ['استان', provincePanel], country: ['کشور من', countryPanel], diplomacy: ['دیپلماسی', diplomacyPanel], market: ['بازار', marketPanel], news: ['اخبار', newsPanel] };
function renderPanel() {
  const badge = S && S.me && S.me.offers.length ? ` (${fa(S.me.offers.length)})` : '';
  $('tabs').replaceChildren(...Object.entries(TABS).map(([k, [label]]) =>
    el('button', { type: 'button', class: k === tab ? 'on' : '', onclick: () => { tab = k; renderPanel(); $('panel').scrollTop = 0; } }, label + (k === 'diplomacy' ? badge : ''))));
  const scroll = $('panel').scrollTop;
  $('panel').replaceChildren(...(S ? TABS[tab][1]().flat(3).filter(Boolean) : []));
  $('panel').scrollTop = scroll;
}
function renderStats() {
  if (!S) return $('stats').replaceChildren();
  const me = S.me, stat = (label, value, inc) => el('div', { class: 'stat' }, label, el('b', {}, fa(value)),
    inc === undefined ? null : el('small', { class: inc < 0 ? 'neg' : '', dir: 'ltr' }, (inc >= 0 ? '+' : '') + fa(inc)));
  const clock = el('div', { class: 'stat' }, `سرور ${fa(server)} | ${fa(S.server.days_remaining)} روز`,
    el('b', { id: 'clock' }, ''), el('small', {}, 'نوبت ' + fa(S.tick)));
  $('stats').replaceChildren(...(me ? [stat('💰 پول', me.money, me.income.money), stat('🛢 نفت', me.oil, me.income.oil),
    stat('⚙ صنعت', me.steel, me.income.steel), stat('🌾 غذا', me.food, me.income.food)] : []), clock);
}
function render() { renderStats(); renderPanel(); draw(); }

/* ---------- menu and creator tools ---------- */
function menu() {
  if (!token) return loginScreen();
  modal(el('h2', {}, 'منو'), button('🌐 تغییر سرور', serverScreen),
    button('❓ راهنما', () => modal(el('h2', {}, 'راهنما'),
      el('div', { class: 'box' }, 'کشور خود را انتخاب کن. منابع در هر نوبت خودکار اضافه می‌شوند. برای حمله: اعلان جنگ، انتخاب استان خودت، «حمله/جابه‌جایی» و سپس لمس مقصد. نیروی تازه‌خریده یا تازه‌منتقل‌شده از نوبت بعد آماده است. نیروی زمینی به همسایه می‌رود؛ هواپیما و پهپاد بُرد دارند؛ حمله‌ی دریایی به ناو نیاز دارد.'),
      button('بستن', closeModal, 'gold'))),
    button('🛠 ابزار سازنده', creatorPanel), button('خروج از حساب', () => signOut()), button('بستن', closeModal, 'gold'));
}
function creatorPanel() {
  if (!S) return toast('ابتدا وارد یک سرور شو');
  // Secrets are checked by the server. Only a 15-minute token is kept, in memory.
  const totpCode = el('input', { inputmode: 'numeric', maxlength: 6, placeholder: 'کد ۶ رقمی Google Authenticator', autocomplete: 'one-time-code' });
  const key = el('input', { type: 'password', placeholder: 'کلید مدیریت', autocomplete: 'off' });
  const code = el('select', {}, [...new Set(S.owners.map(o => S.codes[o]))].map(c => el('option', { value: c, selected: c === (selected === null ? 'IRN' : owner(selected)) }, countryName(c))));
  const fields = {}, labels = { money: 'پول', oil: 'نفت', steel: 'صنعت', food: 'غذا', stab: 'ثبات' };
  const inputs = Object.entries(labels).map(([k, l]) => fields[k] = el('input', { type: 'number', min: 0, placeholder: l }));
  const out = el('div', { class: 'muted', style: 'white-space:pre-line' });
  const header = () => ({ 'X-Admin-Token': adminToken });
  const run = async (type, extra = {}) => {
    try {
      await api('/api/admin/world', { server_id: server, type, ...extra }, header());
      out.textContent = 'انجام شد ✓'; await refresh(true);
    } catch (e) { out.textContent = e.message; }
  };
  modal(el('h2', {}, 'ابزار سازنده — سرور ' + fa(server)), key, totpCode,
    button('باز کردن قفل (۱۵ دقیقه)', async () => {
      try {
        adminToken = (await api('/api/admin/unlock', { key: key.value, code: totpCode.value })).admin_token;
        key.value = totpCode.value = ''; out.textContent = 'قفل باز شد ✓';
      } catch (e) { out.textContent = e.message; }
    }, 'gold'),
    button('فهرست بازیکنان', async () => {
      try {
        const d = await api('/api/admin/players?server_id=' + server, null, header());
        out.textContent = `کل: ${fa(d.total_players)} | آنلاین: ${fa(d.online_players)}\n` + d.players.map(p => `${p.online ? '🟢' : '⚪'} ${p.username}`).join('\n');
      } catch (e) { out.textContent = e.message; }
    }),
    el('h3', {}, 'ویرایش کشور'), code, el('div', { class: 'row' }, inputs),
    button('اعمال', () => run('edit', { country: code.value, values: Object.fromEntries(Object.entries(fields).filter(x => x[1].value !== '').map(([k, i]) => [k, Math.floor(Number(i.value))])) }), 'gold'),
    button('آزاد کردن کشور (تحویل به هوش مصنوعی)', () => run('release', { country: code.value })),
    button('اجرای یک نوبت', () => run('tick')),
    button('ریست کامل دنیای این سرور', () => confirm('دنیای این سرور از نو ساخته شود؟ حساب‌ها باقی می‌مانند.') && run('reset'), 'danger'),
    out, button('بستن', closeModal));
}
$('menuBtn').onclick = menu;
$('hint').onclick = () => { targeting = null; $('hint').hidden = true; draw(); };

/* ---------- start ---------- */
async function start() {
  modal(el('h2', {}, 'داد نقشه'), el('p', {}, 'در حال بارگذاری نقشه‌ی جهان…'));
  try {
    [MAP, CAT] = await Promise.all([fetch('/static/map.json').then(r => r.json()), api('/api/game/catalog')]);
  } catch (e) {
    return modal(el('h2', {}, 'خطا در بارگذاری'), button('تلاش دوباره', () => location.reload(), 'gold'));
  }
  MAP.provinces.forEach((p, i) => {
    const path = new Path2D(), box = [1e9, 1e9, -1e9, -1e9];
    for (const r of p.r) {
      for (let k = 0; k < r.length; k += 2) {
        k ? path.lineTo(r[k], r[k + 1]) : path.moveTo(r[k], r[k + 1]);
        box[0] = Math.min(box[0], r[k]); box[2] = Math.max(box[2], r[k]);
        box[1] = Math.min(box[1], r[k + 1]); box[3] = Math.max(box[3], r[k + 1]);
      }
      path.closePath();
    }
    paths[i] = path; boxes[i] = box;
    names[p.c] = (names[p.c] || 0) + p.a * 30;
  });
  new ResizeObserver(resize).observe($('mapWrap'));
  resize(); closeModal(); renderPanel(); goHome();
  if (!token) return loginScreen();
  try {
    await api('/api/account/me'); await refresh(true); goHome();
  } catch (e) { if (token) { toast(e.message); serverScreen(); } }
}
setInterval(() => { if (token && S && !document.hidden && !busy) refresh(false).catch(() => {}); }, 8000);
setInterval(() => {
  const c = $('clock');
  if (!c || !S) return;
  S.next_tick = Math.max(0, S.next_tick - 1);
  c.textContent = fa(Math.floor(S.next_tick / 60)) + ':' + fa(S.next_tick % 60).padStart(2, '۰');
}, 1000);
start();
