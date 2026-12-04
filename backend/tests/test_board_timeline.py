from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.script.board_timeline import (
    parse_video_timeline,
    validate_timeline_script,
)


def test_validate_timeline_script_rejects_wrong_count():
    raw = json.dumps({"items": [{"start_sec": 0, "end_sec": 5, "label": "A"}]})
    timeline = parse_video_timeline(raw)
    assert timeline is not None
    err, warnings = validate_timeline_script({"segments": []}, timeline)
    assert err is not None
    assert "1" in err
    assert warnings == []


def _material_part(start,end,name='对象'):
    return json.dumps({'title':'素材','segments':[{'name':name,'description':'实际可见物体','start_sec':start,'end_sec':end,'duration_sec':end-start}]},ensure_ascii=False)


@pytest.mark.parametrize('finish', ['length',None,'stop'])
def test_material_rejects_truncated_response(finish):
    from app.services.material.video_analyzer import VideoAnalyzer
    from app.services.llm.llm_agnes import AgnesApiKey
    from unittest.mock import patch,MagicMock
    response=MagicMock(ok=True,status_code=200)
    response.json.return_value={'choices':[{'finish_reason':finish,'message':{'content':_material_part(0,3)}}]}
    with patch('app.services.material.video_analyzer.agnes_api_keys',return_value=[AgnesApiKey('free','fake','https://example.invalid')]),patch('requests.post',return_value=response) as post:
        if finish=='stop':assert VideoAnalyzer._call_multimodal('system','user',['image'])
        else:
            with pytest.raises(ValueError,match='截断'):VideoAnalyzer._call_multimodal('system','user',['image'])
    post.assert_called_once()


def test_material_frame_budget_and_resize(tmp_path):
    import base64,io
    from PIL import Image
    from unittest.mock import patch
    from app.services.material.video_analyzer import VideoAnalyzer
    source=tmp_path/'frame.jpg';Image.new('RGB',(1920,1080),'white').save(source)
    with patch('app.services.material.video_analyzer.extract_frames_interval',return_value=[source]*32) as extract:
        frames,interval=VideoAnalyzer(Path('test.mp4'),duration=3600.)._extract_frames()
    assert len(frames)==32 and interval==113
    assert extract.call_args.args[2]==113
    image=Image.open(io.BytesIO(base64.b64decode(frames[0])))
    assert max(image.size)==640
