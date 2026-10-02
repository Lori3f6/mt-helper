"""Read torrent identities from the original bencoded info dictionary."""

from __future__ import annotations

import hashlib

from ..errors import ApiError


def torrent_info_hashes(content: bytes) -> set[str]:
    info_bytes = None

    def read(pos: int, depth: int = 0):
        nonlocal info_bytes
        if pos >= len(content) or depth > 64:
            raise ValueError("invalid bencode")
        marker = content[pos:pos + 1]
        if marker == b"i":
            end = content.index(b"e", pos + 1)
            return int(content[pos + 1:end]), end + 1
        if marker in {b"d", b"l"}:
            result = {} if marker == b"d" else []
            pos += 1
            while content[pos:pos + 1] != b"e":
                item, pos = read(pos, depth + 1)
                if marker == b"l":
                    result.append(item)
                    continue
                if not isinstance(item, bytes) or item in result:
                    raise ValueError("invalid dictionary key")
                start = pos
                value, pos = read(pos, depth + 1)
                result[item] = value
                if depth == 0 and item == b"info":
                    info_bytes = content[start:pos]
            return result, pos + 1
        colon = content.index(b":", pos)
        length = int(content[pos:colon])
        start = colon + 1
        if length < 0 or start + length > len(content):
            raise ValueError("invalid string length")
        return content[start:start + length], start + length

    try:
        metadata, end = read(0)
        info = metadata[b"info"]
        if end != len(content) or not isinstance(info, dict) or not info_bytes:
            raise ValueError("missing info dictionary")
        hashes = set()
        if info.get(b"meta version") != 2 or b"pieces" in info:
            hashes.add(hashlib.sha1(info_bytes).hexdigest())
        if info.get(b"meta version") == 2:
            v2_hash = hashlib.sha256(info_bytes).hexdigest()
            hashes.update((v2_hash, v2_hash[:40]))
        return hashes
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise ApiError("下载内容不是有效的种子文件，无法读取种子哈希") from exc
