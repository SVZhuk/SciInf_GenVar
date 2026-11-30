"""Helpers shared by the file parsers: filename check and streaming a file as lines."""

import codecs
import zlib
from collections.abc import Iterator
from functools import partial
from itertools import chain
from typing import BinaryIO

from app.core.exceptions import InvalidFileFormatError, InvalidFilenameError

MAX_FILENAME_LENGTH = 255
CHUNK_BYTES = 1024 * 1024
GZIP_MAGIC = b"\x1f\x8b"
GZIP_WBITS = zlib.MAX_WBITS | 16  # expect a gzip header and trailer


def file_extension(filename: str, allowed: tuple[str, ...]) -> str:
    """Return the allowed extension the filename ends with (case-insensitive)."""
    lower = filename.lower()
    extension = next((ext for ext in allowed if lower.endswith(ext)), None)
    if extension is None or len(filename) > MAX_FILENAME_LENGTH:
        raise InvalidFilenameError(allowed, MAX_FILENAME_LENGTH)
    return extension


def iter_lines(stream: BinaryIO, gzipped: bool, max_bytes: int) -> Iterator[str]:
    """Yield the lines of a UTF-8 file, gunzipping first when needed; holds one chunk at a time."""
    chunks: Iterator[bytes] = iter(partial(stream.read, CHUNK_BYTES), b"")
    if gzipped:
        chunks = _gunzip(chunks, max_bytes)
    decoder = codecs.getincrementaldecoder("utf-8-sig")()  # drops a BOM written by Windows tools
    pending: list[
        str
    ] = []  # pieces of an unfinished line; joined once, so a long line stays linear
    for chunk in chunks:
        if b"\x00" in chunk:
            raise InvalidFileFormatError("file contains NUL bytes")
        # Only LF and CRLF end a line; str.splitlines also splits on form feed, U+2028 and others.
        *lines, rest = _decode(decoder, chunk).split("\n")
        if lines:
            lines[0] = "".join(pending) + lines[0]
            pending.clear()
            yield from (line.removesuffix("\r") for line in lines)
        pending.append(rest)
    last = "".join(pending) + _decode(decoder, b"", final=True)
    if last:
        yield last.removesuffix("\r")


def _decode(decoder: codecs.IncrementalDecoder, chunk: bytes, final: bool = False) -> str:
    try:
        return decoder.decode(chunk, final)
    except UnicodeDecodeError as exc:
        raise InvalidFileFormatError("file is not UTF-8 text") from exc


def _gunzip(chunks: Iterator[bytes], max_bytes: int) -> Iterator[bytes]:
    """Decompress at most max_bytes in all, so a small gzip bomb cannot exhaust memory.

    bgzip, the usual VCF compressor, writes many gzip members back to back; read them all.
    Zero bytes after the last member are padding (like gzip -d, ignore them).
    """
    first = next(chunks, b"")
    if not first.startswith(GZIP_MAGIC):
        raise InvalidFileFormatError("file ends with .gz but is not gzip compressed")
    member = zlib.decompressobj(wbits=GZIP_WBITS)
    total = 0
    for data in chain([first], chunks):
        while data:
            if member.eof:
                if not data.strip(b"\x00"):
                    break
                member = zlib.decompressobj(wbits=GZIP_WBITS)
            try:
                output = member.decompress(data, min(CHUNK_BYTES, max_bytes + 1 - total))
            except zlib.error as exc:
                raise InvalidFileFormatError("gzip data is corrupt") from exc
            total += len(output)
            if total > max_bytes:
                raise InvalidFileFormatError(f"decompressed file is larger than {max_bytes} bytes")
            yield output
            data = member.unused_data if member.eof else member.unconsumed_tail
    if not member.eof:
        raise InvalidFileFormatError("gzip data is truncated")
