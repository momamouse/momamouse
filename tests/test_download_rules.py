"""Tests for the VIP/freeleech rules"""
import pytest

import search_rows
from download_clients import (TorrentRequestError, combine_torrent_status, deluge_state, plan_download,
                              qbittorrent_state, torrent_info, transmission_state)


def row(**flags):
    return {"id": "1", "dl": "abcdefgh12", "free": 0, "vip": 0, "fl_vip": 0, "personal_freeleech": 0, **flags}


def test_vip_torrent_refused_for_non_vip_account():
    with pytest.raises(TorrentRequestError) as e:
        plan_download(1, None, False, False, row(vip=1), account_vip=False)
    assert e.value.code == "VIP_ONLY" and e.value.status == 403


def test_vip_torrent_allowed_and_free_for_vip_account():
    assert plan_download(1, None, False, True, row(vip=1), account_vip=True) == \
        {"free": True, "vip": True, "use_wedge": False}


def test_vip_check_skipped_when_account_status_unknown():
    assert plan_download(1, None, False, False, row(vip=1), account_vip=None)["vip"] is True


def test_freeleech_only_refuses_non_free():
    with pytest.raises(TorrentRequestError) as e:
        plan_download(1, None, False, True, row(), account_vip=False)
    assert e.value.code == "NOT_FREELEECH"


def test_freeleech_only_refuses_when_unknown():
    with pytest.raises(TorrentRequestError) as e:
        plan_download(1, None, False, True, None, account_vip=None)
    assert e.value.code == "FREELEECH_UNKNOWN"


def test_freeleech_only_with_wedge_is_allowed():
    assert plan_download(1, None, True, True, row(), account_vip=False) == \
        {"free": True, "vip": False, "use_wedge": True}


def test_no_wedge_spent_on_free_torrent():
    assert plan_download(1, None, True, False, row(free=1), account_vip=False)["use_wedge"] is False
    assert plan_download(1, None, True, False, row(personal_freeleech=1), account_vip=False)["use_wedge"] is False


def test_unknown_row_skips_checks():
    assert plan_download(1, None, False, False, None, account_vip=False) == {"free": None, "vip": None, "use_wedge": False}


def test_search_rows_lookup_by_id_and_dl(monkeypatch):
    monkeypatch.setattr(search_rows, "_from_query_cache", lambda tid, dl: None)
    search_rows.clear()
    search_rows.remember([{"id": 99, "dl": "zzzzzzzz12", "free": "1", "vip": "0", "title": "X"}])
    assert search_rows.lookup(tid=99)["dl"] == "zzzzzzzz12"
    assert search_rows.lookup(dl="zzzzzzzz12")["id"] == 99
    assert search_rows.lookup(tid=100) is None
    assert search_rows.flag(search_rows.lookup(tid=99), "free") is True


@pytest.mark.parametrize("state,progress,expected", [
    ("downloading", 0.3, "downloading"), ("stalledDL", 0.3, "downloading"), ("uploading", 1, "seeding"),
    ("stalledUP", 1, "seeding"), ("pausedUP", 1, "paused"), ("stoppedDL", 0.2, "paused"),
    ("error", 0.5, "failed"), ("missingFiles", 1, "failed"), ("weird", 0, "unknown"),
])
def test_qbittorrent_states(state, progress, expected):
    assert qbittorrent_state(state, progress) == expected


@pytest.mark.parametrize("status,progress,error,expected", [
    ("downloading", 0.5, False, "downloading"), ("seeding", 1, False, "seeding"), ("stopped", 1, False, "paused"),
    (6, 1, False, "seeding"), (4, 0.2, False, "downloading"), ("seeding", 1, True, "failed"),
])
def test_transmission_states(status, progress, error, expected):
    assert transmission_state(status, progress, error) == expected


def test_deluge_states():
    assert deluge_state("Downloading", 0.1) == "downloading"
    assert deluge_state("Seeding", 1) == "seeding"
    assert deluge_state("Error", 0.1) == "failed"


def test_status_transferring_when_complete_and_queued():
    info = torrent_info("seeding", 1.0, None, 100, "x")
    status = combine_torrent_status(info, {"transfer_status": "pending", "transferred_files": []})
    assert status["state"] == "transferring" and status["transfer"] == "pending"


def test_status_transferred():
    info = torrent_info("seeding", 1.0, None, 100, "x")
    status = combine_torrent_status(info, {"transfer_status": "transferred", "transferred_files": ["a.epub"]})
    assert status["state"] == "transferred" and status["transferred_files"] == ["a.epub"]


def test_status_failed_transfer_reports_error():
    status = combine_torrent_status(None, {"transfer_status": "failed", "error_message": "mp3 only",
                                           "transferred_files": []})
    assert status == {**status, "state": "failed", "error": "mp3 only", "transfer": "failed"}


def test_status_without_import_queue():
    status = combine_torrent_status(torrent_info("downloading", 0.5, 60, 100, "x"), None)
    assert status["state"] == "downloading" and status["transfer"] is None and status["eta_seconds"] == 60


def test_status_unknown_when_client_unreachable():
    status = combine_torrent_status(None, None, "Could not reach the download client: boom")
    assert status["state"] == "unknown" and "boom" in status["error"]
