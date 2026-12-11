from pathlib import Path


def test_batch_scrape_refresh_restarts_polling_and_preserves_ui_state():
    page = (Path(__file__).parents[1] / "tgl/web/templates/videos.html").read_text(encoding="utf-8")
    assert "syncBatchScrapePolling(!!data.running || data.status === 'applying')" in page
    assert "syncBatchScrapePolling(true); return null;" in page
    assert "localStorage" in page and "tgl_video_wall_ui_v1" in page
    assert "restoreBatchApplyChoices(data)" in page
    assert "saveBatchHistory()" in page
    assert "已恢复刷新前的只读预览与勾选" in page
    assert "未自动重放" in page
    assert "renderBatchNfoPreview(wallUi.nfoPreview.items" in page
