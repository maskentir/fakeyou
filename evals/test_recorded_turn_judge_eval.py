import json
import os
from pathlib import Path
from typing import Any, cast

import pytest

from evals._recorded_judge import compare_recorded_judges, recordings_root


@pytest.mark.live
async def test_live_recorded_judge_comparison_covers_both_sessions(tmp_path: Path) -> None:
    root = recordings_root()
    required = [
        root / "meetings" / session / "record.jsonl" for session in ("di3-live-3", "di3-live-4")
    ] + [root / "journals" / f"{session}.jsonl" for session in ("di3-live-3", "di3-live-4")]
    if not all(path.exists() for path in required):
        pytest.skip("local di3-live recordings are not present")

    report = await compare_recorded_judges(root=root)

    target_raw = os.environ.get("RECORDED_JUDGE_ARTIFACT_DIR", "")
    target = Path(target_raw) if target_raw else tmp_path
    target.mkdir(parents=True, exist_ok=True)
    (target / "recorded-judge.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    sessions: dict[str, Any] = cast(dict[str, Any], report["sessions"])
    assert sessions["di3-live-4"]["turns"] > 0
    assert sessions["di3-live-3"]["turns"] > 0
    regression: list[dict[str, Any]] = cast(list[dict[str, Any]], report["regression_turns"])
    assert len({(row["session"], row["text"]) for row in regression}) == 3
    assert {row["model"] for row in regression} == {"openai", "gemini"}
    for session in sessions.values():
        for stats in session["models"].values():
            assert stats["calls"] == session["turns"]
            assert stats.get("errors", 0) < session["turns"]
