const cfg = JSON.parse(document.getElementById('pdf-reader-config').textContent);
const root = document.getElementById('pdf-reader');
const viewport = document.getElementById('pdf-viewport');
const pages = document.getElementById('pdf-pages');
const runtime = document.getElementById('pdf-runtime');
const pageInput = document.getElementById('pdf-page');
const fileUrl = `/pdf/${cfg.id}/file?size=${encodeURIComponent(cfg.source.size_bytes)}&mtime=${encodeURIComponent(cfg.source.file_mtime)}`;
const MAX_CANVAS_PIXELS = 16_000_000;
const MAX_CACHE_PIXELS = 32_000_000;
const MAX_CANVAS_SIDE = 8192;
let pdfjs;
try {
  pdfjs = await import(new URL('./pdfjs/build/pdf.mjs', import.meta.url));
  pdfjs.GlobalWorkerOptions.workerSrc = new URL('./pdfjs/build/pdf.worker.mjs', import.meta.url).href;
} catch (error) { fail(`本地 PDF.js 加载失败：${error.message}`); }

let doc = null, loadTask = null, transport = null, total = cfg.page_count || 0;
let current = Math.max(1, cfg.current_page || 1), zoom = 1, generation = 0;
let mode = cfg.settings.reader_mode, fit = cfg.settings.fit_mode, rotation = cfg.settings.reader_rotation;
let networkBytes = 0, networkMode = 'range', saveTimer = 0, saveSeq = 0, scrollTimer = 0, textSeq = 0;
let outlineLoaded = false;
const renderTasks = new Map(), cache = new Map();
const $ = id => document.getElementById(id);
const clamp = value => Math.max(1, Math.min(total, value));
const isCurrent = token => token === generation && !!doc;
const options = () => ({cMapUrl: new URL('./pdfjs/web/cmaps/', import.meta.url).href,
  cMapPacked: true, standardFontDataUrl: new URL('./pdfjs/web/standard_fonts/', import.meta.url).href,
  disableAutoFetch: true, disableStream: true, isEvalSupported: false});

function state(name, text) {
  root.dataset.pdfState = name;
  root.dataset.networkMode = networkMode;
  root.dataset.networkBytes = String(networkBytes);
  runtime.textContent = text;
}
function fail(message) {
  root.dataset.pdfState = 'error';
  if (runtime) runtime.textContent = `${message} 可刷新重试，或使用“系统浏览器打开”。`;
  document.querySelectorAll('.pdf-controls button,.pdf-controls select,.pdf-controls input').forEach(el => { if (el.id !== 'pdf-open-external') el.disabled = true; });
}
function setStatus(text) { $('pdf-save-state').textContent = text; }
function enableControls() { document.querySelectorAll('.pdf-controls button,.pdf-controls select,.pdf-controls input').forEach(el => { el.disabled = false; }); }
function updatePager() {
  pageInput.value = current; pageInput.max = total; $('pdf-total').textContent = `/ ${total || '?'}`;
  $('pdf-prev').disabled = current <= 1; $('pdf-next').disabled = current >= total;
}
async function post(path, body) {
  const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({...body, source: cfg.source})});
  const data = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.message || `请求失败 ${response.status}`);
  return data;
}
function save(extra = {}) {
  clearTimeout(saveTimer);
  if (!total || root.dataset.pdfState !== 'ready') return;
  const seq = ++saveSeq;
  setStatus('正在保存进度…');
  post(`/api/book_progress/${cfg.id}`, {page: current, settings: {reader_mode: mode, fit_mode: fit, reader_rotation: rotation}, ...extra})
    .then(() => { if (seq === saveSeq) setStatus(`第 ${current} / ${total} 页 · 已保存`); })
    .catch(error => { if (seq === saveSeq) { setStatus('进度未确认，请刷新核对'); tglToast(`${error.message}；未自动重放。`, false); } });
}
function scheduleSave() { clearTimeout(saveTimer); saveTimer = setTimeout(() => save(), 240); }
function timeoutError(message) { const error = new Error(message); error.name = 'TimeoutError'; return error; }
async function deadline(promise, ms, message) {
  let timer;
  try { return await Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(timeoutError(message)), ms); })]); }
  finally { clearTimeout(timer); }
}

