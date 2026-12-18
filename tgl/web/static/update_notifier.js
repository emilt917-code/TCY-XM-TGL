/* 启动时只读检查 GitHub Release；离线静默失败，不自动下载或覆盖。 */
(() => {
  const dialog = document.getElementById('update-available-dialog');
  if (!dialog) return;
  const version = document.getElementById('update-available-version');
  const notes = document.getElementById('update-release-notes');
  const download = document.getElementById('update-download-link');

  function showUpdate(data) {
    if (!data || !data.ok || !data.has_update) return false;
    version.textContent = `${data.latest}（当前 ${data.current}）`;
    notes.textContent = data.release_notes || '该 Release 未填写内容概要，请打开发布页查看。';
    download.href = data.url;
    if (!dialog.open) dialog.showModal();
    return true;
  }
  window.tglShowUpdate = showUpdate;

  // 原生 dialog 点击遮罩（内容盒之外）关闭；Esc 由浏览器原生处理。
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });

  const startupId = document.body.dataset.updateStartup || '';
  const key = `tgl-update-startup-checked:${startupId}`;
  let alreadyChecked = false;
  try {
    alreadyChecked = sessionStorage.getItem(key) === '1';
    if (!alreadyChecked) sessionStorage.setItem(key, '1');
  } catch (_) {
    if (window.__tglUpdateStartupChecked === startupId) alreadyChecked = true;
    window.__tglUpdateStartupChecked = startupId;
  }
  if (!startupId || alreadyChecked) return;

  // 不在服务端启动阶段阻塞首屏；浏览器显示页面后再异步检查。
  fetch('/api/check_update?source=startup', {headers: {'Accept': 'application/json'}})
    .then(response => response.json())
    .then(data => { if (data.ok) showUpdate(data); })
    .catch(() => { /* fail-open：网络失败不弹错误、不影响正常浏览 */ });
})();
