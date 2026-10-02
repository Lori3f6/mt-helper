"""Read torrent identities and declared file lengths without re-encoding info."""

from __future__ import annotations

import hashlib

from ..errors import ApiError


def _read_info(content: bytes) -> tuple[dict, bytes]:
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
        return info, info_bytes
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise ApiError("下载内容不是有效的种子文件，无法读取种子哈希") from exc


def torrent_info_hashes(content: bytes) -> set[str]:
    info, info_bytes = _read_info(content)
    hashes = set()
    if info.get(b"meta version") != 2 or b"pieces" in info:
        hashes.add(hashlib.sha1(info_bytes).hexdigest())
    if info.get(b"meta version") == 2:
        v2_hash = hashlib.sha256(info_bytes).hexdigest()
        hashes.update((v2_hash, v2_hash[:40]))
    return hashes


def torrent_size_bytes(content: bytes) -> int:
    """Return a conservative total for v1, v2 and hybrid torrent payloads.

    Hybrid torrents may include v1 padding files. Taking the larger declaration
    avoids under-reserving and does not count their v1/v2 representations twice.
    """
    info, _ = _read_info(content)

    def length(value) -> int:
        if not isinstance(value, int) or value < 0:
            raise ValueError("invalid file length")
        return value

    def tree_size(tree, depth=0) -> int:
        if not isinstance(tree, dict) or depth > 64:
            raise ValueError("invalid file tree")
        total = 0
        for name, node in tree.items():
            if name == b"":
                if not depth or len(tree) != 1 or not isinstance(node, dict):
                    raise ValueError("invalid file entry")
                total += length(node[b"length"])
            else:
                total += tree_size(node, depth + 1)
        return total

    try:
        sizes = []
        if b"length" in info:
            if b"files" in info:
                raise ValueError("ambiguous v1 file layout")
            sizes.append(length(info[b"length"]))
        if b"files" in info:
            files = info[b"files"]
            if not isinstance(files, list) or not files:
                raise ValueError("missing v1 files")
            sizes.append(sum(length(item[b"length"]) for item in files))
        if info.get(b"meta version") == 2:
            sizes.append(tree_size(info[b"file tree"]))
        if not sizes or max(sizes) <= 0:
            raise ValueError("missing file lengths")
        return max(sizes)
    except (ValueError, KeyError, TypeError) as exc:
        raise ApiError("种子文件没有有效的文件大小，无法预留下载空间") from exc
