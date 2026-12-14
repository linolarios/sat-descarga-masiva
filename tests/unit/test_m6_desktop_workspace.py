"""M6-DESKTOP-UI: the launch's retained originals have one owner and one lifecycle.

The Process flow keeps what it read — the constancia, the raw package, the extracted XML —
in a directory. Before this, ``build_screen_provider()`` created one per launch with
``mkdtemp`` and nothing ever removed it: every window, every dev-server run and every test
left a ``sat-desktop-source-*`` in ``/tmp`` for the life of the machine.

``SourceWorkspace`` is the owner. It creates the directory (``create``), or borrows one a
caller owns (``at``), and it is the only thing that removes it. ``DesktopScreenProvider``
attaches it to the launch and closes it, *after* the operation thread is done — a run that
is still reading the package must not have it deleted underneath — and the composition root
closes the provider in a ``finally``, so an exception in the window's loop cleans up too.
"""

from __future__ import annotations

import tempfile
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition import desktop as root
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    SourceWorkspace,
    build_screen_provider,
)
from support import launches
from support.installation import build_installation, seed_launch

PERIOD = Period(2026, 11)


def _launch_dirs() -> set[Path]:
    """The launch workspaces that exist right now, under *this test's* root (§6a, hermeticity).

    The suite points ``SourceWorkspace.create()`` at a per-test directory
    (``tests/conftest.launch_workspace_is_hermetic``); scanning global ``/tmp`` here would
    answer for the machine instead of for the launch, and would fail on another test's
    leftovers.
    """
    return launches.launch_directories()


def test_the_suite_keeps_a_launch_out_of_the_shared_temp_directory() -> None:
    """The hermeticity every other test relies on, pinned where it can be seen.

    ``SourceWorkspace.create()`` is an ``mkdtemp``: unless the suite points it somewhere it
    owns, every launch a test builds lands in the shared system temp directory, where one
    test's leftovers are visible to another's — and to every other process on the machine.
    This asserts the two halves that matter: the directory is created under the base the
    fixture chose, and the guard's scan therefore sees *this* test's launches and no one else's.
    """
    system_temp = Path(tempfile.gettempdir())
    root = launches.launch_root()
    assert root != system_temp, "the suite must not point launches at the shared temp directory"

    workspace = SourceWorkspace.create()
    try:
        assert workspace.path.parent == root
        assert workspace.owned is True
        assert workspace.path in _launch_dirs(), "the guard sees this test's own launch"
    finally:
        assert workspace.close() is True
    assert _launch_dirs() == set(), "and only its own: closing leaves the root empty"


def _settle(provider: DesktopScreenProvider, *, limit: float = 10.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the operation never finished")
        time.sleep(0.005)


# --- the owner ---------------------------------------------------------------


def test_a_created_workspace_is_removed_by_its_owner_and_only_once() -> None:
    workspace = SourceWorkspace.create()
    path = workspace.path

    assert path.is_dir(), "create() makes the directory before anything writes into it"
    assert workspace.owned is True

    assert workspace.close() is True
    assert not path.exists()
    assert workspace.close() is True, "closing twice is what a signal after a return looks like"


def test_a_borrowed_workspace_is_never_removed(tmp_path: Path) -> None:
    """A directory this object did not create is not its to delete — a test's, or a person's."""
    borrowed = tmp_path / "mine"
    borrowed.mkdir()
    (borrowed / "keep.txt").write_text("acá está lo mío", encoding="utf-8")
    workspace = SourceWorkspace.at(borrowed)

    assert workspace.owned is False
    assert workspace.close() is True, "nothing remains that it was responsible for"
    assert (borrowed / "keep.txt").read_text(encoding="utf-8") == "acá está lo mío"


def test_a_workspace_left_through_an_exception_is_still_removed() -> None:
    with pytest.raises(RuntimeError), SourceWorkspace.create() as workspace:
        path = workspace.path
        assert path.is_dir()
        raise RuntimeError("the window died")

    assert not path.exists()


# --- the provider is the launch ----------------------------------------------


def test_a_launch_that_owns_its_directory_removes_it_on_close(tmp_path: Path) -> None:
    provider = build_screen_provider(
        data_root=build_installation(tmp_path), selected_client="AAA010101AAA"
    )
    seed_launch(provider)

    workspace = provider.workspace
    assert workspace is not None and workspace.owned is True
    path = workspace.path
    assert path.is_dir()

    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    assert started.accepted is True
    _settle(provider)
    assert path.is_dir(), "the launch's own directory lives as long as the launch"

    assert provider.close() is True
    assert not path.exists()
    assert provider.close() is True


def test_a_launch_that_was_given_a_directory_leaves_it_alone(tmp_path: Path) -> None:
    workdir = tmp_path / "source"
    provider = build_screen_provider(workdir=workdir)

    workspace = provider.workspace
    assert workspace is not None and workspace.owned is False

    assert provider.close() is True
    assert workdir.is_dir(), "the caller's directory survives the launch"


class _BlockedProcess:
    """An orchestrator stand-in whose one run waits until the test lets it go."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, *_args: object, **_kwargs: object) -> object:
        self.started.set()
        assert self.release.wait(timeout=10), "the test never released the run"
        raise RuntimeError("the window closed under the run")


def test_close_never_deletes_a_package_an_operation_is_still_reading(tmp_path: Path) -> None:
    """The wait comes first: files a live run needs are not removed, even at shutdown."""
    blocked = _BlockedProcess()
    provider = build_screen_provider(
        process=cast(Any, blocked),
        data_root=build_installation(tmp_path),
        selected_client="AAA010101AAA",
    )
    seed_launch(provider)
    workspace = provider.workspace
    assert workspace is not None
    path = workspace.path

    assert provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD).accepted is True
    assert blocked.started.wait(timeout=5), "the run never started"

    assert provider.close(timeout=0.05) is False, "a live run keeps the directory"
    assert path.is_dir()

    blocked.release.set()
    assert provider.close(timeout=5) is True
    assert not path.exists(), "once the run is done, the launch's directory goes"


# --- the entry point owns the launch ----------------------------------------


def test_the_window_has_its_directory_and_gives_it_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _launch_dirs()
    seen: list[bool] = []

    def fake_run(*_args: object, **_kwargs: object) -> int:
        seen.extend(path.is_dir() for path in _launch_dirs() - before)
        return 0

    monkeypatch.setattr(root.host, "run", fake_run)

    assert root.main([]) == 0

    assert seen == [True], "the launch's directory exists while the window is open"
    assert _launch_dirs() - before == set(), "and it is gone when the window closes"


def test_a_window_that_raises_still_gives_the_directory_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _launch_dirs()

    def fake_run(*_args: object, **_kwargs: object) -> int:
        raise RuntimeError("the toolkit died with the window")

    monkeypatch.setattr(root.host, "run", fake_run)

    with pytest.raises(RuntimeError):
        root.main([])

    assert _launch_dirs() - before == set(), "an exceptional shutdown cleans up too"
