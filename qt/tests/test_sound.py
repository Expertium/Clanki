# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import aqt
import aqt.sound
from anki.sound import SoundOrVideoTag
from anki.utils import is_lin, is_mac, is_win
from aqt.sound import MpvManager, SimpleProcessPlayer, _packagedCmd, is_audio_file


class _ProcessPlayer(SimpleProcessPlayer):
    def rank_for_tag(self, tag) -> int:
        return 0


class FakeTaskman:
    def run_on_main(self, fn: Callable[[], None]) -> None:
        fn()


class FakeStdin:
    closed = False

    def close(self) -> None:
        self.closed = True


class SlowToStopProcess:
    args = ["player"]
    returncode = 0

    def __init__(self) -> None:
        self.stdin = FakeStdin()
        self.terminated = False
        self.killed = False
        self._first_wait = True

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        if timeout == 1 and self._first_wait:
            self._first_wait = False
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode


def test_stopping_slow_player_kills_process(monkeypatch) -> None:
    monkeypatch.setattr(
        aqt.sound.gui_hooks, "av_player_did_begin_playing", lambda *_args: None
    )
    player = _ProcessPlayer(FakeTaskman())
    process = SlowToStopProcess()
    player._process = process
    player._terminate_flag = True

    player._wait_for_termination(object())

    assert process.terminated
    assert process.killed
    assert process.stdin.closed
    assert player._process is None


def test_is_audio_file_recognizes_common_formats():
    for ext in ("mp3", "wav", "ogg", "flac", "m4a", "opus", "spx", "oga"):
        assert is_audio_file(f"test.{ext}")


def test_is_audio_file_is_case_insensitive():
    for ext in ("MP3", "WAV", "OGG", "FLAC"):
        assert is_audio_file(f"test.{ext}")


def test_is_audio_file_rejects_non_audio():
    for ext in ("mp4", "avi", "jpg", "png", "pdf"):
        assert not is_audio_file(f"test.{ext}")


def test_is_audio_file_rejects_no_extension():
    assert not is_audio_file("audiofile")


def test_packagedcmd_returns_absolute_path_when_anki_audio_available():
    if not (is_mac or is_win):
        pytest.skip("anki_audio binary preference is only used on macOS/Windows")

    try:
        import anki_audio
    except ImportError:
        pytest.skip("anki_audio package not installed")
    audio_pkg_path = Path(anki_audio.__file__).parent

    cmd, _env = _packagedCmd(["mpv"])
    mpv_path = Path(cmd[0])

    assert mpv_path.is_absolute(), "expected an absolute path to the packaged binary"
    assert str(audio_pkg_path) in str(mpv_path), (
        f"expected binary inside anki_audio package at {audio_pkg_path}, got {mpv_path}"
    )


def _resolved_mpv_command(args: list[str]) -> tuple[list[str], dict[str, str]]:
    cmd, env = _packagedCmd(args)
    mpv = cmd[0]
    if not Path(mpv).is_absolute():
        mpv = shutil.which(mpv)
        if mpv is None:
            pytest.skip("mpv not found")
        cmd[0] = mpv

    return cmd, env


def test_mpv_binary_runs():
    cmd, env = _resolved_mpv_command(["mpv"])
    result = subprocess.run(cmd + ["--version"], env=env, capture_output=True)
    assert result.returncode == 0, result.stderr.decode()


@pytest.fixture
def generated_wav(tmp_path: Path) -> Path:
    wav_path = tmp_path / "silence.wav"
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44_100)
        wav.writeframes(b"\0\0" * 4_410)
    return wav_path


