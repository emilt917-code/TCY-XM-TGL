/* 筛选键盘与 UI 记忆；服务端和 URL 仍是业务真相，不保存任务或写请求。 */
(() => {
  function formEntries(form) {
    const data = new FormData(form);
    const entries = [];
    for (const [key, value] of data.entries()) {
      if (key === 'page' || typeof value !== 'string' || !value) continue;
      entries.push([key, value]);
    }
    return entries;
  }
  window.tglFilterForm = function ({formId, memoryKey = ''}) {
    const form = document.getElementById(formId);
    if (!form) return;
    const allowed = new Set([...form.elements].map(element => element.name).filter(Boolean));
    ['folder', 'recursive', 'collection', 'kind', 'reading_list'].forEach(key => allowed.add(key));
    const read = () => {
      if (!memoryKey) return [];
      try {
        const value = JSON.parse(localStorage.getItem(memoryKey) || '[]');
        if (!Array.isArray(value)) return [];
        return value.filter(item => Array.isArray(item) && item.length === 2 && allowed.has(item[0]) && typeof item[1] === 'string' && item[1]);
      } catch (_) { return []; }
    };
    const write = entries => {
      if (!memoryKey) return;
      try {
        const valid = entries.filter(([key, value]) => allowed.has(key) && value && key !== 'page');
        if (valid.length) localStorage.setItem(memoryKey, JSON.stringify(valid));
        else localStorage.removeItem(memoryKey);
      } catch (_) {}
    };
    // 裸入口才恢复；任何显式查询参数都优先，目录/类型链接不会被旧记忆覆盖。
    if (memoryKey && !location.search) {
      const saved = read();
      if (saved.length) {
        const params = new URLSearchParams();
        saved.forEach(([key, value]) => params.append(key, value));
        location.replace(`${location.pathname}?${params.toString()}`);
        return;
      }
    }
    // 目录、类型、合集和分页链接保留的显式条件也成为最近 UI 现场；页码不存。
    if (memoryKey && location.search) {
      const current = new URLSearchParams(location.search);
      current.delete('page');
      write([...current.entries()]);
    }
    form.addEventListener('submit', () => write(formEntries(form)));
    form.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      const target = event.target;
      if (!target.matches('select, input') || target.matches('button, input[type=button], input[type=submit]')) return;
      // 文本输入原生 Enter 也提交；统一 requestSubmit 保留 submit 事件和记忆。
      event.preventDefault();
      form.requestSubmit();
    });
    document.querySelectorAll('[data-filter-clear]').forEach(link => link.addEventListener('click', () => {
      if (memoryKey) { try { localStorage.removeItem(memoryKey); } catch (_) {} }
    }, {capture:true}));
  };
})();
