import gzip
import io

import pytest

from app.core.exceptions import InvalidFileFormatError, InvalidFilenameError
from app.parsers import text
from app.parsers.text import file_extension, iter_lines

VCF_EXTENSIONS = (".vcf.gz", ".vcf")


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("calls.vcf", ".vcf"), ("calls.vcf.gz", ".vcf.gz"), ("CALLS.VCF.GZ", ".vcf.gz")],
)
def test_file_extension_accepts_allowed(filename: str, expected: str) -> None:
    assert file_extension(filename, VCF_EXTENSIONS) == expected


@pytest.mark.parametrize("filename", ["calls.txt", "calls.vcf.zip", "", "x" * 252 + ".vcf"])
def test_file_extension_rejects_others(filename: str) -> None:
    with pytest.raises(InvalidFilenameError):
        file_extension(filename, VCF_EXTENSIONS)


LIMIT = 1024


def decode_lines(data: bytes, gzipped: bool, max_bytes: int) -> list[str]:
    return list(iter_lines(io.BytesIO(data), gzipped, max_bytes))


def test_decode_lines_plain_text() -> None:
    assert decode_lines(b"a\nb\r\n", False, LIMIT) == ["a", "b"]


@pytest.mark.parametrize("separator", ["\x0c", "\x1c", "\x85", "\u2028", "\u2029"])
def test_decode_lines_splits_only_on_line_feed(separator: str) -> None:
    data = f"a{separator}b\nc\n".encode()

    assert decode_lines(data, False, LIMIT) == [f"a{separator}b", "c"]


def test_decode_lines_empty_file() -> None:
    assert decode_lines(b"", False, LIMIT) == []


def test_decode_lines_ignores_zero_padding_after_gzip() -> None:
    data = gzip.compress(b"a\n") + b"\x00" * 512

    assert decode_lines(data, True, LIMIT) == ["a"]


def test_decode_lines_gzip() -> None:
    assert decode_lines(gzip.compress(b"a\nb\n"), True, LIMIT) == ["a", "b"]


def test_decode_lines_reads_every_gzip_member() -> None:
    data = gzip.compress(b"a\n") + gzip.compress(b"b\n")  # how bgzip writes files

    assert decode_lines(data, True, LIMIT) == ["a", "b"]


def test_decode_lines_stops_at_decompressed_limit() -> None:
    bomb = gzip.compress(b"A" * (LIMIT + 1))

    with pytest.raises(InvalidFileFormatError, match="larger than"):
        decode_lines(bomb, True, LIMIT)


@pytest.mark.parametrize(
    ("data", "gzipped"),
    [
        (b"plain text", True),
        (b"\x1f\x8bnot really gzip", True),
        (gzip.compress(b"a\nb\n")[:-4], True),
        (b"\xff\xfe", False),
        (b"a\x00b", False),
    ],
)
def test_decode_lines_rejects_bad_bytes(data: bytes, gzipped: bool) -> None:
    with pytest.raises(InvalidFileFormatError):
        decode_lines(data, gzipped, LIMIT)


def test_decode_lines_drops_byte_order_mark() -> None:
    assert decode_lines(b"\xef\xbb\xbfa\n", False, LIMIT) == ["a"]


@pytest.fixture
def tiny_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read three bytes at a time, so lines and characters cross chunk boundaries."""
    monkeypatch.setattr(text, "CHUNK_BYTES", 3)


@pytest.mark.usefixtures("tiny_chunks")
def test_iter_lines_joins_a_line_split_across_chunks() -> None:
    assert decode_lines(b"abcdefg\r\nhi", False, LIMIT) == ["abcdefg", "hi"]


@pytest.mark.usefixtures("tiny_chunks")
def test_iter_lines_joins_a_character_split_across_chunks() -> None:
    assert decode_lines("abé€\n".encode(), False, LIMIT) == ["abé€"]


@pytest.mark.usefixtures("tiny_chunks")
def test_iter_lines_reads_gzip_members_across_chunks() -> None:
    data = gzip.compress(b"abc\n") + gzip.compress(b"def\n") + b"\x00" * 7

    assert decode_lines(data, True, LIMIT) == ["abc", "def"]


@pytest.mark.usefixtures("tiny_chunks")
def test_iter_lines_stops_a_gzip_bomb_across_chunks() -> None:
    with pytest.raises(InvalidFileFormatError, match="larger than"):
        decode_lines(gzip.compress(b"A" * (LIMIT + 1)), True, LIMIT)


@pytest.mark.usefixtures("tiny_chunks")
def test_iter_lines_is_lazy() -> None:
    lines = iter_lines(io.BytesIO(b"a\nbc\xff"), False, LIMIT)

    assert next(lines) == "a"
    with pytest.raises(InvalidFileFormatError):
        next(lines)
