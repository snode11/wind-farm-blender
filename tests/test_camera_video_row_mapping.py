from wfrl.camera_video.loop import repeated_rows


def test_loop_advances_video_clock_and_repeats_each_source_label():
    source = [
        {"frame_id": "0", "video_pts": "0", "video_time_s": "0", "sim_time_s": "117.025",
         "clearance_valid": "False"},
        {"frame_id": "1", "video_pts": "1", "video_time_s": "0.25", "sim_time_s": "117.275",
         "clearance_valid": "True"},
    ]
    before = [dict(row) for row in source]
    rows = list(repeated_rows(source, repeats=3, fps=4, source_id="base-run"))
    assert len(rows) == 3 * len(source)
    for frame_id, row in enumerate(rows):
        cycle, source_frame = divmod(frame_id, len(source))
        assert row["frame_id"] == row["video_pts"] == str(frame_id)
        assert float(row["video_time_s"]) == frame_id / 4
        assert row["source_dataset_id"] == "base-run"
        assert row["source_cycle_id"] == str(cycle)
        assert row["source_frame_id"] == str(source_frame)
        assert row["sim_time_s"] == before[source_frame]["sim_time_s"]
        assert row["clearance_valid"] == before[source_frame]["clearance_valid"]
    rows[0]["sim_time_s"] = "changed"
    assert rows[len(source)]["sim_time_s"] == before[0]["sim_time_s"]
    assert source == before
