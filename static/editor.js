/* Crochet PDF Studio – editor (plain JavaScript, no build step) */
'use strict';
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const PID = location.pathname.split('/').pop();
const PT = 96 / 72;                       // 100% zoom = real size on screen
let proj, fonts = [], zoomPct = 100, Z = PT;
let sel = null;                           // {page: index, id}
let editing = null;                       // id of text box being typed in
let undoStack = [], redoStack = [], lastSnap = '';
let clip = null, curPage = 0, savedRange = null;

const icons = {
  left: '<path d="M4 6h16M4 10h10M4 14h16M4 18h10"/>', center: '<path d="M4 6h16M7 10h10M4 14h16M7 18h10"/>',
  right: '<path d="M4 6h16M10 10h10M4 14h16M10 18h10"/>', justify: '<path d="M4 6h16M4 10h16M4 14h16M4 18h16"/>',
  up: '<path d="m6 15 6-6 6 6"/>', down: '<path d="m6 9 6 6 6-6"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/>',
};
const svg = p => `<svg class="i" viewBox="0 0 24 24">${p}</svg>`;

/* ------------------------------------------------------------ helpers */
function toast(t, ms = 3200) { const e = $('#toast'); e.textContent = t; e.classList.add('show'); clearTimeout(e._t); e._t = setTimeout(() => e.classList.remove('show'), ms); }
const uid = () => 'n' + Math.random().toString(36).slice(2, 10);
const clone = o => JSON.parse(JSON.stringify(o));
const page = i => proj.pages[i];
function findItem(id) { for (let p = 0; p < proj.pages.length; p++) { const it = proj.pages[p].items.find(x => x.id === id); if (it) return { p, it }; } return null; }
const selItem = () => sel ? findItem(sel.id)?.it : null;
const elOf = id => document.querySelector(`#pages .item[data-id="${id}"]`);
const esc = s => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
function ask(title, text, okLabel = T('ok')) {
  return new Promise(res => {
    $('#cTitle').textContent = title; $('#cText').textContent = text; $('#cYes').textContent = okLabel;
    const m = $('#confirmModal'); m.classList.add('show');
    $('#cYes').onclick = () => { m.classList.remove('show'); res(true); };
    $('#cNo').onclick = () => { m.classList.remove('show'); res(false); };
  });
}

/* ------------------------------------------------------------ clean HTML from the text box */
function cleanNode(n, out) {
  for (const c of n.childNodes) {
    if (c.nodeType === 3) { out.push(esc(c.nodeValue.replace(/​/g, ''))); continue; }
    if (c.nodeType !== 1) continue;
    const tag = c.tagName;
    if (tag === 'BR') { out.push('<br>'); continue; }
    if (tag === 'DIV' || tag === 'P') { if (out.length && out[out.length - 1] !== '<br>') out.push('<br>'); cleanNode(c, out); continue; }
    let open = '', close = '';
    const st = c.style || {};
    let color = c.getAttribute && (c.getAttribute('color') || '');
    if (st.color) color = st.color;
    if (color) { open += `<span style="color:${toHex(color)}">`; close = '</span>' + close; }
    const fw = st.fontWeight;
    if (tag === 'B' || tag === 'STRONG' || fw === 'bold' || +fw >= 600) { open += '<b>'; close = '</b>' + close; }
    else if (fw === 'normal' || (fw && +fw < 600)) { open += '<span style="font-weight:normal">'; close = '</span>' + close; }
    if (tag === 'U' || (st.textDecoration || st.textDecorationLine || '').includes('underline')) { open += '<u>'; close = '</u>' + close; }
    if (tag === 'A' && c.getAttribute('href')) { open += `<a href="${esc(c.getAttribute('href'))}">`; close = '</a>' + close; }
    out.push(open); cleanNode(c, out); out.push(close);
  }
}
function cleanHTML(h) {
  const d = document.createElement('div'); d.innerHTML = h; const out = []; cleanNode(d, out);
  let r = out.join('').replace(/<span style="color:[^"]*"><\/span>|<b><\/b>|<u><\/u>/g, '');
  return r.replace(/(<br>)+$/, '');
}
function toHex(c) {
  if (c.startsWith('#')) return c.length === 4 ? '#' + [...c.slice(1)].map(x => x + x).join('') : c.toLowerCase();
  const m = c.match(/\d+/g); if (!m) return '#000000';
  return '#' + m.slice(0, 3).map(v => (+v).toString(16).padStart(2, '0')).join('');
}
const plain = h => { const d = document.createElement('div'); d.innerHTML = h; return d.textContent; };

/* ------------------------------------------------------------ history + saving */
const snap = () => JSON.stringify(proj.pages);
function commit() {
  const s = snap(); if (s === lastSnap) return;
  undoStack.push(lastSnap); if (undoStack.length > 200) undoStack.shift();
  redoStack = []; lastSnap = s; scheduleSave(); updateUndo(); scheduleThumbs();
}
function undo() { stopEditing(); if (!undoStack.length) return; redoStack.push(lastSnap); lastSnap = undoStack.pop(); proj.pages = JSON.parse(lastSnap); afterHistory(); }
function redo() { stopEditing(); if (!redoStack.length) return; undoStack.push(lastSnap); lastSnap = redoStack.pop(); proj.pages = JSON.parse(lastSnap); afterHistory(); }
function afterHistory() { if (sel && !findItem(sel.id)) sel = null; renderAll(); scheduleSave(); updateUndo(); }
function updateUndo() { $('#undo').disabled = !undoStack.length; $('#redo').disabled = !redoStack.length; }
let saveT;
function scheduleSave() {
  $('#saved span').textContent = T('saving'); clearTimeout(saveT);
  saveT = setTimeout(save, 700);
}
async function save() {
  try {
    const r = await fetch('/api/project/' + PID, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(proj) });
    if (r.status === 401) { location.href = '/login'; return; }
    $('#saved span').textContent = r.ok ? T('saved') : T('not_saved');
  } catch (e) { $('#saved span').textContent = T('not_saved_net'); }
}

