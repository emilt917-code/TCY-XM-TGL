/* 图片墙/详情共用右键操作；文本一律 textContent，Ctrl+右键保留浏览器原菜单。 */
(() => {
  function notify(text, ok = true) {
    if (window.tglToast) window.tglToast(text, ok);
  }
  async function post(url) {
    const response = await fetch(url, {method:'POST'});
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.message || `操作失败（HTTP ${response.status}）`);
    return data;
  }
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const input = document.createElement('textarea');
    input.value = text; input.style.position = 'fixed'; input.style.opacity = '0';
    document.body.appendChild(input); input.select();
    const ok = document.execCommand('copy'); input.remove();
    if (!ok) throw new Error('浏览器未允许复制，请在新页签原图中复制地址');
  }
  window.tglImageContextMenu = function ({detailId}) {
    const menu = document.createElement('div');
    menu.className = 'image-context-menu'; menu.hidden = true;
    menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', '图片操作');
    document.body.appendChild(menu);
    let current = null;
    const actions = [
      {id:'detail', label:'查看图片详情', show:target => !detailId && target.detailUrl},
      {id:'original', label:'新页签打开原图'},
      {id:'folder', label:'打开所在目录'},
      {id:'wallpaper', label:'设为桌面背景（GIF 使用首帧）'},
      {id:'copy', label:'复制图片路径'}
    ];
    actions.forEach(action => {
      const button = document.createElement('button');
      button.type = 'button'; button.dataset.action = action.id;
      button.textContent = action.label; button.setAttribute('role', 'menuitem');
      menu.appendChild(button);
    });
    function close() { menu.hidden = true; current = null; }
    function open(event, target) {
      current = target;
      menu.querySelectorAll('[data-action]').forEach(button => {
        const action = actions.find(item => item.id === button.dataset.action);
        button.hidden = action.show ? !action.show(target) : false;
      });
      menu.hidden = false;
      const left = Math.min(event.clientX, window.innerWidth - menu.offsetWidth - 8);
      const top = Math.min(event.clientY, window.innerHeight - menu.offsetHeight - 8);
      menu.style.left = `${Math.max(8, left)}px`; menu.style.top = `${Math.max(8, top)}px`;
      menu.querySelector('button:not([hidden])')?.focus({preventScroll:true});
    }
    document.addEventListener('contextmenu', event => {
      if (event.ctrlKey || event.metaKey) return;
      const card = event.target.closest?.('.image-card');
      const detail = event.target.closest?.('.image-original-button, .image-lightbox-stage');
      if (detailId && detail) {
        event.preventDefault();
        open(event, {id:detailId, detailUrl:location.href, path:document.getElementById('image-original').dataset.path});
      } else if (!detailId && card) {
        event.preventDefault();
        open(event, {id:Number(card.dataset.id), detailUrl:card.querySelector('.image-card-link').href, path:card.dataset.path});
      } else close();
    });
    document.addEventListener('click', event => { if (!menu.contains(event.target)) close(); });
    document.addEventListener('scroll', close, {passive:true});
    window.addEventListener('resize', close);
    document.addEventListener('keydown', event => {
      if (menu.hidden) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); close(); }
    }, true);
    menu.addEventListener('click', async event => {
      const button = event.target.closest('[data-action]');
      if (!button || !current || button.disabled) return;
      const target = current, action = button.dataset.action;
      try {
        if (action === 'detail') { location.href = target.detailUrl; return; }
        if (action === 'original') { window.open(`/image/${target.id}/file`, '_blank', 'noopener'); close(); return; }
        if (action === 'copy') {
          await copyText(target.path); close(); notify('已复制图片完整路径'); return;
        }
        button.disabled = true; button.textContent = action === 'wallpaper' ? '正在设置桌面…' : '正在打开目录…';
        const data = await post(action === 'wallpaper' ? `/api/image_wallpaper/${target.id}` : `/api/image_open_folder/${target.id}`);
        close(); notify(data.message || '操作完成');
      } catch (error) { close(); notify(error.message + '；请核对当前图片状态。', false); }
      finally {
        const original = actions.find(item => item.id === action);
        button.disabled = false; button.textContent = original.label;
      }
    });
  };
})();