def test_mpv_can_play_generated_wav(generated_wav: Path):
    cmd, env = _resolved_mpv_command(
        [
            "mpv",
            "--no-terminal",
            "--force-window=no",
            "--audio-display=no",
            "--keep-open=no",
            "--autoload-files=no",
            "--ao=null",
            "--vo=null",
            "--",
            str(generated_wav),
        ]
    )

    # anki-audio's mpv (the MSVC build) deadlocks during start-up now and
    # then, and the busier the machine, the more often. Windows x64 builds now
    # use the MinGW build instead (spec ui.audio-mingw-mpv), which did not
    # hang once in 40 tries with 14 cores busy; the tries stay for the other
    # platforms and for a pyenv built before that change. Measured on
    # 2026-09-22 on this Windows PC, with the MSVC build: the same command
    # 150 times on an idle machine always finished, median 251 ms; inside
    # the full qt suite it hung in 4 to 6 runs of 40; and these
    # tests alone, which never hung idle in 30 runs, hung in 12 of 40 with 14
    # cores kept busy. A hung mpv uses 78 ms of CPU, waits on its own
    # synchronisation objects with every thread (no LpcReply or LpcReceive, so
    # nothing outside the process), and never exits.
    #
    # A play that works takes a quarter of a second, so each try gets 5
    # seconds and there are three of them. That is a shorter wait than the one
    # 30-second try it replaces, and it tells a deadlock (one try hangs, the
    # next plays) apart from an mpv that cannot play the file at all (all
    # three fail the same way).
    failures = []
    for attempt in range(3):
        proc = subprocess.Popen(
            cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        try:
            _out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            failures.append(f"try {attempt + 1}: mpv did not exit within 5 s")
            continue
        if proc.returncode == 0:
            return
        failures.append(f"try {attempt + 1}: exit {proc.returncode}: {err.decode()}")
    raise AssertionError("mpv never played the file: " + "; ".join(failures))


def _mpv_manager(monkeypatch, tmp_path: Path) -> MpvManager:
    monkeypatch.setattr(
        MpvManager, "default_argv", MpvManager.default_argv + ["--ao=null", "--vo=null"]
    )
    mock_mw = MagicMock()
    mock_mw.taskman.run_in_background.side_effect = (
        lambda task, on_done=None, **kwargs: task()
    )
    monkeypatch.setattr(aqt, "mw", mock_mw)
    return MpvManager(tmp_path, tmp_path)


@pytest.mark.skipif(is_lin, reason="mpv is not bundled for Linux")
def test_mpvmanager_can_play_generated_wav(
    monkeypatch, tmp_path: Path, generated_wav: Path
):
    manager = _mpv_manager(monkeypatch, tmp_path)
    manager.play(SoundOrVideoTag(filename=str(generated_wav.name)), lambda _: None)


@pytest.mark.skipif(is_lin, reason="mpv is not bundled for Linux")
def test_mpv_replies_reach_the_thread_that_asked(
    monkeypatch, tmp_path: Path, generated_wav: Path
):
    manager = _mpv_manager(monkeypatch, tmp_path)
    try:
        replies: dict[str, object] = {}

        def ask_from_another_thread() -> None:
            for _ in range(20):
                replies["thread"] = manager.get_property("idle-active")

        thread = threading.Thread(target=ask_from_another_thread)
        thread.start()
        for _ in range(20):
            replies["main"] = manager.command(
                "loadfile", str(generated_wav), "replace", -1, "pause=yes"
            )
            # a pause between requests: the reply must still arrive
            time.sleep(0.05)
        thread.join(timeout=30)

        assert not thread.is_alive()
        assert replies["thread"] in (True, False)
        assert isinstance(replies["main"], dict)
        assert "playlist_entry_id" in replies["main"]
        assert str(manager.get_property("mpv-version")).startswith("mpv")
    finally:
        manager.close()


# Pins spec/ui.md#ui.audio-starts-off-main-thread
class _FakePlayer(aqt.sound.SoundOrVideoPlayer):
    def __init__(self) -> None:
        self.played: list[tuple[object, Callable[[], None]]] = []
        self.shut_down = False

    def play(self, tag, on_done) -> None:
        self.played.append((tag, on_done))

    def shutdown(self) -> None:
        self.shut_down = True


def _starting(monkeypatch, start: Callable[[], Any]) -> aqt.sound.StartingMpvPlayer:
    monkeypatch.setattr(aqt.sound.av_player, "players", [])
    monkeypatch.setattr(aqt.sound.av_player, "current_player", None)
    monkeypatch.setattr(aqt.sound, "mpvManager", None)
    taskman: Any = FakeTaskman()
    player = aqt.sound.StartingMpvPlayer(taskman, "base", "media", start=start)
    aqt.sound.av_player.players.append(player)
    return player


def test_setup_audio_does_not_wait_for_mpv(monkeypatch) -> None:
    release = threading.Event()
    started: list[object] = []

    class BlockingMpv(_FakePlayer):
        def __init__(self, base_folder: str, media_folder: str) -> None:
            super().__init__()
            release.wait(10)
            started.append(self)

    monkeypatch.setattr(aqt.sound, "MpvManager", BlockingMpv)
    monkeypatch.setattr(aqt.sound, "is_win", False)
    monkeypatch.setattr(aqt.sound, "is_mac", False)
    monkeypatch.setattr(aqt.sound.av_player, "players", [])
    before = time.perf_counter()
    taskman: Any = FakeTaskman()
    aqt.sound.setup_audio(taskman, "base", "media")
    assert time.perf_counter() - before < 1
    [standing_in] = aqt.sound.av_player.players
    assert isinstance(standing_in, aqt.sound.StartingMpvPlayer)
    release.set()
    standing_in.thread.join(10)
    assert aqt.sound.av_player.players == started


def test_a_sound_asked_for_while_mpv_starts_plays_when_it_is_ready(
    monkeypatch,
) -> None:
    release = threading.Event()
    mpv = _FakePlayer()
    starting = _starting(monkeypatch, lambda: release.wait(10) and mpv)
    tag = SoundOrVideoTag(filename="a.mp3")
    starting.begin()
    aqt.sound.av_player.play_tags([tag])
    assert aqt.sound.av_player.current_player is starting
    release.set()
    starting.thread.join(10)
    assert [played for played, _ in mpv.played] == [tag]
    assert aqt.sound.av_player.current_player is mpv
    assert aqt.sound.av_player.players == [mpv]


def test_mpv_that_cannot_start_falls_back_to_mplayer(monkeypatch) -> None:
    def fail() -> object:
        raise aqt.mpv.MPVProcessError("unable to start process")

    starting = _starting(monkeypatch, fail)
    video = _FakePlayer()
    starting.video_player = video
    aqt.sound.av_player.players.append(video)
    starting.begin()
    starting.thread.join(10)
    [fallback] = aqt.sound.av_player.players
    assert isinstance(fallback, aqt.sound.SimpleMplayerSlaveModePlayer)


def test_a_stopped_sound_does_not_play_when_mpv_is_ready(monkeypatch) -> None:
    release = threading.Event()
    mpv = _FakePlayer()
    starting = _starting(monkeypatch, lambda: release.wait(10) and mpv)
    done: list[int] = []
    starting.play(SoundOrVideoTag(filename="a.mp3"), lambda: done.append(1))
    starting.stop()
    assert done == [1]
    starting.begin()
    release.set()
    starting.thread.join(10)
    assert mpv.played == []


def test_mpv_that_is_ready_after_shutdown_is_closed(monkeypatch) -> None:
    release = threading.Event()
    mpv = _FakePlayer()
    starting = _starting(monkeypatch, lambda: release.wait(10) and mpv)
    starting.begin()
    aqt.sound.av_player.shutdown()
    release.set()
    starting.thread.join(10)
    assert mpv.shut_down
    assert aqt.sound.av_player.players == []


# Pins spec/ui.md#ui.audio-mingw-mpv: the built environment's mpv is the
# MinGW build, which brings its own C++ runtime; the MSVC build is one file.
@pytest.mark.skipif(
    sys.platform != "win32" or platform.machine() != "AMD64",
    reason="the build adds the MinGW mpv on Windows x64 only",
)
def test_the_built_environment_has_the_mingw_mpv() -> None:
    anki_audio = pytest.importorskip("anki_audio")
    mingw = Path(anki_audio.__file__).parent / "mingw"

    assert (mingw / "libstdc++-6.dll").exists()
    assert (mingw / "libwinpthread-1.dll").exists()
    assert _packagedCmd(["mpv"])[0][0] == str(mingw / "mpv.exe")


# Pins spec/ui.md#ui.audio-mingw-mpv
@pytest.mark.parametrize("with_mingw", [True, False])
def test_packaged_mpv_prefers_the_mingw_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_mingw: bool
) -> None:
    audio_dir = tmp_path / "anki_audio"
    audio_dir.mkdir()
    (audio_dir / "mpv.exe").touch()
    (audio_dir / "lame.exe").touch()
    if with_mingw:
        (audio_dir / "mingw").mkdir()
        (audio_dir / "mingw" / "mpv.exe").touch()
    fake = MagicMock(__file__=str(audio_dir / "__init__.py"))
    monkeypatch.setitem(sys.modules, "anki_audio", fake)
    monkeypatch.setattr(aqt.sound, "is_win", True)
    monkeypatch.setattr(aqt.sound, "is_mac", False)

    mpv = _packagedCmd(["mpv", "--idle"])[0]
    lame = _packagedCmd(["lame"])[0]

    mpv_path = audio_dir / "mingw" / "mpv.exe" if with_mingw else audio_dir / "mpv.exe"
    assert mpv == [str(mpv_path), "--idle"]
    # lame has no MinGW copy and stays anki-audio's
    assert lame == [str(audio_dir / "lame.exe")]


