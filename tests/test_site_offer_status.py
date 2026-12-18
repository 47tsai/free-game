from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_site_renders_remaining_expired_and_unknown_offer_status():
    app = (ROOT / "site" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "site" / "fg.css").read_text(encoding="utf-8")

    assert "function offerStatus(game, now = Date.now())" in app
    assert 'label: "已過期"' in app
    assert 'label: "截止時間未提供"' in app
    assert "剩餘 ${remainingMinutes} 分鐘" in app
    assert "剩餘 ${remainingHours} 小時" in app
    assert "剩餘 ${remainingDays} 天" in app
    assert "refreshOfferStatuses" in app
    assert "window.setInterval(refreshOfferStatuses, 60000)" in app

    for kind in ("expired", "warning", "info", "success", "unknown"):
        assert f".game-card__offer--{kind}" in css
    assert "var(--chi-color-danger-bg)" in css
    assert "var(--chi-color-warning-bg)" in css
    assert "var(--chi-color-info-bg)" in css
    assert "var(--chi-color-success-bg)" in css


def test_scheduled_workflows_have_job_timeouts():
    # validate/pages/worker timeout additions are manual follow-ups because
    # the GitHub App integration cannot modify workflow files.
    for name in ("ingest.yml", "fgc-sync.yml"):
        workflow = ROOT / ".github" / "workflows" / name
        assert "timeout-minutes:" in workflow.read_text(encoding="utf-8"), name
