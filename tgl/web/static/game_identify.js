/* 无番号候选识别：搜索不写库，用户逐条确认后才调用原平台绑定 API。 */
(() => {
  const form = document.getElementById('game-identify-form');
  if (!form) return;
  const gid = window.tglGameId;
  const searchButton = document.getElementById('identify-search');
  const status = document.getElementById('identify-status');
  const results = document.getElementById('identify-results');
  const errors = document.getElementById('identify-errors');

  function post(url, body) {
    return fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                       body: JSON.stringify(body)})
      .then(async response => ({httpOk: response.ok, data: await response.json()}));
  }
  function text(tag, value, className) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    element.textContent = value;
    return element;
  }

  async function bindCandidate(candidate, button) {
    button.disabled = true;
    button.textContent = '绑定中…';
    status.textContent = `正在抓取并确认 ${candidate.platform} 资料，请勿重复提交。`;
    let url, body;
    if (candidate.platform === 'vndb') {
      url = `/api/vndb_bind/${gid}`; body = {meta: candidate.meta};
    } else if (candidate.platform === 'steam') {
      url = `/api/steam_fetch/${gid}`; body = {appid: candidate.appid};
    } else {
      url = `/api/fetch/${gid}`; body = {code: candidate.code};
    }
    try {
      const {httpOk, data} = await post(url, body);
      if (!httpOk || !data.ok) throw new Error(data.message || '绑定失败');
      status.textContent = `已绑定 ${candidate.platform}，正在刷新详情…`;
      setTimeout(() => location.reload(), 700);
    } catch (error) {
      button.disabled = false;
      button.textContent = '确认绑定';
      status.textContent = `${candidate.platform} 绑定失败：${error.message}；可修改条件重试，未确认其他候选。`;
    }
  }

  function render(data) {
    results.replaceChildren();
    errors.replaceChildren();
    Object.entries(data.errors || {}).forEach(([platform, message]) => {
      errors.appendChild(text('p', `${platform}：${message}`, 'hint warn-hint'));
    });
    if (!data.results.length) {
      results.appendChild(text('p', '没有找到候选。请缩短标题、核对社团，或使用下方平台手动输入。', 'hint'));
      return;
    }
    data.results.forEach((candidate, index) => {
      const card = document.createElement('article');
      card.className = 'identify-card';
      card.dataset.platform = candidate.platform;
      card.dataset.index = String(index);
      const head = document.createElement('div');
      head.className = 'identify-card-head';
      head.appendChild(text('strong', candidate.platform.toUpperCase(), 'identify-platform'));
      head.appendChild(text('span', `${Math.round((candidate.confidence || 0) * 100)}%`, 'identify-confidence'));
      card.appendChild(head);
      card.appendChild(text('h4', candidate.title || '标题未知'));
      const developers = (candidate.developers || []).filter(Boolean);
      card.appendChild(text('p', developers.length ? `社团 / 开发商：${developers.join('、')}` : '社团 / 开发商：候选页未提供', 'hint'));
      card.appendChild(text('p', candidate.match_reason || '请人工核对', 'hint'));
      const actions = document.createElement('div');
      actions.className = 'identify-card-actions';
      if (candidate.url) {
        const link = text('a', '查看来源', 'mini');
        link.href = candidate.url; link.target = '_blank'; link.rel = 'noopener';
        actions.appendChild(link);
      }
      const button = text('button', '确认绑定', 'b-green identify-bind');
      button.type = 'button';
      button.addEventListener('click', () => bindCandidate(candidate, button));
      actions.appendChild(button);
      card.appendChild(actions);
      results.appendChild(card);
    });
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const title = document.getElementById('identify-title').value.trim();
    const circle = document.getElementById('identify-circle').value.trim();
    if (!title) return;
    searchButton.disabled = true;
    status.textContent = '正在并行搜索 DLsite、Steam、VNDB；只生成候选，不写库…';
    results.replaceChildren(); errors.replaceChildren();
    try {
      const {httpOk, data} = await post(`/api/game_identify/${gid}`, {title, circle});
      if (!httpOk || !data.ok) throw new Error(data.message || '搜索失败');
      status.textContent = data.message;
      render(data);
    } catch (error) {
      status.textContent = `搜索失败：${error.message}；请检查网络或改用平台手动输入。`;
    } finally {
      searchButton.disabled = false;
    }
  });
})();