/* ------------------------------------------------------------ rendering */
function setZoom(pct, keepCenter = true) {
  const sc = $('#scroller');
  const fx = (sc.scrollLeft + sc.clientWidth / 2) / Math.max(1, sc.scrollWidth), fy = (sc.scrollTop + sc.clientHeight / 2) / Math.max(1, sc.scrollHeight);
  zoomPct = Math.max(25, Math.min(300, Math.round(pct))); Z = PT * zoomPct / 100;
  $('#zoomRange').value = zoomPct; $('#zoomPct').textContent = zoomPct + '%';
  renderAll();
  if (keepCenter) { sc.scrollLeft = fx * sc.scrollWidth - sc.clientWidth / 2; sc.scrollTop = fy * sc.scrollHeight - sc.clientHeight / 2; }
}
function fitZoom() {
  const sc = $('#scroller'); const maxW = Math.max(...proj.pages.map(p => p.w));
  setZoom(Math.min(150, (sc.clientWidth - 140) / (maxW * PT) * 100), false);
}

function styleItem(el, it, z) {
  el.style.left = it.x * z + 'px'; el.style.top = it.y * z + 'px'; el.style.width = it.w * z + 'px';
  if (it.type === 'image') { el.style.height = it.h * z + 'px'; return; }
  const c = el.firstChild, s = c.style;
  s.fontFamily = `"${it.font}", "Segoe UI", sans-serif`; s.fontSize = it.size * z + 'px';
  s.lineHeight = it.lh; s.color = it.color; s.textAlign = it.align; s.fontWeight = it.bold ? 'bold' : 'normal';
}
function buildItem(it, z, mini) {
  const el = document.createElement('div');
  el.className = 'item ' + it.type; el.dataset.id = it.id;
  if (it.type === 'image') { const im = document.createElement('img'); im.src = imgURL(it.src); im.draggable = false; el.appendChild(im); }
  else { const c = document.createElement('div'); c.className = 'content'; c.innerHTML = it.html || ''; el.appendChild(c); }
  styleItem(el, it, z);
  return el;
}
const imgURL = src => `/p/${PID}/${src}`;
function buildPage(pg, z, mini) {
  const d = document.createElement('div'); d.className = 'page';
  d.style.width = pg.w * z + 'px'; d.style.height = pg.h * z + 'px';
  if (pg.bg) d.style.backgroundImage = `url('/p/${PID}/${pg.bg}')`;
  for (const it of pg.items) d.appendChild(buildItem(it, z, mini));
  return d;
}
function renderAll() {
  const wrap = $('#pages'); wrap.innerHTML = '';
  proj.pages.forEach((pg, i) => {
    const w = document.createElement('div'); w.className = 'pagewrap'; w.dataset.page = i;
    w.innerHTML = `<div class="pagelabel">${T('page_n', { n: i + 1 })}</div>`;
    const p = buildPage(pg, Z); p.dataset.page = i; w.appendChild(p); wrap.appendChild(w);
  });
  measureAll(); if (sel) showSelection(); else updateCtx(); renderThumbs(); updatePageInfo();
}
function measure(it) {
  if (it.type !== 'text') return; const el = elOf(it.id); if (el) it.h = +(el.offsetHeight / Z).toFixed(2);
}
function measureAll() { for (const pg of proj.pages) for (const it of pg.items) measure(it); }
function refreshItem(it) { const el = elOf(it.id); if (!el) return; styleItem(el, it, Z); if (it.type === 'text' && editing !== it.id) el.firstChild.innerHTML = it.html; measure(it); placeHandles(); }
function rerenderPage(i) {
  const w = $(`.pagewrap[data-page="${i}"]`); if (!w) return renderAll();
  const p = buildPage(page(i), Z); p.dataset.page = i; w.replaceChild(p, w.querySelector('.page'));
  for (const it of page(i).items) measure(it); if (sel) showSelection();
}

/* thumbnails */
let thumbT;
function scheduleThumbs() { clearTimeout(thumbT); thumbT = setTimeout(renderThumbs, 350); }
function renderThumbs() {
  const box = $('#thumbs'); box.innerHTML = '';
  proj.pages.forEach((pg, i) => {
    const t = document.createElement('div'); t.className = 'thumb' + (i === curPage ? ' on' : ''); t.dataset.page = i;
    const tz = 190 / pg.w; const mini = buildPage(pg, tz, true); mini.classList.add('mini'); mini.classList.remove('page');
    mini.style.position = 'relative'; mini.style.backgroundSize = '100% 100%';
    t.appendChild(mini);
    t.insertAdjacentHTML('beforeend', `<span class="num">${i + 1}</span><div class="acts">
      <button data-a="up" title="${T('move_up')}">${svg(icons.up)}</button><button data-a="down" title="${T('move_down')}">${svg(icons.down)}</button>
      <button data-a="del" title="${T('del_page')}">${svg(icons.trash)}</button></div>`);
    t.onclick = e => { const a = e.target.closest('button')?.dataset.a; if (a) return pageAction(a, i); gotoPage(i); };
    box.appendChild(t);
  });
}
async function pageAction(a, i) {
  stopEditing();
  if (a === 'del') {
    if (proj.pages.length < 2) return toast(T('one_page'));
    if (!await ask(T('del_page_q', { n: i + 1 }), T('del_page_t'), T('del_page'))) return;
    proj.pages.splice(i, 1); sel = null;
  } else {
    const j = a === 'up' ? i - 1 : i + 1; if (j < 0 || j >= proj.pages.length) return;
    [proj.pages[i], proj.pages[j]] = [proj.pages[j], proj.pages[i]]; curPage = j;
  }
  renderAll(); commit();
}
function gotoPage(i) {
  const w = $(`.pagewrap[data-page="${i}"]`); if (!w) return;
  $('#scroller').scrollTo({ top: w.offsetTop - 30, behavior: 'smooth' }); curPage = i; highlightThumb();
}
function highlightThumb() { $$('.thumb').forEach(t => t.classList.toggle('on', +t.dataset.page === curPage)); updatePageInfo(); }
function updatePageInfo() { $('#pageInfo').textContent = `${T('page_n', { n: curPage + 1 })} / ${proj.pages.length}`; }
function trackPage() {
  const sc = $('#scroller'), mid = sc.getBoundingClientRect().top + sc.clientHeight / 2;
  let best = curPage, bd = 1e9;
  $$('.pagewrap').forEach(w => { const r = w.getBoundingClientRect(); const d = mid < r.top ? r.top - mid : mid > r.bottom ? mid - r.bottom : 0; if (d < bd) { bd = d; best = +w.dataset.page; } });
  if (best !== curPage) { curPage = best; highlightThumb(); const t = $(`.thumb[data-page="${best}"]`); t && t.scrollIntoView({ block: 'nearest' }); }
}

