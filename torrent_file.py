import hashlib


class BencodeError(ValueError):
    pass


def _decode(data: bytes, i: int, depth: int = 0):
    """Decodes one value at data[i], returns (value, next index)"""
    if depth > 64:
        raise BencodeError("bencode nested too deeply")
    if i >= len(data):
        raise BencodeError("unexpected end of data")
    c = data[i:i + 1]
    if c == b"i":
        end = data.index(b"e", i)
        raw = data[i + 1:end]
        if not raw or raw == b"-" or (raw.startswith(b"0") and raw != b"0") or raw.startswith(b"-0"):
            raise BencodeError(f"invalid integer {raw!r}")
        try:
            return int(raw), end + 1
        except ValueError:
            raise BencodeError(f"invalid integer {raw!r}") from None
    if c == b"l":
        i += 1
        items = []
        while data[i:i + 1] != b"e":
            value, i = _decode(data, i, depth + 1)
            items.append(value)
        return items, i + 1
    if c == b"d":
        i += 1
        result = {}
        while data[i:i + 1] != b"e":
            key, i = _decode_string(data, i)
            value, i = _decode(data, i, depth + 1)
            result[key] = value
        return result, i + 1
    if c.isdigit():
        return _decode_string(data, i)
    raise BencodeError(f"unexpected byte {c!r} at offset {i}")


def _decode_string(data: bytes, i: int):
    colon = data.find(b":", i)
    if colon == -1 or not data[i:colon].isdigit():
        raise BencodeError(f"invalid string length at offset {i}")
    length = int(data[i:colon])
    start = colon + 1
    end = start + length
    if end > len(data):
        raise BencodeError("string runs past end of data")
    return data[start:end], end


def decode(data: bytes):
    """Decodes a bencoded value"""
    try:
        value, end = _decode(data, 0)
    except (IndexError, ValueError) as e:
        if isinstance(e, BencodeError):
            raise
        raise BencodeError(str(e)) from None
    if end != len(data):
        raise BencodeError("trailing data after bencoded value")
    return value


def info_bytes(torrent: bytes) -> bytes:
    """Raw bytes of the info dictionary"""
    if not torrent.startswith(b"d"):
        raise BencodeError("a .torrent file must be a bencoded dictionary")
    try:
        i = 1
        while torrent[i:i + 1] != b"e":
            key, i = _decode_string(torrent, i)
            start = i
            value, i = _decode(torrent, i)
            if key == b"info":
                if not isinstance(value, dict):
                    raise BencodeError("info is not a dictionary")
                return torrent[start:i]
    except BencodeError:
        raise
    except (IndexError, ValueError) as e:
        raise BencodeError(str(e)) from None
    raise BencodeError("no info dictionary in torrent")


def infohash(torrent: bytes) -> str:
    """v1 infohash of the torrent"""
    return hashlib.sha1(info_bytes(torrent)).hexdigest()


def torrent_name(torrent: bytes) -> str | None:
    """Torrent name from the info dict"""
    try:
        info = decode(info_bytes(torrent))
    except BencodeError:
        return None
    name = info.get(b"name.utf-8") or info.get(b"name")
    return name.decode("utf-8", "replace") if isinstance(name, bytes) else None
