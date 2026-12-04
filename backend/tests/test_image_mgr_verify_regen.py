from __future__ import annotations

import re
from unittest.mock import MagicMock, patch

import pytest

from app.services.segment.image.image_agnes import AgnesImageVerificationUnavailable
from app.services.segment.image.image_mgr import ImageMgr


@pytest.mark.parametrize('unavailable', [False, True])
def test_agnes_pending_image_resumes_qc_before_publish(tmp_path, unavailable):
    from app.services.segment.image.image_agnes import AgnesImageProvider
    provider = AgnesImageProvider()
    mgr = ImageMgr()
    pending = tmp_path / '1.pending.png'
    pending.write_bytes(b'existing candidate')
    pending.with_name(pending.name + '.agnes_source_url').write_text('https://example.test/candidate')
    seg = {'id': 1, 'segment_index': 1, 'text': 'current scene', 'image_prompt': 'current prompt'}
    callback = MagicMock()
    with (
        patch.object(mgr, '_get_image_provider', return_value=provider),
        patch.object(mgr, '_resolve_max_workers', return_value=1),
        patch.object(provider, '_generate_with_key') as draw,
        patch.object(provider, '_verify_image', side_effect=AgnesImageVerificationUnavailable('incomplete') if unavailable else None, return_value=True) as verify,
    ):
        if unavailable:
            with pytest.raises(AgnesImageVerificationUnavailable):
                mgr.generate_segment_images([seg], tmp_path, on_image_done=callback)
        else:
            assert mgr.generate_segment_images([seg], tmp_path, on_image_done=callback) == [(1, tmp_path / '1.png')]
    draw.assert_not_called()
    verify.assert_called_once()
    if unavailable:
        callback.assert_not_called()
        assert pending.read_bytes() == b'existing candidate'
        assert not (tmp_path / '1.png').exists()
    else:
        callback.assert_called_once()
        assert (tmp_path / '1.png').read_bytes() == b'existing candidate'
        assert (tmp_path / '1.png.agnes_source_url').read_text() == 'https://example.test/candidate'


def test_concurrent_prompt_persist_is_safe(app_ctx) -> None:
    """greenlet 不继承 app context，出图内的提示词落库须自行推入才写得进库。"""
    import gevent

    from app.repositories import repo_segment
    from app.repositories.sql_exec import atomic, execute
    from app.services.segment.image.image_mgr import _greenlet_app_context

    with atomic():
        execute("INSERT INTO video_job (id, title) VALUES (1, '并发写库')")
        repo_segment.insert_segments(
            1,
            [{"segment_index": i, "text": f"第{i}段", "image_prompt": "旧"} for i in range(1, 5)],
        )

    mgr = ImageMgr()
    rows = {int(r["segment_index"]): dict(r) for r in repo_segment.list_segments(1)}

    def persist(index: int) -> None:
        with _greenlet_app_context():
            gevent.sleep(0.01)
            seg = rows[index]
            seg["image_prompt"] = f"新提示词{index}"
            mgr._persist_segment_prompt(seg)

    gevent.joinall([gevent.spawn(persist, i) for i in range(1, 5)], raise_error=True)

    saved = {
        int(r["segment_index"]): r["image_prompt"] for r in repo_segment.list_segments(1)
    }
    assert saved == {i: f"新提示词{i}" for i in range(1, 5)}