# Pins spec/ui.md#ui.audio-starts-off-main-thread: mpv started on a thread of
# its own sets itself up there, and asks the task manager (which takes work
# from the main thread only, and writes to stderr otherwise) for nothing.
@pytest.mark.skipif(is_lin, reason="mpv is not bundled for Linux")
def test_mpv_started_off_the_main_thread_sets_itself_up_there(
    monkeypatch, tmp_path: Path
) -> None:
    asked: list[str] = []
    mock_mw = MagicMock()
    mock_mw.taskman.run_in_background.side_effect = (
        lambda task, on_done=None, **kwargs: asked.append(
            threading.current_thread().name
        )
    )
    monkeypatch.setattr(aqt, "mw", mock_mw)
    made: list[MpvManager] = []
    thread = threading.Thread(
        target=lambda: made.append(MpvManager(str(tmp_path), str(tmp_path))),
        name="mpv-start",
    )
    thread.start()
    thread.join(30)
    [manager] = made
    try:
        assert asked == []
        # on_init ran before the constructor returned: a sound that waited
        # for mpv can be played at once
        assert manager.mpv_version is not None
        assert manager._callbacks_initialized
    finally:
        manager.close()


def test_anki_sound_compat_export_leaves_dunder_attributes_alone() -> None:
    import anki.sound

    # The compatibility export copies aqt.sound's names into anki.sound, but
    # must not overwrite the module's own metadata (``__name__``, ``__file__``,
    # ``__spec__``, ...), or reloading/introspecting anki.sound breaks.
    assert anki.sound.__name__ == "anki.sound"
    assert anki.sound.__package__ == "anki"
    assert anki.sound.__spec__ is not None
    assert anki.sound.__spec__.name == "anki.sound"
    assert Path(anki.sound.__file__ or "").parts[-2:] == ("anki", "sound.py")

    # Regular (including single-underscore) names are still exported.
    assert anki.sound.play is aqt.sound.play
    assert anki.sound._player is aqt.sound._player
    assert anki.sound.SoundOrVideoTag is aqt.sound.SoundOrVideoTag


def test_anki_sound_can_be_reloaded() -> None:
    # Run in a fresh process so the reload cannot disturb tests sharing the
    # already-imported module.
    code = (
        "import importlib, aqt.sound, anki.sound; "
        "m = importlib.reload(anki.sound); "
        "assert m.__name__ == 'anki.sound' and m.__spec__.name == 'anki.sound'"
    )
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
