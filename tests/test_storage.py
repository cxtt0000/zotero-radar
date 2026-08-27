from datetime import UTC, datetime, timedelta

from zotero_radar.models import Paper, ScoredPaper
from zotero_radar.storage import StateStore, prune_runs


def test_state_store_tracks_and_prunes_sent_items(tmp_path):
    state = StateStore(tmp_path, sent_history_days=30)
    item = ScoredPaper(paper=Paper(id="1", title="Paper", doi="10.1/a"), machine_score=0.5)
    state.mark_success([item])
    assert "doi:10.1/a" in state.sent_fingerprints()
    assert state.last_success_at() is not None


def test_marking_sent_without_advancing_cursor(tmp_path):
    state = StateStore(tmp_path, sent_history_days=30)
    item = ScoredPaper(paper=Paper(id="1", title="Paper", doi="10.1/a"), machine_score=0.5)
    state.mark_success([item], advance_cursor=False)
    assert "doi:10.1/a" in state.sent_fingerprints()
    assert state.last_success_at() is None


def test_prune_runs_removes_only_old_timestamped_directories(tmp_path):
    runs = tmp_path / "runs"
    old = (datetime.now(UTC) - timedelta(days=100)).strftime("%Y-%m-%dT%H-%M-%SZ")
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    (runs / old).mkdir(parents=True)
    (runs / recent).mkdir()
    (runs / "manual-notes").mkdir()
    removed = prune_runs(tmp_path, keep_days=90)
    assert removed == 1
    assert not (runs / old).exists()
    assert (runs / recent).exists()
    assert (runs / "manual-notes").exists()
