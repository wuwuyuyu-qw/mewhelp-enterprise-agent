from app.evaluation.course_baseline import SafeRecorder, digest


def test_baseline_recording_never_substitutes_hidden_or_unsafe_values():
    recorder = SafeRecorder(("synthetic-private-value",))
    clean = recorder.record({"answer": "合成公开答复"}, "actual_local_model")
    assert clean["complete"] is True and clean["sha256"] == digest(clean["projection"])
    for value in ({"answer": "synthetic-private-value"}, {"answer": "Bearer synthetictoken"}, {"value": float("nan")}):
        result = recorder.record(value, "actual_local_model")
        assert result["complete"] is False and result["projection"] is None and result["sha256"] is None
