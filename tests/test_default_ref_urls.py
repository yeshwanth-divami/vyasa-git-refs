from pathlib import Path

from vyasa_git_refs import _posts_url_for_ref, _pretty_content_root_and_relative


def test_posts_url_for_default_ref_uses_plain_root(monkeypatch):
    monkeypatch.setattr("vyasa_git_refs._default_ref", lambda root_id: "dev-ai")
    assert _posts_url_for_ref("genhrx.ai", "dev-ai", "docs/modules/ai-shared-infrastructure") == (
        "/posts/genhrx.ai/docs/modules/ai-shared-infrastructure"
    )


def test_posts_url_for_non_default_ref_uses_pretty_ref_path(monkeypatch):
    monkeypatch.setattr("vyasa_git_refs._default_ref", lambda root_id: "dev-ai")
    assert _posts_url_for_ref("genhrx.ai", "feature/x", "docs/modules/ai-shared-infrastructure") == (
        "/posts/genhrx.ai/@ref/feature%2Fx/docs/modules/ai-shared-infrastructure"
    )


def test_pretty_content_root_and_relative_falls_back_for_plain_slug(monkeypatch):
    monkeypatch.setattr("vyasa_git_refs._ORIGINAL_CONTENT_ROOT_AND_RELATIVE", lambda slug: ("plain", Path("x")))
    assert _pretty_content_root_and_relative("genhrx.ai/docs") == ("plain", Path("x"))
