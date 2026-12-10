from pathlib import Path


CSS = Path(__file__).parents[1].joinpath("tgl/web/static/style.css").read_text(encoding="utf-8")


def test_three_library_theme_tokens_and_legacy_primary_cleanup():
    assert "--game-accent: #4fc3f7" in CSS
    assert "--video-accent: #b39ddb" in CSS
    assert "--image-accent: #80cbc4" in CSS
    assert "body.library-video { --library-accent:var(--video-accent)" in CSS
    assert "body.library-image { --library-accent:var(--image-accent)" in CSS
    assert "--accent: var(--library-accent)" in CSS
    assert CSS.count("#4fc3f7") == 1
    assert CSS.count("#b39ddb") == 1
    assert "#a5d6a7" not in CSS
    assert "rgba(79,195,247" not in CSS and "rgba(179,157,219" not in CSS
    assert "var(--library-accent)45" not in CSS


def test_ordinary_actions_follow_library_but_semantic_colors_survive():
    assert "button.b-blue { border-left-color: var(--library-accent); }" in CSS
    assert "button.b-green { border-left-color: var(--library-accent); }" in CSS
    assert "button.b-danger { border-left-color: #b71c1c; }" in CSS
    assert ".video-progress > span,.timeline-fill,.video-info-progress span { background:var(--library-accent); }" in CSS
    assert "--success: #7fca9b" in CSS
    assert "--platform-steam-color: #0d47a1" in CSS
    assert "--platform-dlsite-color: #071421" in CSS
    assert ".log-success { color: #81c784" in CSS
    assert ".log-warn { color: #ffb74d" in CSS
    assert ".ps-block-playing { background: #2e7d32; }" in CSS
    assert ".ps-block-on_hold { background: #ef6c00; }" in CSS


def test_controls_and_scan_use_theme_not_fixed_green():
    assert "input:focus, select:focus, textarea:focus { border-color: var(--library-accent);" in CSS
    assert "accent-color:var(--library-accent)" in CSS or "accent-color: var(--library-accent)" in CSS
    assert "background: linear-gradient(90deg, var(--library-accent), var(--library-accent-bright));" in CSS
    assert ".imgpick img.cur { border-color: var(--library-accent); }" in CSS
    game = Path(__file__).parents[1].joinpath("tgl/web/templates/game.html").read_text(encoding="utf-8")
    assert "background:var(--accent,#4fc3f7)" not in game
