
from zotero_radar.config import (
    AIConfig,
    AppConfig,
    EmailConfig,
    JournalConfig,
    ProfileConfig,
    ScreeningConfig,
    SourcesConfig,
    StorageConfig,
    ZoteroConfig,
)
from zotero_radar.models import Paper
from zotero_radar.pipeline import run_pipeline
from zotero_radar.profile import build_profile


def test_offline_pipeline_creates_complete_audit_archive(tmp_path, monkeypatch):
    library = [
        Paper(
            id=f"z:{index}",
            title=f"Graph neural networks for molecular discovery {index}",
            abstract=(
                "Graph representation learning predicts molecular properties and drug interactions. "
                + ("Protein docking affinity. " if index % 2 else "Chemical toxicity screening. ")
            )
            * 3,
            journal="Molecular AI",
            added_at=f"2026-08-{10 + index:02d}T00:00:00Z",
        )
        for index in range(6)
    ]
    artifact, summary = build_profile(
        library, ProfileConfig(svd_dimensions=4, max_features=500, clusters=2)
    )
    fetched = [
        Paper(
            id="new:1",
            title="Graph representation learning for molecular property prediction",
            abstract="A graph neural network predicts molecular properties for drug discovery.",
            journal="Molecular AI",
            doi="10.1/new",
            url="https://example.org/new",
        )
    ]
    config = AppConfig(
        path=tmp_path / "config.yaml",
        zotero=ZoteroConfig(library_id="1", api_key="x"),
        profile=ProfileConfig(),
        sources=SourcesConfig(
            journals=[JournalConfig(name="Molecular AI", issn="1234-5678", enabled=True)]
        ),
        screening=ScreeningConfig(
            min_machine_score=0,
            min_final_score=0,
            machine_candidate_limit=5,
            daily_limit=3,
        ),
        ai=AIConfig(enabled=False),
        email=EmailConfig(enabled=False),
        storage=StorageConfig(root=tmp_path / "data", keep_runs_days=90),
    )
    monkeypatch.setattr(
        "zotero_radar.pipeline.refresh_profile",
        lambda *args, **kwargs: (artifact, summary, True, []),
    )
    monkeypatch.setattr("zotero_radar.pipeline.fetch_all", lambda *args, **kwargs: (fetched, []))

    result = run_pipeline(config, dry_run=True, allow_ai=False, allow_send=False)

    assert result.status == "success"
    assert result.selected_count == 1
    expected = {
        "manifest.json",
        "profile_used.json",
        "fetched.json",
        "source_errors.json",
        "machine_candidates.json",
        "ai_candidates.json",
        "selected.json",
        "review.html",
        "email.html",
        "email.txt",
    }
    assert expected.issubset({path.name for path in result.run_dir.iterdir()})
    assert "Graph representation learning" in (result.run_dir / "review.html").read_text(
        encoding="utf-8"
    )
