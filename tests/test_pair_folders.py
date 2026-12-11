"""Portrait pairs from the same folder only (issue #26)."""

import pytest
from PIL import Image

from picframe3.library.db import Library
from picframe3.library.playlist import Playlist
from picframe3.library.scanner import Scanner


@pytest.fixture
def trips(tmp_path):
    """Three folders: two upright pictures each in A and B, one in C, plus a
    landscape picture in A."""
    root = tmp_path / "pictures"
    layout = {"A": ["a1", "a2"], "B": ["b1", "b2"], "C": ["c1"]}
    for folder, names in layout.items():
        (root / folder).mkdir(parents=True)
        for name in names:
            Image.new("RGB", (60, 90), (90, 90, 90)).save(root / folder / f"{name}.jpg")
    Image.new("RGB", (90, 60), (90, 90, 90)).save(root / "A" / "a_wide.jpg")
    db = Library(str(tmp_path / "library.db3"))
    Scanner(db, [str(root)]).scan()
    yield db
    db.close()


def _folder(rec):
    return rec.folder.rsplit("/", 1)[-1]


def _play_round(playlist):
    groups = []
    while playlist.remaining:
        groups.append(playlist.next())
    return groups


@pytest.mark.parametrize("round_no", range(1, 9))
def test_pairs_come_from_one_folder_and_every_picture_still_has_its_turn(trips, round_no):
    playlist = Playlist(trips, order="shuffle", portrait_pairs=True,
                        pairs_same_folder=True, persist=False)
    playlist._round = round_no            # several different shuffles
    playlist.refresh()
    groups = _play_round(playlist)
    shown = [r.id for g in groups for r in g]
    assert sorted(shown) == sorted(playlist._ids), "each picture exactly once"
    pairs = [g for g in groups if len(g) == 2]
    for a, b in pairs:
        assert _folder(a) == _folder(b)
        assert a.is_portrait and b.is_portrait
    # A and B each have two upright pictures, so both always make a pair;
    # C's single one is always shown alone.
    assert sorted(_folder(g[0]) for g in pairs) == ["A", "B"]
    assert [len(g) for g in groups if _folder(g[0]) == "C"] == [1]


def test_peek_names_the_same_pair_as_next_and_changes_nothing(trips):
    for round_no in range(1, 9):
        playlist = Playlist(trips, order="shuffle", portrait_pairs=True,
                            pairs_same_folder=True, persist=False)
        playlist._round = round_no
        playlist.refresh()
        while playlist.remaining:
            before = (list(playlist._ids), playlist._pos)
            peeked = [r.id for r in playlist.peek()]
            assert (playlist._ids, playlist._pos) == before
            assert [r.id for r in playlist.next()] == peeked


def test_off_by_default_pairs_any_two_neighbours(trips):
    # Ordered by name the upright pictures run a1 a2 b1 b2 c1 (a_wide comes
    # between a2 and b1), so the old rule pairs a1+a2 and b1+b2 anyway; c1
    # finds no neighbour.  With shuffles the old rule mixes folders, which is
    # the behaviour kept for everyone who does not switch this on.
    playlist = Playlist(trips, order="name", portrait_pairs=True, persist=False)
    assert playlist.pairs_same_folder is False
    mixed = False
    for round_no in range(1, 30):
        playlist = Playlist(trips, order="shuffle", portrait_pairs=True, persist=False)
        playlist._round = round_no
        playlist.refresh()
        for g in _play_round(playlist):
            if len(g) == 2 and _folder(g[0]) != _folder(g[1]):
                mixed = True
    assert mixed


def test_without_portrait_pairs_the_option_does_nothing(trips):
    playlist = Playlist(trips, order="name", portrait_pairs=False,
                        pairs_same_folder=True, persist=False)
    assert all(len(g) == 1 for g in _play_round(playlist))


def test_a_picture_jumped_to_still_finds_its_partner(trips):
    playlist = Playlist(trips, order="shuffle", portrait_pairs=True,
                        pairs_same_folder=True, persist=False)
    b1 = next(r for r in (trips.get(i) for i in playlist._ids) if r.basename == "b1.jpg")
    group = playlist.jump_to(b1.id)
    assert sorted(r.basename for r in group) == ["b1.jpg", "b2.jpg"]


def test_the_setting_exists_and_is_off():
    from picframe3.config import SlideshowConfig

    assert SlideshowConfig().portrait_pairs_same_folder is False
