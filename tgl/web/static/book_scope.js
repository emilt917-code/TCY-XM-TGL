/* 文件夹书移出书架：复用 comic_exclude_paths，原文件与个人资料不动，可在设置恢复。 */
(() => {
  async function exclude(button) {
    if (!button || button.disabled) return;
    const title = button.dataset.bookTitle || '这本书';
    if (!window.confirm(`确认将「${title}」移出漫画书架？\n\n只排除这个文件夹，不删除单图、个人资料或原文件。可在“设置 → 图片库 → 人工排除非漫画目录”删除对应路径并重新扫描恢复。`)) return;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(`/api/book_folder_exclude/${button.dataset.bookId}`, {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.message || '保存失败');
      tglToast(data.message || '已移出书架；可在图片设置恢复');
      await new Promise(resolve => setTimeout(resolve, 350));
      if (button.dataset.excludeReturn) location.assign(button.dataset.excludeReturn);
      else location.reload();
    } catch (error) {
      button.disabled = false;
      button.removeAttribute('aria-busy');
      tglToast(error.message + '；请刷新核对。', false);
    }
  }
  document.querySelectorAll('.book-folder-exclude').forEach(button => button.addEventListener('click', () => exclude(button)));
})();
