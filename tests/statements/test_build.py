"""Tests for the build's version names and icon
(parishkit.statements.build); the build itself runs in Statements'
workflow."""

import pytest
from PIL import Image, ImageColor

from parishkit.statements import build, logo, processes


@pytest.mark.parametrize(
    ("tag", "last_tag", "pr", "expected"),
    [
        ("statements-v1.2.0", "statements-v1.2.0", "", ("1.2.0", "Version 1.2.0")),
        ("", "", "", ("dev-a6b9a12", "Development build (a6b9a12)")),
        (
            "",
            "statements-v1.2.0",
            "",
            ("dev-a6b9a12", "Development build after 1.2.0 (a6b9a12)"),
        ),
        ("", "", "10", ("dev-pr10-a6b9a12", "Development build (PR #10, a6b9a12)")),
        (
            "",
            "statements-v1.2.0",
            "10",
            (
                "dev-pr10-a6b9a12",
                "Development build after 1.2.0 (PR #10, a6b9a12)",
            ),
        ),
    ],
)
def test_version_names(tag, last_tag, pr, expected):
    assert build.version_names(tag, last_tag, "a6b9a12", pr) == expected


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An empty git repository, as the build's ROOT. Returns git(), and
    commit(), which makes a commit there and returns its short hash."""
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.delenv("SOURCE_COMMIT", raising=False)
    monkeypatch.delenv("PR_NUMBER", raising=False)

    def git(*args):
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
        status, output = processes.run(["git", "-C", tmp_path, *identity, *args], 60)
        assert status == 0, output
        return output.strip()

    def commit():
        git("commit", "--allow-empty", "-q", "-m", "A commit")
        return git("rev-parse", "--short", "HEAD")

    git("init", "-q")
    return git, commit


def test_build_version_from_git(repo, monkeypatch):
    git, commit = repo
    first = commit()
    assert build.build_version() == (f"dev-{first}", f"Development build ({first})")

    git("tag", "statements-v1.0.0")
    assert build.build_version() == ("1.0.0", "Version 1.0.0")

    # Another product's tag is not Statements' version.
    second = commit()
    git("tag", "sync-v2.0.0")
    assert build.build_version() == (
        f"dev-{second}",
        f"Development build after 1.0.0 ({second})",
    )

    # A pull request's build, of the first commit.
    monkeypatch.setenv("SOURCE_COMMIT", git("rev-parse", first))
    monkeypatch.setenv("PR_NUMBER", "10")
    assert build.build_version() == ("1.0.0", "Version 1.0.0")
    git("tag", "-d", "statements-v1.0.0")
    assert build.build_version() == (
        f"dev-pr10-{first}",
        f"Development build (PR #10, {first})",
    )


def test_the_icon_is_the_parishkit_emblem_with_an_envelope_badge():
    icon = build.make_icon_image()
    assert icon.size == (build.ICON_SIZE, build.ICON_SIZE)
    assert icon.mode == "RGBA"
    # The badge's amber ring, the envelope's white, the emblem's white
    # corner.
    x, y = build.BADGE_CENTER
    amber = ImageColor.getrgb(build.BADGE_COLOR)
    edge = (x, y - build.BADGE_RADIUS + 10)
    assert icon.getpixel(edge)[:3] == amber
    assert icon.getpixel((x - 50, y + 30))[:3] == (255, 255, 255)
    assert icon.getpixel((5, 5)) == (255, 255, 255, 255)


def test_the_logo_is_the_repositorys_own():
    """Shared with the other products, never copied."""
    assert build.LOGO == build.ROOT / "parishkit-logo.png"
    with Image.open(build.LOGO) as image:
        assert image.size[0] >= logo.EMBLEM[2]
        assert image.size[1] >= logo.EMBLEM[3]
