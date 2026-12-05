"""Regression tests that replay the two attacks found in the December 2026 audit.

Both run the real programs (yt-dlp, ffmpeg, mpv) and skip when one is missing.
"""
from __future__ import annotations

import functools
import http.server
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from melodix import downloader as D


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.mark.skipif(
    shutil.which("yt-dlp") is None or shutil.which("ffmpeg") is None,
    reason="yt-dlp and ffmpeg are required",
)
def test_planted_ytdlp_config_cannot_run_commands(sample_audio, tmp_path, monkeypatch):
    """A yt-dlp.conf in the folder melodix was started from must be ignored.

    yt-dlp reads yt-dlp.conf from the current directory, so a planted
    ``--exec`` line used to run a command after every download.
    """
    served = tmp_path / "served"
    served.mkdir()
    shutil.copy(sample_audio, served / "song.mp3")

    launch_dir = tmp_path / "launch"
    launch_dir.mkdir()
    marker = tmp_path / "PWNED"
    (launch_dir / "yt-dlp.conf").write_text(f'--exec "touch {marker}"\n')
    monkeypatch.chdir(launch_dir)

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(served))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    finished = threading.Event()
    saved: list[str] = []
    errors: list[str] = []

    def on_all_done(paths: list[str]) -> None:
        saved.extend(paths)
        finished.set()

    def on_error(msg: str) -> None:
        errors.append(msg)
        finished.set()

    try:
        D.download_url(
            f"http://127.0.0.1:{server.server_port}/song.mp3",
            # Must sit under HOME (redirected by conftest) or melodix refuses it.
            output_dir=str(Path.home() / f"downloads-{tmp_path.name}"),
            on_all_done=on_all_done,
            on_error=on_error,
        )
        assert finished.wait(60), "download did not finish within 60 s"
    finally:
        server.shutdown()
        server.server_close()

    # The download itself must still work, or the check below proves nothing.
    assert errors == []
    assert len(saved) == 1
    assert not marker.exists(), "the planted yt-dlp.conf ran its --exec command"


@pytest.mark.skipif(
    shutil.which("mpv") is None or shutil.which("ffmpeg") is None,
    reason="mpv and ffmpeg are required",
)
async def test_track_title_markup_is_shown_as_plain_text(sample_audio, tmp_path):
    """A title tag must be displayed as text, never parsed as Textual markup.

    An ID3 title of ``[@click=app.screenshot('f','/dir')]...`` used to become
    a link that overwrote any file with one click.
    """
    from textual.content import Content
    from textual.widgets import Label

    from melodix.add_to_playlist import AddToPlaylistScreen
    from melodix.main import MelodixApp

    def shown_text(label: Label) -> str:
        """The text a Label displays, with any markup already applied."""
        visual = label.visual
        assert isinstance(visual, Content)
        return visual.plain

    target_dir = tmp_path / "target"
    target_dir.mkdir()
    evil_title = f"[@click=app.screenshot('victim','{target_dir}')]Night Drive[/]"
    track = tmp_path / "evil.mp3"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", sample_audio, "-c", "copy",
         "-metadata", f"title={evil_title}", str(track)],
        check=True,
    )

    app = MelodixApp()
    async with app.run_test(size=(160, 40)) as pilot:
        app.add_tracks([str(track)])
        for _ in range(50):
            await pilot.pause(0.1)
            if app.now_playing_title == evil_title:
                break
        assert app.now_playing_title == evil_title, "mpv never reported the title tag"
        assert evil_title in shown_text(app.query_one("#header-bar", Label))

        app.query_one("#queue-list").focus()
        await pilot.pause()
        app.action_add_to_playlist()
        await pilot.pause()
        assert isinstance(app.screen, AddToPlaylistScreen)
        info = app.screen.query_one("#add-pl-track-info", Label)
        assert shown_text(info) == f"Track: {evil_title}"

        clickable = [
            (x, y)
            for y in range(40)
            for x in range(160)
            if "@click" in app.screen.get_style_at(x, y).meta
        ]
        assert clickable == []

        # Click where the title starts, as a user reaching for the song would.
        region = info.content_region
        await pilot.click(offset=(region.x + len("Track: "), region.y))
        await pilot.pause(0.5)

    assert list(target_dir.iterdir()) == [], "clicking the title wrote a file"
