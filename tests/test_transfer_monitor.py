"""Tests for picking & copying the file to import"""

import os

import pytest

import transfer_monitor as monitor


def make(path, size=10):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    return str(path)


@pytest.mark.parametrize("files,expected", [
    (["b.pdf", "b.mobi", "b.azw3", "b.epub"], "b.epub"),
    (["b.pdf", "b.mobi", "b.azw3"], "b.azw3"),
    (["b.pdf", "b.mobi"], "b.mobi"),
    (["b.cbr", "b.pdf", "b.fb2"], "b.pdf"),
    (["b.cbr", "b.fb2", "b.cbz"], "b.fb2"),
    (["b.cbr", "b.cbz"], "b.cbz"),
    (["b.cbr", "cover.jpg"], "b.cbr"),
    (["a.m4b", "cover.jpg", "info.nfo"], "a.m4b"),
    (["a.mp4", "a.m4a"], "a.m4a"),
    (["a.m4b", "b.EPUB"], "b.EPUB"),
])
def test_pick_priority(tmp_path, files, expected):
    for name in files:
        make(tmp_path / "t" / "sub" / name)
    assert os.path.basename(monitor.pick_book_file(str(tmp_path / "t"))) == expected


def test_pick_largest_of_best_format(tmp_path):
    make(tmp_path / "t" / "small.epub", 5)
    make(tmp_path / "t" / "big.epub", 50)
    assert monitor.pick_book_file(str(tmp_path / "t")).endswith("big.epub")


def test_single_file_torrent(tmp_path):
    path = make(tmp_path / "book.epub")
    assert monitor.pick_book_file(path) == path


def test_mp3_only_fails_clearly(tmp_path):
    for i in range(3):
        make(tmp_path / "t" / f"{i}.mp3")
    with pytest.raises(monitor.UnsupportedTorrentError, match=r"3 \.mp3"):
        monitor.pick_book_file(str(tmp_path / "t"))


def test_multi_part_m4b_fails(tmp_path):
    make(tmp_path / "t" / "1.m4b")
    make(tmp_path / "t" / "2.m4b")
    with pytest.raises(monitor.UnsupportedTorrentError, match="split"):
        monitor.pick_book_file(str(tmp_path / "t"))


TRANSFER = {"torrent_hash": "ab" * 20, "client_ref": "req-1", "mam_torrent_id": "123"}


def test_copy_keeps_source_and_writes_nothing_else(tmp_path):
    src = make(tmp_path / "torrents" / "Book" / "Book.epub", 100)
    ingest = tmp_path / "ingest"
    final = monitor.copy_to_ingest(src, str(ingest), TRANSFER)

    assert final == str(ingest / "Book.epub")
    assert os.path.exists(src), "source must stay so the torrent keeps seeding"
    assert os.listdir(ingest) == ["Book.epub"]


def test_existing_name_gets_hash_suffix(tmp_path):
    src = make(tmp_path / "Book.epub")
    ingest = tmp_path / "ingest"
    make(ingest / "Book.epub")
    final = monitor.copy_to_ingest(src, str(ingest), TRANSFER)
    assert os.path.basename(final) == "Book (abababab).epub"


def test_failed_copy_leaves_no_part_file(tmp_path, monkeypatch):
    src = make(tmp_path / "Book.epub")
    ingest = tmp_path / "ingest"

    def broken_copy(a, b):
        with open(b, "w") as f:
            f.write("half")
        raise OSError("disk full")

    monkeypatch.setattr(monitor.shutil, "copy2", broken_copy)
    with pytest.raises(OSError):
        monitor.copy_to_ingest(src, str(ingest), TRANSFER)
    assert os.listdir(ingest) == []
