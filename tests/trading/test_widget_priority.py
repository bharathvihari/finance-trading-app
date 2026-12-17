import asyncio
import time

from data_sync.priority import PRIORITY_FILE, widget_request_active, yield_to_widgets


def test_no_marker_means_no_wait(tmp_path):
    assert widget_request_active(tmp_path) is False
    assert asyncio.run(yield_to_widgets(tmp_path)) < 0.05


def test_expired_marker_is_ignored(tmp_path):
    (tmp_path / PRIORITY_FILE).write_text(f"{time.time() - 5:.0f}", encoding="utf-8")
    assert widget_request_active(tmp_path) is False


def test_sync_waits_until_the_widget_clears_the_marker(tmp_path):
    marker = tmp_path / PRIORITY_FILE
    marker.write_text(f"{time.time() + 30:.0f}", encoding="utf-8")
    assert widget_request_active(tmp_path) is True

    async def run():
        async def widget_finishes():
            await asyncio.sleep(1.0)
            marker.unlink()
        waited, _ = await asyncio.gather(yield_to_widgets(tmp_path), widget_finishes())
        return waited

    waited = asyncio.run(run())
    assert 0.9 <= waited < 3.0


def test_wait_is_capped(tmp_path):
    (tmp_path / PRIORITY_FILE).write_text(f"{time.time() + 30:.0f}", encoding="utf-8")
    waited = asyncio.run(yield_to_widgets(tmp_path, max_wait=0.6))
    assert 0.5 <= waited < 2.0
