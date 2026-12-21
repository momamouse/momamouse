import hashlib

import pytest

from torrent_file import BencodeError, decode, infohash, info_bytes, torrent_name


def bencode(value) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = sorted((k.encode() if isinstance(k, str) else k, v) for k, v in value.items())
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(value)


INFO = {"name": "Some Book", "piece length": 16384, "pieces": b"\x01" * 20, "length": 12345}
TORRENT = bencode({"announce": "https://t.myanonamouse.net/tracker.php/x/announce",
                   "creation date": 1700000000, "info": INFO})


def test_infohash_is_sha1_of_the_info_dict():
    assert infohash(TORRENT) == hashlib.sha1(bencode(INFO)).hexdigest()


def test_infohash_uses_the_raw_bytes_even_when_not_canonical():
    # keys out of order so re-encoding would change the hash
    raw_info = b"d6:lengthi5e4:name1:x12:piece lengthi16384e6:pieces20:" + b"\x02" * 20 + b"e"
    unsorted_info = b"d4:name1:x6:lengthi5e12:piece lengthi16384e6:pieces20:" + b"\x02" * 20 + b"e"
    torrent = b"d8:announce3:abc4:info" + unsorted_info + b"e"
    assert info_bytes(torrent) == unsorted_info
    assert infohash(torrent) == hashlib.sha1(unsorted_info).hexdigest()
    assert infohash(torrent) != hashlib.sha1(raw_info).hexdigest()


def test_infohash_is_lowercase_hex():
    h = infohash(TORRENT)
    assert len(h) == 40 and h == h.lower()


def test_torrent_name():
    assert torrent_name(TORRENT) == "Some Book"


def test_decode_values():
    assert decode(b"d1:ai-3e1:bl1:xi0eee") == {b"a": -3, b"b": [b"x", 0]}


@pytest.mark.parametrize("bad", [
    b"", b"<html>login</html>", b"d4:infoi1ee", b"d8:announce3:abce", b"d4:info", b"i03e", b"i-0e",
    b"d4:infod4:name5:abce", b"5:abc",
])
def test_malformed_torrents_raise(bad):
    with pytest.raises(BencodeError):
        infohash(bad) if bad.startswith(b"d") or not bad else decode(bad)


def test_trailing_data_rejected():
    with pytest.raises(BencodeError):
        decode(b"i1ei2e")