/* ------------------------------------------------------------ selection */
function select(id) {
  if (editing && editing !== id) stopEditing();
  $$('#pages .item.sel').forEach(e => e.classList.remove('sel'));
  const f = id && findItem(id); sel = f ? { page: f.p, id } : null;
  showSelection();
}
function showSelection() {
  $$('.handle').forEach(h => h.remove()); $$('#pages .item.sel').forEach(e => e.classList.remove('sel'));
  const it = selItem(); if (!it) { sel = null; updateCtx(); return; }
  const el = elOf(it.id); if (!el) return;
  el.classList.add('sel');
  const hs = it.type === 'image' ? ['nw', 'ne', 'sw', 'se', 'side-n', 'side-s', 'side-e', 'side-w'] : ['nw', 'ne', 'sw', 'se', 'side-e', 'side-w'];
  for (const h of hs) { const d = document.createElement('div'); d.className = 'handle ' + h; d.dataset.h = h; el.appendChild(d); }
  placeHandles(); updateCtx();
}
function placeHandles() {
  const pos = { nw: [0, 0], ne: [1, 0], sw: [0, 1], se: [1, 1], 'side-n': [.5, 0], 'side-s': [.5, 1], 'side-e': [1, .5], 'side-w': [0, .5] };
  $$('.handle').forEach(h => { const [x, y] = pos[h.dataset.h]; h.style.left = x * 100 + '%'; h.style.top = y * 100 + '%'; });
}

/* ------------------------------------------------------------ context toolbar */
function updateCtx() {
  const it = selItem();
  $('#ctxText').classList.toggle('on', it?.type === 'text');
  $('#ctxImage').classList.toggle('on', it?.type === 'image');
  $('#ctxCommon').classList.toggle('on', !!it);
  $('#ctxNone').classList.toggle('on', !it);
  if (!it) return;
  if (it.type === 'text') {
    $('#fontName').textContent = it.font; $('#fontName').style.fontFamily = `"${it.font}"`;
    $('#sizeIn').value = +(+it.size).toFixed(1);
    $('#colorBar').style.background = it.color;
    $('#boldBtn').classList.toggle('on', !!it.bold);
    $('#ulBtn').classList.toggle('on', /^<u>[\s\S]*<\/u>$/.test(it.html));
    $('#alignIcon').innerHTML = icons[it.align] || icons.left;
    $('#lhRange').value = it.lh; $('#lhVal').textContent = (+it.lh).toFixed(2);
  }
}
function closePops() { $$('.pop.show').forEach(p => p.classList.remove('show')); }
function togglePop(id) { const p = $(id); const was = p.classList.contains('show'); closePops(); if (!was) p.classList.add('show'); return !was; }

function setProp(k, v) { const it = selItem(); if (!it) return; it[k] = v; refreshItem(it); updateCtx(); commit(); }

/* rich-text helpers while typing */
function hasRange() {
  if (!editing) return false; const s = getSelection();
  if (s.rangeCount && !s.isCollapsed && elOf(editing).contains(s.anchorNode)) return true;
  if (savedRange && !savedRange.collapsed) { s.removeAllRanges(); s.addRange(savedRange); return true; }
  return false;
}
function execOnRange(cmd, val) {
  document.execCommand('styleWithCSS', false, false); document.execCommand(cmd, false, val);
  const it = selItem(); it.html = cleanHTML(elOf(it.id).firstChild.innerHTML); measure(it); commit();
}
function applyColor(c) {
  if (hasRange()) return execOnRange('foreColor', c);
  const it = selItem(); if (!it) return;
  it.html = it.html.replace(/<span style="color:[^"]*">([\s\S]*?)<\/span>/g, '$1'); it.color = c;
  if (editing) elOf(it.id).firstChild.innerHTML = it.html;
  refreshItem(it); updateCtx(); commit();
}
function toggleBold() {
  if (hasRange()) return execOnRange('bold');
  const it = selItem(); if (!it || it.type !== 'text') return;
  it.bold = !it.bold; it.html = it.html.replace(/<\/?b>/g, '').replace(/<span style="font-weight:normal">([\s\S]*?)<\/span>/g, '$1');
  if (editing) elOf(it.id).firstChild.innerHTML = it.html;
  refreshItem(it); updateCtx(); commit();
}
function toggleUnderline() {
  if (hasRange()) return execOnRange('underline');
  const it = selItem(); if (!it || it.type !== 'text') return;
  const all = /^<u>[\s\S]*<\/u>$/.test(it.html);
  const inner = it.html.replace(/<\/?u>/g, ''); it.html = all ? inner : `<u>${inner}</u>`;
  if (editing) elOf(it.id).firstChild.innerHTML = it.html;
  refreshItem(it); updateCtx(); commit();
}

