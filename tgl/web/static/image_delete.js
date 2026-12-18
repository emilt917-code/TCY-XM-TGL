(() => {
  const dialog = document.getElementById('image-delete-dialog');
  if (!dialog) return;
  const filesToggle = document.getElementById('image-delete-files');
  const confirmButton = document.getElementById('image-delete-confirm');
  const cancelButton = document.getElementById('image-delete-cancel');
  const status = document.getElementById('image-delete-status');
  let current = null;
  let requestId = '';
  const requestIdNew = () => window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;
  function setBusy(busy) {
    confirmButton.disabled = busy;
    cancelButton.disabled = busy;
    filesToggle.disabled = busy || !current?.can_delete_files;
  }
  document.querySelectorAll('[data-image-delete-target]').forEach(button => {
    button.addEventListener('click', async () => {
      current = {target:button.dataset.imageDeleteTarget, id:Number(button.dataset.imageDeleteId),
        title:button.dataset.imageDeleteTitle || '图片项目', path:button.dataset.imageDeletePath || '',
        returnUrl:button.dataset.imageDeleteReturn || '/images', can_delete_files:false};
      requestId = requestIdNew();
      filesToggle.checked = false;
      document.getElementById('image-delete-file-impact').hidden = true;
      document.getElementById('image-delete-file-list').replaceChildren();
      document.getElementById('image-delete-extra-list').replaceChildren();
      document.getElementById('image-delete-extras').hidden = true;
      document.getElementById('image-delete-members').hidden = true;
      document.getElementById('image-delete-load-error').hidden = true;
      document.getElementById('image-delete-path').textContent = current.path;
      document.getElementById('image-delete-title').textContent = `删除：${current.title}`;
      status.textContent = '正在核对文件边界…';
      setBusy(false);
      filesToggle.disabled = true;
      dialog.showModal();
      try {
        const response = await fetch(`/api/image_delete/${current.target}/${current.id}`);
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.message || '读取文件清单失败');
        Object.assign(current, result);
        filesToggle.disabled = !result.can_delete_files;
        document.getElementById('image-delete-check-row').title = result.can_delete_files ? '默认不勾选；勾选后仅移动清单内文件' : result.warning;
        if (result.warning) {
          const error = document.getElementById('image-delete-load-error');
          error.textContent = result.warning + '；仍可只移除库内记录。'; error.hidden = false;
        }
        for (const item of result.files || []) {
          const li = document.createElement('li'); li.textContent = `${item.kind}：${item.path}`;
          document.getElementById('image-delete-file-list').appendChild(li);
        }
        if (result.member_count) {
          const members = document.getElementById('image-delete-members');
          members.textContent = `此书的 ${result.member_count} 条页图库记录会一并移除/恢复；各自原有 missing/deleted 状态保留。`;
          members.hidden = false;
        }
        if (result.extra_files_total) {
          document.getElementById('image-delete-extras').hidden = false;
          for (const item of result.extra_files || []) {
            const li = document.createElement('li'); li.textContent = item.relative;
            document.getElementById('image-delete-extra-list').appendChild(li);
          }
          if (result.extra_files_total > (result.extra_files || []).length) {
            const li = document.createElement('li'); li.textContent = `…另有 ${result.extra_files_total - result.extra_files.length} 项`;
            document.getElementById('image-delete-extra-list').appendChild(li);
          }
        }
        status.textContent = (result.files || []).length ? `核对到 ${result.files.length} 个移动目标；默认仍只移除记录。` : '文件不可安全移动时，仍可只移除库记录。';
      } catch (error) { status.textContent = error.message + '；仍可只移除库内记录。'; }
    });
  });
  filesToggle.addEventListener('change', () => { document.getElementById('image-delete-file-impact').hidden = !filesToggle.checked; });
  cancelButton.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {
    if (event.target !== dialog || confirmButton.disabled) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
  document.addEventListener('keydown', event => {
    if (!dialog.open) return;
    if (event.key === 'Escape' && !confirmButton.disabled) { event.preventDefault(); dialog.close(); }
    if (['ArrowLeft','ArrowRight','Escape'].includes(event.key)) event.stopImmediatePropagation();
  }, true);
  confirmButton.addEventListener('click', async () => {
    if (!current) return;
    setBusy(true);
    status.textContent = filesToggle.checked ? '正在校验并移动清单内文件，再更新记录，请勿重复提交…' : '正在移除库内记录…';
    try {
      const response = await fetch(`/api/image_delete/${current.target}/${current.id}`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({delete_files:filesToggle.checked, request_id:requestId})
      });
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error(result.message || '删除失败');
      status.textContent = result.message;
      setTimeout(() => location.assign(current.returnUrl), 450);
    } catch (error) {
      status.textContent = error.message + '；请刷新核对，未自动重放。再次点击仍使用同一请求 ID 防重。';
      setBusy(false);
    }
  });
})();