class LocalRangeTransport extends pdfjs.PDFDataRangeTransport {
  constructor(length) { super(length, null); this.controllers = new Set(); this.aborted = false; }
  requestDataRange(begin, end) {
    if (this.aborted) return;
    const controller = new AbortController(); this.controllers.add(controller);
    const timer = setTimeout(() => controller.abort(), cfg.range_timeout_ms);
    fetch(fileUrl, {headers: {Range: `bytes=${begin}-${end - 1}`}, signal: controller.signal})
      .then(async response => {
        if (response.status === 200) { await response.body?.cancel(); const e = new Error('服务器未返回 206，转为显式整文件回退'); e.fullFileFallback = true; throw e; }
        if (response.status !== 206) throw new Error(`Range 请求失败 HTTP ${response.status}`);
        const contentRange = response.headers.get('Content-Range') || '';
        const match = /^bytes\s+(\d+)-(\d+)\/(\d+)$/.exec(contentRange);
        if (!match || Number(match[1]) !== begin || Number(match[3]) !== this.length) throw new Error('Range Content-Range 与登记来源不一致');
        const buffer = await response.arrayBuffer();
        if (buffer.byteLength !== end - begin) throw new Error('Range 返回长度不完整');
        networkBytes += buffer.byteLength;
        if (this.aborted) return;
        this.onDataRange(begin, new Uint8Array(buffer));
      }).catch(error => {
        if (controller.signal.aborted) error = timeoutError(`Range 请求超过 ${cfg.range_timeout_ms / 1000} 秒`);
        // PDF.js 6.5 的 RangeTransport 没有 onDataRangeError；
        // 由所属 loadingTask 显式终止，统一进入一次可见的整文件回退。
        if (!this.aborted) this.onFailure?.(error);
      }).finally(() => { clearTimeout(timer); this.controllers.delete(controller); });
  }
  abort() { this.aborted = true; this.controllers.forEach(controller => controller.abort()); this.controllers.clear(); }
}
async function rangeDocument() {
  transport = new LocalRangeTransport(cfg.source.size_bytes);
  loadTask = pdfjs.getDocument({...options(), range: transport, length: cfg.source.size_bytes, rangeChunkSize: 1024 * 1024});
  let rejectTransport;
  const transportFailure = new Promise((_, reject) => { rejectTransport = reject; });
  transport.onFailure = error => { rejectTransport(error); loadTask?.destroy().catch(() => {}); };
  return deadline(Promise.race([loadTask.promise, transportFailure]), cfg.parse_timeout_ms, `PDF Range 解析超过 ${cfg.parse_timeout_ms / 1000} 秒`);
}
async function fullDocument() {
  networkMode = 'full';
  state('loading', 'Range 未成功，正在显式整文件回退；仅限 384MiB 以内文件…');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), cfg.full_timeout_ms);
  let bytes;
  try {
    const response = await fetch(fileUrl, {signal: controller.signal});
    if (!response.ok) throw new Error(`整文件请求失败 HTTP ${response.status}`);
    bytes = new Uint8Array(await response.arrayBuffer());
  } catch (error) {
    if (controller.signal.aborted) throw timeoutError(`整文件下载超过 ${cfg.full_timeout_ms / 1000} 秒`);
    throw error;
  } finally { clearTimeout(timer); }
  if (bytes.byteLength !== cfg.source.size_bytes) throw new Error('整文件长度与登记来源不一致，请重新扫描');
  if (bytes.byteLength > cfg.max_bytes) throw new Error('整文件超过 384MiB 内存边界，已停止内部读取');
  networkBytes += bytes.byteLength;
  loadTask = pdfjs.getDocument({...options(), data: bytes});
  return deadline(loadTask.promise, cfg.full_timeout_ms, `整文件解析超过 ${cfg.full_timeout_ms / 1000} 秒`);
}
async function openPdf() {
  if (!pdfjs) return;
  if (cfg.source.size_bytes > cfg.max_bytes) {
    state('external', `文件 ${(cfg.source.size_bytes / 1048576).toFixed(1)}MiB 超过 384MiB 内部上限；不启动 PDF.js，不下载整文件。请使用系统 Chrome/Edge。`);
    setStatus('大文件 · 仅系统浏览器打开'); return;
  }
  state('loading', '正在通过本地 Range 请求读取 PDF；尚未整文件下载…');
  try { doc = await rangeDocument(); }
  catch (rangeError) {
    await loadTask?.destroy().catch(() => {}); doc = null;
    try { doc = await fullDocument(); }
    catch (fullError) {
      await loadTask?.destroy().catch(() => {});
      const message = fullError.message || rangeError.message;
      fail(`PDF 打开失败：${message}`);
      post(`/api/pdf_error/${cfg.id}`, {message: message.slice(0, 400)}).catch(() => {});
      return;
    }
  }
  total = doc.numPages;
  if (total > cfg.max_pages || total > 200000) {
    state('external', `共 ${total} 页，超过内部阅读 ${cfg.max_pages} 页边界；请使用系统 Chrome/Edge。`);
    setStatus('超大页数 · 仅系统浏览器打开');
    await doc.destroy(); doc = null; return;
  }
  await post(`/api/pdf_metadata/${cfg.id}`, {page_count: total});
  current = clamp(current); enableControls(); updatePager();
  root.dataset.pdfState = 'ready';
  state('ready', `${networkMode === 'range' ? 'Range 按需读取' : '整文件回退（已显式标记）'} · 已传输 ${(networkBytes / 1048576).toFixed(2)}MiB`);
  await renderLayout();
  if (!cache.has(1)) await makeCover();
}
async function makeCover() {
  const token = generation;
  try {
    const page = await doc.getPage(1);
    if (!isCurrent(token)) return;
    const base = page.getViewport({scale: 1});
    const scale = Math.min(600 / base.width, 850 / base.height, 1);
    const view = page.getViewport({scale});
    const canvas = document.createElement('canvas'); canvas.width = Math.ceil(view.width); canvas.height = Math.ceil(view.height);
    await page.render({canvasContext: canvas.getContext('2d', {alpha: false}), viewport: view}).promise;
    if (!isCurrent(token)) { canvas.width = canvas.height = 1; return; }
    await post(`/api/pdf_cover/${cfg.id}`, {jpeg: canvas.toDataURL('image/jpeg', .82)});
    canvas.width = canvas.height = 1;
  } catch (_) { /* 封面失败不影响当前阅读，也不反复自动重试。 */ }
}
function clearCache() {
  cache.forEach(item => { item.canvas.width = 1; item.canvas.height = 1; }); cache.clear();
}
function trimCache() {
  const entries = [...cache.entries()].sort((a, b) => b[1].used - a[1].used);
  let pixels = 0;
  for (const [number, item] of entries) {
    pixels += item.pixels;
    if ((pixels > MAX_CACHE_PIXELS || cache.size > 3) && number !== current) {
      item.canvas.width = item.canvas.height = 1; cache.delete(number);
    }
  }
  root.dataset.canvasCount = String(cache.size);
  root.dataset.canvasPixels = String([...cache.values()].reduce((sum, item) => sum + item.pixels, 0));
}
function cancelRender() {
  generation++;
  renderTasks.forEach(task => { try { task.cancel(); } catch (_) {} }); renderTasks.clear();
  clearCache(); textSeq++;
}
function slotFor(number) {
  const figure = document.createElement('figure'); figure.className = 'reader-page pdf-page-slot'; figure.dataset.page = number;
  const body = document.createElement('div'); body.className = 'pdf-canvas-slot'; body.setAttribute('aria-label', `第 ${number} 页`);
  const caption = document.createElement('figcaption'); caption.textContent = `第 ${number} 页`;
  figure.append(body, caption); return {figure, body};
}
async function renderSlot(number, body, token) {
  if (!isCurrent(token) || cache.has(number)) return;
  const page = await doc.getPage(number);
  if (!isCurrent(token)) return;
  const natural = page.getViewport({scale: 1, rotation: (page.rotate + rotation) % 360});
  const desiredFit = fit === 'width' ? (viewport.clientWidth - 30) / natural.width : Math.min((viewport.clientWidth - 30) / natural.width, (viewport.clientHeight - 35) / natural.height);
  const desired = Math.max(.05, desiredFit * zoom);
  const limited = Math.min(desired, Math.sqrt(MAX_CANVAS_PIXELS / (natural.width * natural.height)), MAX_CANVAS_SIDE / natural.width, MAX_CANVAS_SIDE / natural.height);
  const view = page.getViewport({scale: limited, rotation: (page.rotate + rotation) % 360});
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.floor(view.width)); canvas.height = Math.max(1, Math.floor(view.height));
  canvas.style.width = `${view.width}px`; canvas.style.height = `${view.height}px`; canvas.setAttribute('aria-label', `PDF 第 ${number} 页`);
  body.replaceChildren(canvas);
  const task = page.render({canvasContext: canvas.getContext('2d', {alpha: false}), viewport: view});
  renderTasks.set(number, task);
  try {
    await task.promise;
    if (!isCurrent(token)) { canvas.width = canvas.height = 1; return; }
    cache.set(number, {canvas, pixels: canvas.width * canvas.height, used: Date.now()}); trimCache();
    if (number === current) {
      state('ready', `${networkMode === 'range' ? 'Range 按需读取' : '整文件回退（已显式标记）'} · 已传输 ${(networkBytes / 1048576).toFixed(2)}MiB · Canvas ${canvas.width}×${canvas.height}`);
      if (limited < desired) tglToast('当前页已按 1600 万像素 / 8192 像素边长上限降采样，避免无限占用内存。');
      setStatus(`第 ${current} / ${total} 页 · ${Math.round(zoom * 100)}%`);
    }
  } catch (error) {
    if (error.name !== 'RenderingCancelledException' && isCurrent(token)) body.textContent = `第 ${number} 页渲染失败：${error.message}。可重试或使用系统浏览器。`;
  } finally { renderTasks.delete(number); }
}
async function renderLayout() {
  if (!doc) return;
  cancelRender(); const token = generation;
  const numbers = mode === 'continuous' ? [current - 1, current, current + 1].filter(n => n >= 1 && n <= total) : [current];
  pages.textContent = ''; pages.className = `reader-pages pdf-pages mode-${mode} fit-${fit}`;
  const bodies = new Map();
  numbers.forEach(number => { const slot = slotFor(number); bodies.set(number, slot.body); pages.appendChild(slot.figure); });
  updatePager(); viewport.scrollTop = 0;
  await renderSlot(current, bodies.get(current), token);
  for (const number of numbers) if (number !== current) await renderSlot(number, bodies.get(number), token);
  if (!$('pdf-text').hidden) loadText();
}
function go(number) {
  if (!doc) return;
  const next = clamp(Number(number));
  if (!Number.isInteger(next)) { pageInput.value = current; return; }
  current = next; renderLayout().then(scheduleSave);
}
function redraw() { if (doc) { clearCache(); renderLayout(); save(); } }
function closeDrawers() { $('pdf-outline').hidden = $('pdf-text').hidden = $('pdf-drawer-scrim').hidden = true; $('pdf-outline-toggle').setAttribute('aria-expanded', 'false'); $('pdf-text-toggle').setAttribute('aria-expanded', 'false'); }
function toggleDrawer(id, trigger) {
  const target = $(id), show = target.hidden; closeDrawers();
  target.hidden = !show; $('pdf-drawer-scrim').hidden = !show; trigger.setAttribute('aria-expanded', String(show));
  if (show && id === 'pdf-text') loadText();
  if (show && id === 'pdf-outline' && !outlineLoaded) loadOutline();
}
async function loadText() {
  if (!doc) return;
  const seq = ++textSeq, number = current; $('pdf-text-content').textContent = `正在提取第 ${number} 页文本…`;
  try {
    const page = await doc.getPage(number), content = await page.getTextContent();
    if (seq !== textSeq) return;
    const text = content.items.map(item => item.str).join(' ');
    $('pdf-text-content').textContent = `第 ${number} 页\n\n${text ? text.slice(0, 120000) : '本页未提取到文本；扫描图片型 PDF 不等同于可复制文字。'}`;
  } catch (error) { if (seq === textSeq) $('pdf-text-content').textContent = `文本提取失败：${error.message}`; }
}
async function loadOutline() {
  const list = $('pdf-outline-list'); list.textContent = '正在读取目录…';
  try {
    const outline = await doc.getOutline(); list.textContent = '';
    if (!outline?.length) { list.textContent = '此 PDF 没有可用目录。'; outlineLoaded = true; return; }
    let count = 0, truncated = false;
    const walk = async (items, depth) => {
      for (const item of items) {
        if (count >= 500) { truncated = true; return; }
        count++;
        const button = document.createElement('button'); button.className = 'pdf-outline-item'; button.style.paddingLeft = `${12 + depth * 16}px`; button.textContent = item.title || `目录项 ${count}`;
        button.addEventListener('click', async () => {
          try { const dest = typeof item.dest === 'string' ? await doc.getDestination(item.dest) : item.dest; if (dest?.[0]) { go(await doc.getPageIndex(dest[0]) + 1); closeDrawers(); } }
          catch (_) { tglToast('此目录项目标不可用。', false); }
        });
        list.appendChild(button);
        if (item.items?.length && depth < 8) await walk(item.items, depth + 1);
      }
    };
    await walk(outline, 0); if (truncated) { const p = document.createElement('p'); p.textContent = '目录较多，仅显示前 500 项。'; list.appendChild(p); }
    outlineLoaded = true;
  } catch (error) { list.textContent = `目录读取失败：${error.message}`; }
}
$('pdf-prev').addEventListener('click', () => go(current - 1));
$('pdf-next').addEventListener('click', () => go(current + 1));
$('pdf-jump').addEventListener('submit', event => { event.preventDefault(); const number = Number(pageInput.value); if (!Number.isInteger(number) || number < 1 || number > total) { tglToast(`请输入 1–${total} 的整数页码。`, false); pageInput.value = current; return; } go(number); });
$('pdf-mode').addEventListener('change', event => { mode = event.target.value; redraw(); });
$('pdf-fit').addEventListener('change', event => { fit = event.target.value; zoom = 1; $('pdf-zoom-label').textContent = '100%'; redraw(); });
$('pdf-rotate').addEventListener('click', () => { rotation = (rotation + 90) % 360; redraw(); });
$('pdf-zoom-in').addEventListener('click', () => { zoom = Math.min(3, Math.round((zoom + .1) * 10) / 10); $('pdf-zoom-label').textContent = `${Math.round(zoom * 100)}%`; redraw(); });
$('pdf-zoom-out').addEventListener('click', () => { zoom = Math.max(.5, Math.round((zoom - .1) * 10) / 10); $('pdf-zoom-label').textContent = `${Math.round(zoom * 100)}%`; redraw(); });
$('pdf-outline-toggle').addEventListener('click', event => toggleDrawer('pdf-outline', event.currentTarget));
$('pdf-text-toggle').addEventListener('click', event => toggleDrawer('pdf-text', event.currentTarget));
document.querySelectorAll('[data-close-drawer],#pdf-drawer-scrim').forEach(el => el.addEventListener('click', closeDrawers));
$('pdf-open-external').addEventListener('click', async event => { const button = event.currentTarget; button.disabled = true; button.textContent = '正在调用系统浏览器…'; try { const data = await post(`/api/pdf_open_external/${cfg.id}`, {}); tglToast(data.message); } catch (error) { tglToast(error.message, false); } finally { button.disabled = false; button.textContent = '系统浏览器打开'; } });
viewport.addEventListener('scroll', () => { if (mode !== 'continuous' || !doc) return; clearTimeout(scrollTimer); scrollTimer = setTimeout(() => { const slots = [...pages.querySelectorAll('.pdf-page-slot')]; if (!slots.length) return; const target = viewport.getBoundingClientRect().top + viewport.clientHeight / 2; const nearest = slots.reduce((a, b) => Math.abs(b.getBoundingClientRect().top + b.clientHeight / 2 - target) < Math.abs(a.getBoundingClientRect().top + a.clientHeight / 2 - target) ? b : a); const number = Number(nearest.dataset.page); if (number !== current) { current = number; updatePager(); scheduleSave(); if (!$('pdf-text').hidden) loadText(); } }, 180); }, {passive: true});
document.addEventListener('keydown', event => { if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName) || document.activeElement?.isContentEditable) return; if (event.key === 'Escape') { if (!$('pdf-outline').hidden || !$('pdf-text').hidden) closeDrawers(); else location.href = document.querySelector('a[aria-label="返回书架"]').href; } else if (event.key === 'ArrowLeft') { event.preventDefault(); go(current - 1); } else if (event.key === 'ArrowRight') { event.preventDefault(); go(current + 1); } else if (event.key === '+' || event.key === '=') { event.preventDefault(); $('pdf-zoom-in').click(); } else if (event.key === '-') { event.preventDefault(); $('pdf-zoom-out').click(); } });
let resizeTimer; window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (doc) renderLayout(); }, 220); });
window.addEventListener('pagehide', () => { cancelRender(); transport?.abort(); loadTask?.destroy().catch(() => {}); clearTimeout(saveTimer); if (doc && navigator.sendBeacon) navigator.sendBeacon(`/api/book_progress/${cfg.id}`, new Blob([JSON.stringify({page: current, source: cfg.source, settings: {reader_mode: mode, fit_mode: fit, reader_rotation: rotation}})], {type: 'application/json'})); });
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
openPdf().catch(error => fail(`PDF 初始化失败：${error.message}`));
