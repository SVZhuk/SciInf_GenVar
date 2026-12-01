"""ClinVar tab-separated summary parser: detects the column format, counts and yields entries."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

from app.core.exceptions import InvalidFileFormatError

# NCBI adds columns at the end over time (32 in older releases, 40 in 2026), so the full format
# is recognised by its first column, a minimum width and the columns this service relies on.
FULL_MIN_COLUMNS = 32
SIMPLIFIED_COLUMNS = (
    "AlleleID",
    "Type",
    "Name",
    "GeneSymbol",
    "ClinicalSignificance",
    "ReviewStatus",
    "Assembly",
    "Chromosome",
    "Start",
    "Stop",
    "ReferenceAlleleVCF",
    "AlternateAlleleVCF",
)
REQUIRED_COLUMNS = frozenset(
    {"AlleleID", "GeneSymbol", "ClinicalSignificance", "Assembly", "Chromosome", "Start", "Stop"}
)
ALLELE_COLUMNS = ("ReferenceAlleleVCF", "AlternateAlleleVCF")
UNKNOWN_VALUES = frozenset({"", "na", "-"})
ALLELE_PATTERN = re.compile(r"[ACGTN]+")  # ClinVar writes alleles in upper case; "na" is missing


class ClinVarFormat(StrEnum):
    """Layout of a ClinVar annotation file."""

    FULL = "full"
    SIMPLIFIED = "simplified"


# The simplified format gives the VCF position in Start; the full format has its own column.
POSITION_COLUMN = {ClinVarFormat.SIMPLIFIED: "Start", ClinVarFormat.FULL: "PositionVCF"}


class Assembly(StrEnum):
    """Reference genome build of a ClinVar row."""

    GRCH37 = "GRCh37"
    GRCH38 = "GRCh38"


@dataclass(frozen=True, slots=True)
class ClinVarSummary:
    """Counts extracted from a ClinVar file."""

    column_format: ClinVarFormat
    entry_count: int
    invalid_count: int


@dataclass(frozen=True, slots=True)
class ClinVarEntry:
    """A ClinVar row that can be matched to a VCF variant."""

    chrom: str
    pos: int
    ref: str
    alt: str
    gene: str | None
    clinical_significance: str | None


@dataclass(frozen=True, slots=True)
class _Table:
    column_format: ClinVarFormat
    column: dict[str, int]
    rows: Iterator[list[str] | None]  # None for an invalid row


def parse_clinvar(lines: Iterable[str]) -> ClinVarSummary:
    """Parse the lines of a ClinVar file, one at a time.

    A row is a valid entry when it has as many fields as the header, AlleleID, Start and Stop are
    positive integers with Start <= Stop, and Chromosome is known (not empty, "na" or "-"). Any
    other non-blank row is skipped and counted as invalid; blank lines are ignored.

    Raises:
        InvalidFileFormatError: The file is empty, the header matches no known format, or no row
            is a valid entry.
    """
    table = _read_table(lines)
    valid = invalid = 0
    for fields in table.rows:
        if fields is None:
            invalid += 1
        else:
            valid += 1
    if valid == 0:
        raise InvalidFileFormatError("no valid entries")
    return ClinVarSummary(
        column_format=table.column_format, entry_count=valid, invalid_count=invalid
    )


def iter_clinvar_entries(lines: Iterable[str], assembly: Assembly) -> Iterator[ClinVarEntry]:
    """Yield the valid entries of one assembly that carry a VCF position and VCF alleles.

    Rows of another assembly, or without a usable position or alleles, are skipped. A full-format
    file without the VCF allele columns yields nothing.

    Raises:
        InvalidFileFormatError: The file is empty or the header matches no known format.
    """
    table = _read_table(lines)
    position = POSITION_COLUMN[table.column_format]
    if not {position, *ALLELE_COLUMNS} <= table.column.keys():
        return
    for fields in table.rows:
        if fields is not None and (entry := _entry(fields, table.column, position, assembly)):
            yield entry


def normalize_significance(value: str) -> str | None:
    """Write a clinical significance as the ClinVar VCF does: words joined by underscores."""
    known = _known(value)
    return None if known is None else "_".join(known.split())


def _entry(
    fields: list[str], column: dict[str, int], position: str, assembly: Assembly
) -> ClinVarEntry | None:
    def value(name: str) -> str:
        return fields[column[name]].strip()

    pos, ref, alt = value(position), value(ALLELE_COLUMNS[0]), value(ALLELE_COLUMNS[1])
    usable = (
        value("Assembly") == assembly
        and _is_positive_integer(pos)
        and ALLELE_PATTERN.fullmatch(ref) is not None
        and ALLELE_PATTERN.fullmatch(alt) is not None
    )
    if not usable:
        return None
    return ClinVarEntry(
        chrom=value("Chromosome"),
        pos=int(pos),
        ref=ref,
        alt=alt,
        gene=_known(value("GeneSymbol")),
        clinical_significance=normalize_significance(value("ClinicalSignificance")),
    )


def _known(value: str) -> str | None:
    return None if value.lower() in UNKNOWN_VALUES else value


def _read_table(lines: Iterable[str]) -> _Table:
    rows = iter(lines)
    first = next(rows, None)
    if first is None:
        raise InvalidFileFormatError("file is empty")
    header = first.removeprefix("#").split("\t")
    column = {name: index for index, name in enumerate(header)}
    return _Table(_detect_format(header), column, _validated_rows(rows, column, len(header)))


def _validated_rows(
    rows: Iterator[str], column: dict[str, int], width: int
) -> Iterator[list[str] | None]:
    for line in rows:
        if not line.strip():
            continue
        fields = line.split("\t")
        valid = len(fields) == width and _is_valid_entry(fields, column)
        yield fields if valid else None


def _detect_format(header: list[str]) -> ClinVarFormat:
    if tuple(header) == SIMPLIFIED_COLUMNS:
        return ClinVarFormat.SIMPLIFIED
    is_full = header[0] == "AlleleID" and len(header) >= FULL_MIN_COLUMNS
    if is_full and set(header) >= REQUIRED_COLUMNS:
        return ClinVarFormat.FULL
    raise InvalidFileFormatError(
        "header is neither the full ClinVar variant_summary format nor the 12-column format", 1
    )


def _is_valid_entry(fields: list[str], column: dict[str, int]) -> bool:
    def value(name: str) -> str:
        return fields[column[name]].strip()

    return (
        _is_positive_integer(value("AlleleID"))
        and value("Chromosome").lower() not in UNKNOWN_VALUES
        and _is_positive_integer(value("Start"))
        and _is_positive_integer(value("Stop"))
        and int(value("Start")) <= int(value("Stop"))
    )


def _is_positive_integer(value: str) -> bool:
    return value.isascii() and value.isdigit() and int(value) > 0
