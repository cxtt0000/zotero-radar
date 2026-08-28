from datetime import timedelta

from zotero_radar.config import ProfileConfig, ScreeningConfig
from zotero_radar.models import Paper
from zotero_radar.profile import build_profile, recommend_journals
from zotero_radar.ranking import finalize_ranked, machine_rank
from zotero_radar.utils import iso_z, utc_now


def _library() -> list[Paper]:
    now = utc_now()
    papers = []
    for index in range(12):
        papers.append(
            Paper(
                id=f"z:{index}",
                title=f"Neural representation learning for medical image segmentation {index}",
                abstract=(
                    "Deep neural networks and representation learning improve robust medical image "
                    "segmentation, clinical diagnosis, uncertainty estimation, and multimodal analysis. "
                )
                * 3,
                journal="Medical AI Journal",
                issn=["1111-2222"],
                added_at=iso_z(now - timedelta(days=index * 10)),
            )
        )
    papers.append(
        Paper(
            id="z:outlier",
            title="Volcanic rock mineral composition in an ancient island",
            abstract=(
                "Geochemical mineral analysis of volcanic basalt and tectonic strata from an island. "
            )
            * 4,
            journal="Geology Notes",
            added_at=iso_z(now - timedelta(days=20)),
        )
    )
    return papers


def test_profile_downweights_outlier_and_recommends_core_journal():
    artifact, summary = build_profile(
        _library(), ProfileConfig(svd_dimensions=8, max_features=1000, clusters=3)
    )
    assert artifact["centroid"].shape[0] <= 8
    assert artifact["version"] == 5
    assert artifact["library_tfidf"].shape[0] == 13
    assert artifact["profile_samples"]
    assert len(artifact["profile_records"]) == 13
    assert summary["item_count"] == 13
    assert 1 <= summary["downweighted_outliers"] <= 2
    assert summary["outlier_analysis"]["quantile"] == 0.05
    assert "the" not in summary["top_terms"]
    assert summary["themes"][0]["representative_papers"]
    suggestions = recommend_journals(summary)
    assert suggestions[0]["name"] == "Medical AI Journal"
    assert suggestions[0]["issn"] == "1111-2222"


def test_related_candidate_ranks_above_unrelated_candidate():
    artifact, _ = build_profile(
        _library(), ProfileConfig(svd_dimensions=8, max_features=1000, clusters=3)
    )
    related = Paper(
        id="new:1",
        title="Uncertainty-aware multimodal medical image segmentation",
        abstract="Neural representation learning for clinical medical image segmentation and diagnosis.",
        journal="Medical AI Journal",
    )
    unrelated = Paper(
        id="new:2",
        title="Tax policy in medieval coastal cities",
        abstract="An archival economic history study of taxation and municipal institutions.",
        journal="History Review",
    )
    same_journal_noise = Paper(
        id="new:3",
        title="Orbital dynamics of exoplanets around young stars",
        abstract="Astronomical observations constrain stellar disks and planetary orbital evolution.",
        journal="Medical AI Journal",
    )
    config = ScreeningConfig(min_machine_score=0, machine_candidate_limit=10, daily_limit=2)
    ranked = machine_rank([unrelated, same_journal_noise, related], artifact, config)
    assert ranked[0].paper.id == "new:1"
    assert ranked[0].machine_score > ranked[1].machine_score
    assert ranked[0].score_parts["raw_combined"] < ranked[0].machine_score
    assert ranked[0].score_parts["relative_percentile"] == 1
    selected = finalize_ranked(ranked, config, ai_was_used=False)
    assert selected[0].summary
    assert selected[0].final_score is not None


def test_missing_abstract_uses_title_evidence_without_completeness_penalty():
    artifact, _ = build_profile(
        _library(), ProfileConfig(svd_dimensions=8, max_features=1000, clusters=3)
    )
    relevant_without_abstract = Paper(
        id="new:missing",
        title="Neural representation learning for medical image segmentation",
        journal="Medical AI Journal",
    )
    unrelated_with_abstract = Paper(
        id="new:complete",
        title="Municipal taxation in medieval port cities",
        abstract=(
            "Archival economic history reconstructs taxation, trade institutions, and city law. "
        )
        * 5,
        journal="History Review",
    )
    config = ScreeningConfig(min_machine_score=0, machine_candidate_limit=10, daily_limit=2)
    ranked = machine_rank(
        [unrelated_with_abstract, relevant_without_abstract], artifact, config
    )
    assert ranked[0].paper.id == "new:missing"
    assert ranked[0].score_parts["metadata_confidence"] == 0.45
    assert "metadata" not in ranked[0].score_parts