/* ------------------------------------------------------------ fonts + colours */
function setupFonts() {
  $('#fontfaces').textContent = fonts.map(f =>
    `@font-face{font-family:"${f.name}";src:url(/fonts/${f.regular});font-weight:normal}` +
    `@font-face{font-family:"${f.name}";src:url(/fonts/${f.bold});font-weight:bold}`).join('\n');
  const list = () => {
    const q = $('#fontSearch').value.toLowerCase(); const it = selItem(); let html = '', cat = '';
    for (const f of fonts.filter(f => f.name.toLowerCase().includes(q))) {
      if (f.category !== cat) { cat = f.category; html += `<div class="cat">${cat}</div>`; }
      html += `<button data-f="${f.name}" class="${it && it.font === f.name ? 'on' : ''}" style='font-family:"${f.name}"'>${f.name}</button>`;
    }
    $('#fontList').innerHTML = html;
  };
  $('#fontSearch').oninput = list;
  $('#fontBtn').onclick = () => { if (togglePop('#fontPop')) { $('#fontSearch').value = ''; list(); } };
  $('#fontList').onclick = e => { const b = e.target.closest('button'); if (!b) return; setProp('font', b.dataset.f); closePops(); };
  $('#fontShow').innerHTML = fonts.map(f => `<div style='font-family:"${f.name}"'>${f.name} – Élan ñ ü ß<small>${f.category}</small></div>`).join('');
}
const PALETTE = ['#000000', '#3f3f46', '#71717a', '#a1a1aa', '#d4d4d8', '#ffffff', '#cd0505', '#ef4444', '#f97316', '#f59e0b', '#eab308', '#84cc16', '#22c55e', '#10b981',
  '#06b6d4', '#3b82f6', '#6366f1', '#7c3aed', '#a855f7', '#d946ef', '#ec4899', '#f472b6', '#fda4af', '#7c2d12', '#78350f', '#14532d', '#1e3a8a', '#4c1d95'];
