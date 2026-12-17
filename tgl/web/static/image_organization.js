/* IMG-D 虚拟组织与批量操作。网络中断只提示核对，绝不自动重放写请求。 */
(() => {
  const tools = document.querySelector('.image-organization-body');
  async function request(url, options={}) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.message || '操作失败');
    return data;
  }
  function busy(button, task) {
    if (button.disabled) return;
    button.disabled = true;
    task().catch(error => tglToast(error.message + '；请刷新核对，未自动重放。', false))
      .finally(() => { button.disabled = false; });
  }
  function post(url, data) { return request(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)}); }
  function currentFilters(form) {
    const data = new FormData(form), result = {};
    for (const key of new Set(data.keys())) {
      const values = data.getAll(key).map(String).filter(Boolean);
      if (values.length) result[key] = values.length === 1 ? values[0] : values;
    }
    return result;
  }
  if (tools) {
    const target = tools.dataset.target;
    tools.querySelector('.image-collection-create')?.addEventListener('submit', event => {
      event.preventDefault(); const form = event.currentTarget;
      busy(form.querySelector('button'), async () => {
        const data = await post('/api/image_collections', {name:form.elements.name.value, target, kind:'collection'});
        tglToast(data.message); setTimeout(() => location.reload(), 200);
      });
    });
    tools.querySelector('.image-reading-create')?.addEventListener('submit', event => {
      event.preventDefault(); const form = event.currentTarget;
      busy(form.querySelector('button'), async () => {
        const data = await post('/api/image_collections', {name:form.elements.name.value, target:'books', kind:'reading'});
        tglToast(data.message); setTimeout(() => location.reload(), 200);
      });
    });
    tools.querySelector('.image-smart-create')?.addEventListener('submit', event => {
      event.preventDefault(); const form = event.currentTarget;
      const filters = currentFilters(document.getElementById(tools.dataset.filterForm));
      busy(form.querySelector('button'), async () => {
        const data = await post('/api/image_smart_folders', {name:form.elements.name.value, target, filters});
        tglToast(data.message); setTimeout(() => location.reload(), 200);
      });
    });
    tools.querySelectorAll('.image-collection-delete').forEach(button => button.addEventListener('click', () => {
      if (!confirm('只删除这个虚拟组织及其引用，不删除媒体、标签或个人资料。继续？')) return;
      busy(button, async () => {
        const data = await request(`/api/image_collections/${button.dataset.id}`, {method:'DELETE'});
        tglToast(data.message); setTimeout(() => location.reload(), 200);
      });
    }));
    tools.querySelectorAll('.image-collection-rename').forEach(button => button.addEventListener('click', () => {
      const name = prompt('新的虚拟组织名称'); if (!name) return;
      busy(button, async () => { await request(`/api/image_collections/${button.dataset.id}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name})}); location.reload(); });
    }));
    tools.querySelectorAll('.image-smart-delete').forEach(button => button.addEventListener('click', () => {
      if (!confirm('只删除保存的筛选规则，不影响媒体或标签。继续？')) return;
      busy(button, async () => { const data = await request(`/api/image_smart_folders/${button.dataset.id}`, {method:'DELETE'}); tglToast(data.message); setTimeout(() => location.reload(), 200); });
    }));
    document.querySelectorAll('.image-add-collection').forEach(button => button.addEventListener('click', () => {
      const collectionId = tools.querySelector('.image-collection-target').value;
      if (!collectionId) { tools.closest('details').open = true; tglToast('请先在虚拟合集面板选择目标合集。', false); return; }
      busy(button, async () => { const data = await post(`/api/image_collections/${collectionId}/items`, {target:button.dataset.target || target, item_ids:[Number(button.dataset.id)]}); tglToast(`新增 ${data.added} 项，已存在 ${data.existing} 项；未移动文件。`); });
    }));
    document.querySelectorAll('.book-add-reading').forEach(button => button.addEventListener('click', () => {
      const collectionId = tools.querySelector('.image-reading-target').value;
      if (!collectionId) { tools.closest('details').open = true; tglToast('请先选择目标阅读列表。', false); return; }
      busy(button, async () => { const data = await post(`/api/image_collections/${collectionId}/items`, {target:'books', item_ids:[Number(button.dataset.bookId)]}); tglToast(`阅读列表新增 ${data.added} 本，已存在 ${data.existing} 本。`); });
    }));
  }
  document.querySelectorAll('.reading-list-remove').forEach(button => button.addEventListener('click', () => busy(button, async () => {
    const data = await request(`/api/image_collections/${button.dataset.listId}/items`, {method:'DELETE', headers:{'Content-Type':'application/json'}, body:JSON.stringify({target:'books', item_id:Number(button.dataset.bookId)})});
    tglToast(data.message); button.closest('li').remove();
  })));
  document.querySelectorAll('.reading-list-move').forEach(button => button.addEventListener('click', () => busy(button, async () => {
    const data = await post(`/api/image_collections/${button.dataset.listId}/reorder`, {target:'books', item_id:Number(button.dataset.bookId), direction:button.dataset.direction});
    if (data.moved) location.reload(); else tglToast(data.message);
  })));

  const batch = document.getElementById('image-batch-tools');
  if (!batch) return;
  const checks = [...document.querySelectorAll('.image-select')];
  const selected = new Set();
  try { (JSON.parse(localStorage.getItem('tgl-image-selection-v1') || '[]')).forEach(id => selected.add(Number(id))); } catch (_) { /* UI 状态损坏不影响库 */ }
  let lastCheck = null, running = false, failedIds = [], undoId = '';
  const count = document.getElementById('image-selection-count');
  const result = document.getElementById('image-batch-result');
  const all = document.getElementById('image-select-page');
  function saveSelection() { try { localStorage.setItem('tgl-image-selection-v1', JSON.stringify([...selected])); } catch (_) {} }
  function renderSelection() {
    checks.forEach(check => { const id = Number(check.dataset.id); check.checked = selected.has(id); check.closest('.image-card').classList.toggle('image-card-selected', check.checked); });
    const current = checks.filter(check => selected.has(Number(check.dataset.id))).length;
    all.checked = checks.length > 0 && current === checks.length; all.indeterminate = current > 0 && current < checks.length;
    count.textContent = selected.size ? `跨页已选 ${selected.size} 张（当前页 ${current} 张）` : '未选择图片；可用 Shift 选当前页连续区间';
    batch.querySelectorAll('[data-requires-selection]').forEach(button => button.disabled = running || !selected.size);
  }
  checks.forEach(check => check.addEventListener('click', event => {
    event.stopPropagation();
    const id = Number(check.dataset.id);
    if (event.shiftKey && lastCheck) {
      const start = checks.indexOf(lastCheck), end = checks.indexOf(check), state = check.checked;
      // Chromium 会在 click 处理器之后回滚 preventDefault；延到下一拍赋区间状态。
      event.preventDefault();
      setTimeout(() => { checks.slice(Math.min(start,end), Math.max(start,end)+1).forEach(item => { const itemId=Number(item.dataset.id); if(state)selected.add(itemId);else selected.delete(itemId); }); lastCheck=check;saveSelection();renderSelection(); }, 0);
      return;
    }
    if (check.checked) selected.add(id); else selected.delete(id);
    lastCheck = check; saveSelection(); renderSelection();
  }));
  all.addEventListener('change', () => { checks.forEach(check => { const id=Number(check.dataset.id); if(all.checked)selected.add(id);else selected.delete(id); }); saveSelection();renderSelection(); });
  document.getElementById('image-selection-clear').addEventListener('click', () => { selected.clear();saveSelection();renderSelection(); });
  function renderResult(data) {
    result.textContent = '';
    const summary = document.createElement('strong'); summary.textContent = data.message; result.appendChild(summary);
    const details = document.createElement('details'); details.open = true;
    const title = document.createElement('summary'); title.textContent = '逐项结果（成功项不会因个别失败回滚）'; details.appendChild(title);
    const list = document.createElement('ul');
    data.results.forEach(item => { const row=document.createElement('li');row.textContent=`图片 #${item.id}：${item.ok ? '成功' : item.message}`;row.className=item.ok?'batch-success':'batch-failure';list.appendChild(row); });
    details.appendChild(list); result.appendChild(details);
  }
  const form = document.getElementById('image-batch-form');
  form.addEventListener('submit', event => {
    event.preventDefault(); if (running || !selected.size) return;
    const operation = form.elements.operation.value;
    const value = operation === 'rating' ? Number(form.elements.rating.value) : operation.startsWith('tags_') ? form.elements.tags.value.split(/[,，]/).map(v=>v.trim()).filter(Boolean) : operation === 'favorite_on';
    const ids = [...selected]; running = true; failedIds = []; undoId = '';
    const button = form.querySelector('button[type=submit]');button.disabled=true;button.textContent='正在逐项写入…';
    const requestId = self.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
    result.textContent = `正在处理 ${ids.length} 张，请稍候；刷新后请核对，不会自动重放。`;
    post('/api/image_batch', {image_ids:ids, operation:operation.startsWith('favorite')?'favorite':operation, value, request_id:requestId}).then(data => {
      failedIds = data.failed_ids; undoId = data.batch_id; renderResult(data);
      document.getElementById('image-batch-undo').hidden = !data.can_undo;
      selected.clear(); failedIds.forEach(id=>selected.add(id));saveSelection();renderSelection();
    }).catch(error => { result.textContent=error.message+'；已提交项请刷新核对，未自动重放。'; }).finally(() => { running=false;button.disabled=false;button.textContent='执行批量操作';renderSelection(); });
  });
  document.getElementById('image-batch-retry').addEventListener('click', () => {
    if (!failedIds.length) return;
    selected.clear();failedIds.forEach(id=>selected.add(id));saveSelection();renderSelection();
    document.getElementById('image-wall').scrollIntoView({block:'start'});tglToast('已保留失败项，可核对后重新点击执行。');
  });
  document.getElementById('image-batch-undo').addEventListener('click', event => {
    const button=event.currentTarget;if(!undoId)return;
    busy(button, async()=>{const data=await post(`/api/image_batch/${encodeURIComponent(undoId)}/undo`,{});tglToast(data.message);renderResult(data);button.hidden=true;});
  });
  renderSelection();
})();
