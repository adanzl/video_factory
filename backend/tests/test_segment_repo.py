from __future__ import annotations

from app.repositories import repo_job, repo_segment


def test_insert_segments_preserves_tts_duration_sec(app_ctx) -> None:
    job = repo_job.create_job("test preserve duration")
    job_id = job["id"]
    repo_segment.insert_segments(
        job_id,
        [
            {
                "segment_index": 1,
                "text": "a",
                "visual_mode": "static_motion",
                "duration_sec": 8.78,
            },
        ],
    )
    rows = repo_segment.list_segments(job_id)
    repo_segment.update_segment(rows[0]["id"], duration_sec=9.795)

    repo_segment.insert_segments(
        job_id,
        [
            {
                "segment_index": 1,
                "text": "a",
                "visual_mode": "static_motion",
                "duration_sec": 8.78,
                "image_prompt": "new prompt",
            },
        ],
    )

    updated = repo_segment.list_segments(job_id)[0]
    assert updated["duration_sec"] == 9.795
    assert updated["image_prompt"] == "new prompt"


def test_sync_image_paths_from_disk(app_ctx, tmp_path) -> None:
    job = repo_job.create_job("test sync image path")
    job_id = job["id"]
    repo_segment.insert_segments(
        job_id,
        [
            {
                "segment_index": 1,
                "text": "a",
                "visual_mode": "static_motion",
                "info": {"image_gen_sec": 12.3},
            },
        ],
    )
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    pending = images_dir / "1.pending.png"
    pending.write_bytes(b"unverified")
    assert repo_segment.sync_image_paths_from_disk(job_id, images_dir) == 0
    assert not repo_segment.list_segments(job_id)[0]["image_path"]
    png = images_dir / "1.png"
    png.write_bytes(b"fake")
    fixed = repo_segment.sync_image_paths_from_disk(job_id, images_dir)
    assert fixed == 1
    row = repo_segment.list_segments(job_id)[0]
    assert row["image_path"] == str(png.resolve())
    assert row["status"] == "done"


def test_sync_clip_paths_from_disk(app_ctx, tmp_path) -> None:
    job = repo_job.create_job("test sync clip path")
    job_id = job["id"]
    repo_segment.insert_segments(
        job_id,
        [
            {
                "segment_index": 1,
                "text": "a",
                "visual_mode": "static_motion",
            },
        ],
    )
    clips_dir = tmp_path / "segments"
    clips_dir.mkdir()
    mp4 = clips_dir / "1.mp4"
    mp4.write_bytes(b"fake")
    fixed = repo_segment.sync_clip_paths_from_disk(job_id, clips_dir)
    assert fixed == 1
    row = repo_segment.list_segments(job_id)[0]
    assert row["clip_path"] == str(mp4.resolve())