function docColors() {
  const s = new Set();
  for (const pg of proj.pages) for (const it of pg.items) if (it.type === 'text') {
    s.add(it.color.toLowerCase()); for (const m of (it.html || '').matchAll(/color:(#[0-9a-f]{6})/gi)) s.add(m[1].toLowerCase());
  }
  return [...s].slice(0, 14);
}
function buildColorPop() {
  const it = selItem(); const cur = (it?.color || '').toLowerCase();
  const sw = arr => arr.map(c => `<button data-c="${c}" style="background:${c}" class="${c === cur ? 'on' : ''}" title="${c}"></button>`).join('');
  $('#colorPop').innerHTML = `<div class="lbl">${T('colours_doc')}</div><div class="sw">${sw(docColors())}</div>
    <div class="lbl">${T('colours_def')}</div><div class="sw">${sw(PALETTE)}</div>
    <div class="custom"><input type="color" id="colorPick" value="${cur || '#000000'}"><input type="text" id="colorHex" value="${cur}" maxlength="7"></div>`;
  $('#colorPop').onmousedown = e => { if (e.target.tagName === 'BUTTON') e.preventDefault(); };
  $('#colorPop').onclick = e => { const b = e.target.closest('button'); if (b) { applyColor(b.dataset.c); closePops(); } };
  $('#colorPick').oninput = e => { $('#colorHex').value = e.target.value; };
  $('#colorPick').onchange = e => applyColor(e.target.value);
  $('#colorHex').onchange = e => { const v = e.target.value.trim(); if (/^#?[0-9a-f]{6}$/i.test(v)) applyColor(v.startsWith('#') ? v : '#' + v); };
}

/* ------------------------------------------------------------ editing text */
function startEditing(id, clientX, clientY) {
  const it = findItem(id)?.it; if (!it || it.type !== 'text') return;
  if (editing && editing !== id) stopEditing();
  select(id); editing = id;
  const el = elOf(id), c = el.firstChild; el.classList.add('editing'); c.contentEditable = 'true'; c.spellcheck = false; c.focus();
  const s = getSelection(); s.removeAllRanges();
  let r = clientX != null && document.caretRangeFromPoint ? document.caretRangeFromPoint(clientX, clientY) : null;
  if (!r || !c.contains(r.startContainer)) { r = document.createRange(); r.selectNodeContents(c); if (clientX != null) r.collapse(false); }
  s.addRange(r);
}
function stopEditing() {
  if (!editing) return; const f = findItem(editing); const el = elOf(editing); editing = null; savedRange = null;
  if (el) { el.classList.remove('editing'); el.firstChild.contentEditable = 'false'; }
  getSelection().removeAllRanges();
  if (!f) return;
  const it = f.it; it.html = cleanHTML(el ? el.firstChild.innerHTML : it.html);
  if (!plain(it.html).trim() && !it.orig) { page(f.p).items = page(f.p).items.filter(x => x !== it); sel = null; rerenderPage(f.p); updateCtx(); }
  else refreshItem(it);
  commit();
}
document.addEventListener('selectionchange', () => {
  if (!editing) return; const s = getSelection(); const el = elOf(editing);
  if (s.rangeCount && el && el.contains(s.anchorNode)) savedRange = s.getRangeAt(0).cloneRange();
});
$('#pages').addEventListener('input', e => {
  if (!editing) return; const it = selItem(); if (!it) return;
  it.html = e.target.closest('.content').innerHTML; measure(it); scheduleThumbs(); $('#saved span').textContent = T('editing');
});
$('#pages').addEventListener('paste', e => {
  if (!editing) return; e.preventDefault();
  document.execCommand('insertText', false, (e.clipboardData || window.clipboardData).getData('text/plain'));
});
$('#pages').addEventListener('keydown', e => {
  if (!editing) return;
  if (e.key === 'Enter') { e.preventDefault(); document.execCommand('insertLineBreak'); }
});

/* ------------------------------------------------------------ mouse: select, drag, resize */
let drag = null;
$('#pages').addEventListener('pointerdown', e => {
  closePops(); hideMenu();
  if (e.button === 2) return;
  const h = e.target.closest('.handle'), itEl = e.target.closest('.item');
  if (!itEl) { if (e.target.closest('.page')) { stopEditing(); select(null); } return; }
  const id = itEl.dataset.id;
  if (editing === id && !h) return;                 // normal text selection while typing
  e.preventDefault();
  const wasSel = sel && sel.id === id;
  if (!wasSel) select(id); else if (editing) stopEditing();
  const it = selItem(); const pg = page(sel.page);
  drag = { id, it, pg, sx: e.clientX, sy: e.clientY, x: it.x, y: it.y, w: it.w, h: it.h || 10, size: it.size, handle: h?.dataset.h, moved: false, wasSel };
  itEl.setPointerCapture(e.pointerId);
});
$('#pages').addEventListener('pointermove', e => {
  if (!drag) return;
  const dx = (e.clientX - drag.sx) / Z, dy = (e.clientY - drag.sy) / Z;
  if (!drag.moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) < 3) return;
  drag.moved = true; const it = drag.it;
  if (drag.handle) resizeBy(it, drag, dx, dy, e.shiftKey); else moveBy(it, drag, dx, dy);
  refreshItem(it);
});
$('#pages').addEventListener('pointerup', e => {
  if (!drag) return; const d = drag; drag = null; clearGuides();
  if (d.moved) { commit(); return; }
  if (d.wasSel && d.it.type === 'text' && !d.handle) startEditing(d.id, e.clientX, e.clientY);
});
$('#pages').addEventListener('dblclick', e => {
  const itEl = e.target.closest('.item.text'); if (itEl && editing !== itEl.dataset.id) startEditing(itEl.dataset.id, e.clientX, e.clientY);
});

function moveBy(it, d, dx, dy) {
  let x = d.x + dx, y = d.y + dy; const w = it.w, h = it.h || d.h, pg = d.pg;
  const tol = 5 / Z; const xs = [pg.w / 2], ys = [pg.h / 2];
  for (const o of pg.items) if (o !== it && o.w < pg.w * .9) { xs.push(o.x, o.x + o.w / 2, o.x + o.w); ys.push(o.y, o.y + (o.h || 0) / 2, o.y + (o.h || 0)); }
  clearGuides(); let gx = null, gy = null;
  for (const [off] of [[0], [w / 2], [w]]) for (const c of xs) if (gx === null && Math.abs(x + off - c) < tol) { x = c - off; gx = c; }
  for (const [off] of [[0], [h / 2], [h]]) for (const c of ys) if (gy === null && Math.abs(y + off - c) < tol) { y = c - off; gy = c; }
  const pEl = $(`.page[data-page="${pages().indexOf(pg)}"]`);
  if (gx !== null) guide(pEl, 'v', gx); if (gy !== null) guide(pEl, 'h', gy);
  it.x = +x.toFixed(2); it.y = +y.toFixed(2);
}
const pages = () => proj.pages;
function resizeBy(it, d, dx, dy, free) {
  const h = d.handle; const minS = 8;
  if (it.type === 'image') {
    let x = d.x, y = d.y, w = d.w, hh = d.h; const ratio = d.w / d.h;
    const E = ['ne', 'se', 'side-e'].includes(h), W = ['nw', 'sw', 'side-w'].includes(h);
    const N = ['nw', 'ne', 'side-n'].includes(h), S = ['sw', 'se', 'side-s'].includes(h);
    if (E) w = Math.max(minS, d.w + dx);
    if (W) { w = Math.max(minS, d.w - dx); x = d.x + d.w - w; }
    if (S) hh = Math.max(minS, d.h + dy);
    if (N) { hh = Math.max(minS, d.h - dy); y = d.y + d.h - hh; }
    if (!h.startsWith('side') && !free) {                  // corners keep the shape
      hh = w / ratio; y = N ? d.y + d.h - hh : d.y;
    }
    Object.assign(it, { x: +x.toFixed(2), y: +y.toFixed(2), w: +w.toFixed(2), h: +hh.toFixed(2) });
    sizeTag(it, `${Math.round(it.w)} × ${Math.round(it.h)}`);
  } else {
    if (h === 'side-e') it.w = Math.max(20, d.w + dx);
    else if (h === 'side-w') { it.w = Math.max(20, d.w - dx); it.x = d.x + d.w - it.w; }
    else {                                                  // corners: scale the text like Canva
      const nw = Math.max(20, h.includes('e') ? d.w + dx : d.w - dx); const k = nw / d.w;
      it.w = nw; it.size = +Math.max(4, d.size * k).toFixed(2);
      if (h.includes('w')) it.x = d.x + d.w - nw;
      if (h.includes('n')) it.y = d.y + d.h - d.h * k;
      updateCtx(); sizeTag(it, `${(+it.size).toFixed(1)} pt`);
    }
    it.w = +it.w.toFixed(2); it.x = +it.x.toFixed(2); it.y = +it.y.toFixed(2);
  }
}
function guide(pEl, kind, v) { if (!pEl) return; const g = document.createElement('div'); g.className = 'guide ' + kind; g.style[kind === 'v' ? 'left' : 'top'] = v * Z + 'px'; pEl.appendChild(g); }
function sizeTag(it, t) { clearTag(); const el = elOf(it.id); if (!el) return; const s = document.createElement('div'); s.className = 'sizetag'; s.textContent = t; s.style.left = '50%'; s.style.top = '100%'; el.appendChild(s); }
function clearTag() { $$('.sizetag').forEach(g => g.remove()); }
function clearGuides() { $$('.guide').forEach(g => g.remove()); clearTag(); }

/* ------------------------------------------------------------ item actions */
function deleteSel() {
  const f = sel && findItem(sel.id); if (!f) return; stopEditing();
  page(f.p).items = page(f.p).items.filter(x => x.id !== f.it.id); sel = null; rerenderPage(f.p); updateCtx(); commit();
}
function duplicateSel() {
  const f = sel && findItem(sel.id); if (!f) return; stopEditing();
  const n = clone(f.it); n.id = uid(); n.orig = false; n.x += 12; n.y += 12;
  const items = page(f.p).items; items.splice(items.indexOf(f.it) + 1, 0, n);
  rerenderPage(f.p); select(n.id); commit();
}
function layer(dir) {
  const f = sel && findItem(sel.id); if (!f) return; const items = page(f.p).items; const i = items.indexOf(f.it);
  let j = dir === 'front' ? items.length - 1 : dir === 'back' ? 0 : i + dir; j = Math.max(0, Math.min(items.length - 1, j));
  if (i === j) return; items.splice(i, 1); items.splice(j, 0, f.it); rerenderPage(f.p); commit();
}
function nudge(dx, dy) { const it = selItem(); if (!it) return; it.x += dx; it.y += dy; refreshItem(it); commit(); }
function changeCase() {
  const it = selItem(); if (!it) return; const t = plain(it.html); const up = t === t.toUpperCase();
  const d = document.createElement('div'); d.innerHTML = it.html; let first = true;
  const walk = n => { for (const c of n.childNodes) { if (c.nodeType === 3) { let v = c.nodeValue; if (!up) v = v.toUpperCase(); else { v = v.toLowerCase().replace(/(^|[.!?]\s+)(\p{L})/gu, (m, a, b) => a + b.toUpperCase()); if (first && v.trim()) { v = v.replace(/\p{L}/u, ch => ch.toUpperCase()); } } if (v.trim()) first = false; c.nodeValue = v; } else walk(c); } };
  walk(d); it.html = d.innerHTML; if (editing) elOf(it.id).firstChild.innerHTML = it.html; refreshItem(it); commit();
}
function visibleCenter(i) {
  const pw = $(`.page[data-page="${i}"]`), sc = $('#scroller'); const r = pw.getBoundingClientRect(), s = sc.getBoundingClientRect();
  const y = (Math.max(r.top, s.top) + Math.min(r.bottom, s.bottom)) / 2 - r.top;
  return { x: page(i).w / 2, y: Math.max(20, Math.min(page(i).h - 40, y / Z)) };
}
const PRESETS = {
  h1: { html: 'Add a heading', size: 30, bold: true, w: 360 }, h2: { html: 'Add a subheading', size: 20, bold: true, w: 300 },
  body: { html: 'Add a little bit of body text', size: 12, bold: false, w: 260 },
  row: { html: 'Row 1: 6 SC in MR (6)', size: 12, bold: false, w: 260 },
  materials: { html: '<b>Materials:</b> yarn, 3 mm hook, safety eyes, stuffing, needle', size: 12, bold: false, w: 300 },
  note: { html: '<span style="color:#cd0505">Note:</span> stuff firmly as you go.', size: 12, bold: false, w: 260 },
  copyright: { html: '© Pattern by Threadelle. Please do not share or resell this pattern.', size: 9, bold: false, w: 320 },
};
function lastTextStyle() {
  for (const it of page(curPage).items) if (it.type === 'text' && it.orig) return { font: it.font, color: it.color };
  return { font: 'Mali', color: '#1f1b2e' };
}
function addText(kind) {
  stopEditing(); const p = PRESETS[kind]; const c = visibleCenter(curPage); const st = lastTextStyle();
  const it = { id: uid(), type: 'text', x: +(c.x - p.w / 2).toFixed(2), y: +c.y.toFixed(2), w: p.w, html: p.html, font: st.font, size: p.size, bold: p.bold, color: st.color, align: kind.startsWith('h') ? 'center' : 'left', lh: 1.3, orig: false };
  page(curPage).items.push(it); rerenderPage(curPage); commit(); startEditing(it.id);
  const r = document.createRange(); r.selectNodeContents(elOf(it.id).firstChild); const s = getSelection(); s.removeAllRanges(); s.addRange(r);
}
function addImage(src, nw, nh) {
  stopEditing(); const pg = page(curPage); const c = visibleCenter(curPage);
  const w = Math.min(pg.w * .45, nw), h = w * nh / nw;
  const it = { id: uid(), type: 'image', x: +(c.x - w / 2).toFixed(2), y: +(c.y - h / 2).toFixed(2), w: +w.toFixed(2), h: +h.toFixed(2), src, orig: false };
  pg.items.push(it); rerenderPage(curPage); select(it.id); commit();
}
async function upload(file) {
  const fd = new FormData(); fd.append('file', file); toast(T('uploading'));
  const r = await fetch(`/api/project/${PID}/upload`, { method: 'POST', body: fd }); const j = await r.json();
  if (!r.ok) { toast(I18N.err(j, 'upload_failed')); return null; } loadUploads(); return j;
}
let imgMode = 'add';
$('#imgFile').onchange = async e => {
  const f = e.target.files[0]; e.target.value = ''; if (!f) return; const j = await upload(f); if (!j) return;
  if (imgMode === 'replace') {
    const it = selItem(); if (!it) return; it.src = j.src; it.h = +(it.w * j.h / j.w).toFixed(2);
    refreshItem(it); elOf(it.id).firstChild.src = imgURL(j.src); commit(); toast(T('pic_replaced'));
  } else addImage(j.src, j.w, j.h);
};
async function loadUploads() {
  const r = await fetch(`/api/project/${PID}/uploads`); const list = await r.json();
  $('#uploads').innerHTML = list.length ? list.map(s => `<img src="${imgURL(s)}" data-src="${s}">`).join('') : `<p class="hint">${T('no_uploads')}</p>`;
}
function docPics() {
  const seen = new Set(); const out = [];
  for (const pg of proj.pages) for (const it of pg.items) if (it.type === 'image' && it.src.startsWith('img/') && !seen.has(it.src)) { seen.add(it.src); out.push(it.src); }
  for (const s of (window._origPics || [])) if (!seen.has(s)) { seen.add(s); out.push(s); }
  $('#docpics').innerHTML = out.map(s => `<img src="${imgURL(s)}" data-src="${s}">`).join('') || `<p class="hint">${T('no_docpics')}</p>`;
}
function picClick(e) {
  const im = e.target.closest('img'); if (!im) return; addImage(im.dataset.src, im.naturalWidth || 400, im.naturalHeight || 300);
}

/* ------------------------------------------------------------ right-click menu */
function hideMenu() { $('#menu').classList.remove('show'); }
$('#pages').addEventListener('contextmenu', e => {
  const itEl = e.target.closest('.item'); if (!itEl) return; e.preventDefault();
  if (!sel || sel.id !== itEl.dataset.id) select(itEl.dataset.id);
  const it = selItem(); const m = $('#menu');
  m.innerHTML = (it.type === 'text' ? `<button data-a="edit">${T('m_edit')}</button>` : `<button data-a="replace">${T('m_replace')}</button>`) +
    `<button data-a="dup">${T('m_dup')}<kbd>Ctrl+D</kbd></button><button data-a="copy">${T('m_copy')}<kbd>Ctrl+C</kbd></button><hr>
     <button data-a="front">${T('m_front')}</button><button data-a="fwd">${T('m_fwd')}</button><button data-a="bwd">${T('m_bwd')}</button><button data-a="back">${T('m_back')}</button><hr>
     <button data-a="del" style="color:#b91c1c">${T('m_del')}<kbd>Del</kbd></button>`;
  m.style.left = Math.min(e.clientX, innerWidth - 230) + 'px'; m.style.top = Math.min(e.clientY, innerHeight - 330) + 'px'; m.classList.add('show');
  m.onclick = ev => {
    const a = ev.target.closest('button')?.dataset.a; hideMenu();
    ({ edit: () => startEditing(it.id), replace: () => { imgMode = 'replace'; $('#imgFile').click(); }, dup: duplicateSel, copy: copySel, del: deleteSel,
       front: () => layer('front'), back: () => layer('back'), fwd: () => layer(1), bwd: () => layer(-1) })[a]?.();
  };
});
function copySel() { const it = selItem(); if (it) { clip = clone(it); toast(T('copied')); } }
function paste() {
  if (!clip) return; const n = clone(clip); n.id = uid(); n.orig = false; n.x += 12; n.y += 12; clip = clone(n);
  page(curPage).items.push(n); rerenderPage(curPage); select(n.id); commit();
}

/* ------------------------------------------------------------ export */
async function exportPDF() {
  stopEditing(); measureAll(); const m = $('#exportModal'), b = $('#exportBox');
  b.innerHTML = `<div style="display:flex;flex-direction:column;align-items:center;gap:14px;padding:10px"><div class="spinner"></div><b>${T('making')}</b><p style="margin:0">${T('untouched')}</p></div>`;
  m.classList.add('show');
  try {
    const r = await fetch(`/api/project/${PID}/export`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(proj) });
    const j = await r.json(); if (!r.ok) throw new Error(I18N.err(j));
    const rep = j.report; $('#saved span').textContent = T('saved');
    const notes = rep.problems.length ? `<div class="notes">${rep.problems.map(p => `<div>• ${esc(p)}</div>`).join('')}</div>` : '';
    b.innerHTML = `<div class="exp-ok"><svg class="i" viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"/></svg></div>
      <h3>${T('ready')}</h3><p>${T('ready_t', { a: rep.changed_text, b: rep.changed_images })}</p>${notes}
      <div class="row"><button class="btn btn-light" id="expClose">${T('keep_editing')}</button><a class="btn btn-light" href="${j.preview}" target="_blank">${T('preview')}</a>
      <a class="btn btn-primary" href="${j.url}" id="expDl"><svg class="i" viewBox="0 0 24 24"><path d="M12 3v12M7 10l5 5 5-5M5 21h14"/></svg>${T('download')}</a></div>`;
  } catch (e) {
    b.innerHTML = `<h3>${T('went_wrong')}</h3><p>${esc(e.message || T('e_offline'))}</p><div class="row"><button class="btn btn-light" id="expClose">${T('close')}</button></div>`;
  }
  $('#expClose').onclick = () => m.classList.remove('show');
}

/* ------------------------------------------------------------ wiring */
function wire() {
  $('#home').onclick = () => location.href = '/designs';
  $('#undo').onclick = undo; $('#redo').onclick = redo;
  $('#export').onclick = exportPDF;
  $('#title').onchange = e => { proj.name = e.target.value.trim() || proj.name; document.title = proj.name + ' – Crochet PDF Studio'; scheduleSave(); };
  $('#title').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  $('#resetBtn').onclick = async () => {
    if (!await ask(T('reset_q'), T('reset_t'), T('reset'))) return;
    const r = await fetch(`/api/project/${PID}/reset`, { method: 'POST' }); proj = await r.json(); sel = null; editing = null;
    undoStack = []; redoStack = []; lastSnap = snap(); updateUndo(); renderAll(); toast(T('back_orig'));
  };
  // rail tabs
  $$('#rail button').forEach(b => b.onclick = () => {
    const t = b.dataset.tab; $$('#rail button').forEach(x => x.classList.toggle('on', x === b));
    $$('#panel section').forEach(s => s.classList.toggle('on', s.dataset.tab === t));
    if (t === 'photos') { loadUploads(); docPics(); }
  });
  $('#addPage').onclick = () => {
    stopEditing(); const ref = page(curPage);
    proj.pages.splice(curPage + 1, 0, { id: uid(), src: null, w: ref.w, h: ref.h, bg: null, items: [] });
    renderAll(); commit(); gotoPage(curPage + 1);
  };
  $$('[data-preset]').forEach(b => b.onclick = () => addText(b.dataset.preset));
  $('#uploadBtn').onclick = () => { imgMode = 'add'; $('#imgFile').click(); };
  $('#uploads').onclick = picClick; $('#docpics').onclick = picClick;
  // toolbar: keep the text selection when pressing buttons
  $('#ctx').addEventListener('mousedown', e => { if (e.target.closest('button')) e.preventDefault(); });
  $('#sizeDown').onclick = () => { const it = selItem(); setProp('size', Math.max(4, Math.round((+it.size - 1) * 2) / 2)); };
  $('#sizeUp').onclick = () => { const it = selItem(); setProp('size', Math.min(200, Math.round((+it.size + 1) * 2) / 2)); };
  $('#sizeIn').onchange = e => { const v = parseFloat(e.target.value); if (v > 0) setProp('size', Math.min(200, v)); };
  $('#sizeIn').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  $('#colorBtn').onclick = () => { buildColorPop(); togglePop('#colorPop'); };
  $('#boldBtn').onclick = toggleBold; $('#ulBtn').onclick = toggleUnderline;
  $('#alignBtn').onclick = () => { const o = ['left', 'center', 'right', 'justify']; const it = selItem(); setProp('align', o[(o.indexOf(it.align) + 1) % 4]); };
  $('#lhBtn').onclick = () => togglePop('#lhPop');
  $('#lhRange').oninput = e => { const it = selItem(); it.lh = +e.target.value; $('#lhVal').textContent = it.lh.toFixed(2); refreshItem(it); };
  $('#lhRange').onchange = () => commit();
  $('#caseBtn').onclick = changeCase;
  $('#replaceBtn').onclick = () => { imgMode = 'replace'; $('#imgFile').click(); };
  $('#ratioBtn').onclick = () => { const it = selItem(); const im = elOf(it.id).firstChild; if (!im.naturalWidth) return; it.h = +(it.w * im.naturalHeight / im.naturalWidth).toFixed(2); refreshItem(it); commit(); };
  $('#dupBtn').onclick = duplicateSel; $('#delBtn').onclick = deleteSel;
  $('#fwdBtn').onclick = () => layer(1); $('#backBtn').onclick = () => layer(-1);
  // zoom
  $('#zoomRange').oninput = e => setZoom(+e.target.value);
  $('#zoomIn').onclick = () => setZoom(zoomPct + 10); $('#zoomOut').onclick = () => setZoom(zoomPct - 10);
  $('#zoomFit').onclick = fitZoom; $('#zoomPct').onclick = fitZoom;
  $('#scroller').addEventListener('wheel', e => { if (e.ctrlKey) { e.preventDefault(); setZoom(zoomPct * (e.deltaY < 0 ? 1.1 : 0.9)); } }, { passive: false });
  $('#scroller').addEventListener('scroll', trackPage);
  $('#scroller').addEventListener('pointerdown', e => { if (e.target === $('#scroller') || e.target === $('#pages') || e.target.classList.contains('pagewrap')) { stopEditing(); select(null); closePops(); } });
  document.addEventListener('pointerdown', e => { if (!e.target.closest('.dd') && !e.target.closest('.menu')) closePops(); if (!e.target.closest('.menu')) hideMenu(); });
  // keyboard
  document.addEventListener('keydown', e => {
    const ctrl = e.ctrlKey || e.metaKey; const inField = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
    if (editing) {
      if (e.key === 'Escape') { e.preventDefault(); const id = editing; stopEditing(); select(id); }
      else if (ctrl && e.key.toLowerCase() === 'b') { e.preventDefault(); toggleBold(); }
      else if (ctrl && e.key.toLowerCase() === 'u') { e.preventDefault(); toggleUnderline(); }
      else if (ctrl && e.key.toLowerCase() === 'z') { e.preventDefault(); undo(); }
      return;
    }
    if (inField) return;
    if (ctrl && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); }
    else if (ctrl && e.key.toLowerCase() === 'y') { e.preventDefault(); redo(); }
    else if (ctrl && e.key.toLowerCase() === 'd') { e.preventDefault(); duplicateSel(); }
    else if (ctrl && e.key.toLowerCase() === 'c') { copySel(); }
    else if (ctrl && e.key.toLowerCase() === 'v') { paste(); }
    else if (ctrl && e.key.toLowerCase() === 'b') { e.preventDefault(); toggleBold(); }
    else if (ctrl && e.key.toLowerCase() === 'u') { e.preventDefault(); toggleUnderline(); }
    else if (ctrl && (e.key === '+' || e.key === '=')) { e.preventDefault(); setZoom(zoomPct + 10); }
    else if (ctrl && e.key === '-') { e.preventDefault(); setZoom(zoomPct - 10); }
    else if (ctrl && e.key === '0') { e.preventDefault(); fitZoom(); }
    else if (e.key === 'Delete' || e.key === 'Backspace') { if (sel) { e.preventDefault(); deleteSel(); } }
    else if (e.key === 'Escape') { select(null); closePops(); hideMenu(); }
    else if (e.key === 'Enter' && selItem()?.type === 'text') { e.preventDefault(); startEditing(sel.id); }
    else if (e.key.startsWith('Arrow') && sel) {
      e.preventDefault(); const s = e.shiftKey ? 10 : 1;
      nudge(e.key === 'ArrowLeft' ? -s : e.key === 'ArrowRight' ? s : 0, e.key === 'ArrowUp' ? -s : e.key === 'ArrowDown' ? s : 0);
    }
  });
  window.addEventListener('beforeunload', () => { if (editing) stopEditing(); navigator.sendBeacon && save(); });
  window.addEventListener('resize', () => placeHandles());
}

async function init() {
  const get = u => fetch(u).then(r => { if (r.status === 401) { location.href = '/login'; throw new Error('login'); } if (!r.ok) { location.href = '/designs'; throw new Error('gone'); } return r.json(); });
  const [p, f] = await Promise.all([get('/api/project/' + PID), get('/api/fonts')]);
  proj = p; fonts = f;
  window._origPics = [...new Set(proj.pages.flatMap(pg => pg.items.filter(i => i.type === 'image' && i.src.startsWith('img/')).map(i => i.src)))];
  document.title = proj.name + ' – Crochet PDF Studio'; $('#title').value = proj.name;
  setupFonts(); wire();
  await document.fonts.ready;
  await Promise.all(fonts.map(x => document.fonts.load(`16px "${x.name}"`).catch(() => { })));
  fitZoom(); lastSnap = snap(); updateUndo(); updateCtx();
  $('#loading').classList.add('hide');
  // fonts may finish late: measure again
  setTimeout(() => { measureAll(); placeHandles(); }, 600);
}
init();
