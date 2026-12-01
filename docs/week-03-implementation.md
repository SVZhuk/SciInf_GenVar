# Week 3: Variant annotation, filtering, summary and high-risk report

Goal: match the variants of a VCF file against the ClinVar files of its project, store the
matches in an `annotations` table, and answer three questions about a file: which variants pass
a set of filters, what the file looks like as a whole, and which variants are clinically
actionable. Read [ARCHITECTURE.md](../ARCHITECTURE.md) first and finish
[week 2](week-02-implementation.md); this guide builds on that code.

As in week 2, each step points to files and functions on `week_3_implementation`: read them, write
your own version, and run `poetry run python scripts/check.py` at the end of the step.

## Task coverage

| Course task | Where |
|---|---|
| 7.1 `POST /analysis/{vcf_id}/annotate` | Steps 2 to 6 |
| 7.1 Cross-reference with the uploaded ClinVar file | Step 2 (`iter_clinvar_entries`), step 4 (`download`), step 6 (`annotate`) |
| 7.1 Match by chromosome, position, REF, ALT | Step 6 (`match_key`, `match_variants`) |
| 7.1 Assign gene and clinical significance | Step 2 (`ClinVarEntry`), step 6 |
| 7.1 Store results in the `annotations` table | Steps 3 and 5 |
| 7.2 `GET /analysis/{vcf_id}/variants` with nine query parameters | Steps 5 to 7 (`VariantQuery`, `VariantFilter`) |
| 7.3 `GET /analysis/{vcf_id}/summary` | Steps 5 and 6 (`summarize`) |
| 7.4 `GET /analysis/{vcf_id}/high-risk-variants` | Step 6 (`high_risk_variants`) |
| Rubric: logging, 80% coverage, FIRST tests | Step 6 (logging), step 8 (tests) |
| Manual check that annotation finds matches | Step 9 (overlapping test datasets) |

## Definition of done

- [ ] `alembic upgrade head`, `alembic check`, `alembic downgrade base` all run cleanly
- [ ] The four endpoints return the documented status codes (200, 404, 422)
- [ ] Annotating twice gives the same rows, not duplicates
- [ ] Deleting a VCF file or an annotation file removes its annotations
- [ ] `poetry run python scripts/check.py` passes (coverage at least 80%)

## Design decisions for this week

| Decision | Why |
|---|---|
| Annotate synchronously, return 200 with counts | Same reasoning as week 2 decision 9: files are capped at 50 MB; no status column or job queue needed |
| Apply every annotation file of the VCF's project | The endpoint names only the VCF; a project may hold several ClinVar releases |
| A new run deletes the VCF's annotations, then inserts, in one transaction | Re-running is idempotent; a failed run leaves the previous result in place |
| `SELECT ... FOR UPDATE` on the VCF row before the delete | Two concurrent runs would both delete, then collide on the unique constraint (a 500) |
| `assembly` query parameter, default GRCh38 | ClinVar lists each allele once per build, at different positions; a VCF row does not carry its build |
| Match in the service, not in SQL | ClinVar side fits in a dict (the upload cap bounds it); variants are streamed in pages; the matcher is a pure function you can unit test |
| Store significance as `Likely_pathogenic` | That is how the ClinVar VCF writes it and how the task names it; one exact form keeps the index usable |
| Summary aggregates in Postgres | A VCF may hold millions of rows; only a few numbers leave the database |
| Drop the planned `consequence` and `extra` columns | ClinVar has no consequence; nothing reads `extra` (KISS) |

## The big picture

```mermaid
sequenceDiagram
    participant C as Client
    participant S as AnalysisService
    participant ST as FileStorage (S3)
    participant P as clinvar parser (thread)
    participant R as AnalysisRepository
    participant DB as Postgres
    C->>S: POST /analysis/{vcf_id}/annotate?assembly=GRCh38
    S->>DB: VCF by id (404 if missing), its project's annotation files
    loop every annotation file
        S->>ST: download to a temporary file
        S->>P: iter_lines + iter_clinvar_entries, add_entries into the lookup dict
    end
    S->>R: lock_vcf_file, delete_annotations
    loop pages of 5000 variant keys
        S->>R: variant_keys(after_id)
        S->>S: match_variants(keys, lookup)
        S->>R: add_annotations(rows)
    end
    S-->>C: 200 {annotation_files, entries, annotations, annotated_variants}
```

## Step 1. Read the ClinVar formats again

Both formats carry VCF-style columns. In the simplified 12-column format, `Start` is the VCF
position and `ReferenceAlleleVCF`/`AlternateAlleleVCF` are the alleles. In the full NCBI
`variant_summary.txt`, `Start` is the HGVS position (it differs for indels), so use `PositionVCF`.
A full file without the VCF allele columns cannot be matched: it yields no entries and the service
logs a WARNING.

## Step 2. ClinVar entries: `app/parsers/clinvar.py`

Refactor before you add. Week 2's `parse_clinvar` read the header and validated rows in one
function. Split that into `_read_table` (header, format, column index) and `_validated_rows`
(yields the fields of a valid row or `None`). `parse_clinvar` now only counts; the new
`iter_clinvar_entries(lines, assembly)` reuses the same rows and builds a `ClinVarEntry` per usable
row (`_entry`): right assembly, positive position, alleles of `A`, `C`, `G`, `T`, `N` only.

Pitfall caught by a test: a case-insensitive allele pattern accepts `na`, ClinVar's missing value,
as a valid allele. ClinVar writes alleles in upper case, so the pattern is case-sensitive.

`normalize_significance` joins words with underscores and maps `-`, `na` and empty to `None`. The
query schema uses the same function, so both sides agree.

## Step 3. Model and migration

`app/models/annotation.py`: `AnnotationModel` with a `bigint` identity key, two cascading foreign
keys, `gene` and `clinical_significance` as nullable `text`, and a unique constraint on
(`variant_id`, `annotation_file_id`). The unique index leads with `variant_id`, so a separate
index on it would be redundant.

The week 1 naming convention used only the first column of a unique constraint. Change `uq` to
`%(column_0_N_name)s` in `app/db/base.py`; single-column names do not change, so `alembic check`
shows no drift. Note the underscore: `column_0N_name` glues names together without one.

Generate with `alembic revision --autogenerate -m "create annotations table"`, read it, write the
docstrings, then run `upgrade head`, `check`, `downgrade base`, `upgrade head`.

## Step 4. Storage and file repositories

- `FileStorage.download(key, file)`: S3 uses `download_fileobj` in a worker thread and maps boto
  errors to `FileStorageError`; the in-memory store raises `FileStorageError` for a missing key;
  `TransactionalFileStorage` passes reads straight through.
- Upload integrity: `FileStorage.put(key, file, sha256)`. S3 does one `put_object` with
  `ChecksumSHA256` (instead of multipart `upload_fileobj`), so S3 checks the whole object; a
  `BadDigest` becomes `FileStorageError` (500, a server-side fault). The in-memory store checks the
  hash too, and `TransactionalFileStorage` still deletes the object on rollback.
- `verify_checksum` in `services/project_files.py` hashes the received bytes (still compressed for
  `.gz`) before parsing. The optional `X-Checksum-SHA256` header (64 hex characters, case
  insensitive) is validated by a pattern in `get_upload` (422). A mismatch raises
  `ChecksumMismatchError` (an `InvalidInputError`, 422) with no row and no object stored. The digest
  is always computed and stored in a nullable `sha256` column on `vcf_files` and `annotation_files`
  (migration `cb72a79988e2`; older rows hold null) and returned as `sha256` in `ProjectFileRead`.
  Re-verifying on download in `AnalysisService` is out of scope.
- `scripts/demo.sh` sends the header via `sha256sum` and step 10 shows a rejected mismatch.
- `ProjectFileRepository` gets `get_by_id(file_id)` (the analysis paths name only the VCF) and
  `list_all_for_project(project_id)`. The SQL version shares the ordered query (`_for_project`)
  with `list_for_project`; the in-memory one keeps a second dict by id, so the lookup is O(1).

## Step 5. Schemas and the analysis repository

`app/schemas/analysis.py`:
- `VariantQuery`, a Pydantic model used as a query parameter model
  (`Annotated[VariantQuery, Query()]`): AF bounds in [0, 1], a `model_validator` that rejects a
  minimum above its maximum (FastAPI turns the `ValueError` into a 422), significance normalised,
  `na` rejected.
- `HighRiskQuery` with the task's defaults.
- Response models: `AnnotatedVariantRead` (extends `VariantRead`), `AnnotationRunRead`,
  `VcfSummaryRead` with `QualityStats`, `AfDistribution`, `GeneCount`, `SignificanceCount`.

`app/repositories/analysis.py`: the `AnalysisRepository` Protocol and two implementations.

| Method | SQL | In memory |
|---|---|---|
| `lock_vcf_file` | `SELECT ... FOR UPDATE` | no-op |
| `variant_keys(after_id, limit)` | keyset page on `(vcf_file_id, variant_id)`, ALT not null | slice of the VCF repository's list |
| `delete_annotations` | `DELETE ... WHERE variant_id IN (subquery) RETURNING` | pop per variant id |
| `add_annotations` | batched `insert` | dict by variant id, then file id |
| `query_variants(filter, limit, offset)` | `WHERE` + one `EXISTS` for gene and significance, then one query for the page's annotations | `_accepts` predicate |
| `quality_stats` | `count`, `avg`, `percentile_cont(0.5)`, `min`, `max` | `statistics` |
| `af_histogram` | `least(width_bucket(af, 0, 1, 10), 10) - 1` | `min(int(af * 10), 9)` |
| `top_genes`, `significance_counts` | `count(DISTINCT variant_id)` grouped, ties ordered `COLLATE "C"` | `Counter` of sets |

`VariantFilter` is a frozen dataclass, not the API schema: the high-risk report needs a set of
significances, the filter endpoint one value. Both endpoints use the same query path.

Rules both implementations follow: bounds are inclusive; a NULL QUAL or AF fails any bound on it
(as in SQL); gene and significance must hold on the same annotation.

## Step 6. Service: `app/services/analysis.py`

Pure functions first, they carry the scientific rules:
- `match_key(chrom, pos, ref, alt)`: drop a `chr` prefix, `M` becomes `MT`, alleles upper case.
- `add_entries(lookup, file_id, entries)`: first entry of a file wins for a key.
- `match_variants(keys, lookup)`: one `NewAnnotation` per variant and file that knows it.

`AnalysisService`:
- `annotate`: VCF by id (404), files of its project, each downloaded to a `TemporaryFile` and
  parsed in `asyncio.to_thread`, then lock, delete, page through the keys, insert. Loading happens
  before the delete, so a failed download leaves the previous annotations untouched.
- `list_variants` and `high_risk_variants` build a `VariantFilter`; the high-risk set is
  `Pathogenic`, `Likely_pathogenic`, `Pathogenic/Likely_pathogenic`.
- `summarize`: total from `vcf_files.variant_count`, the rest from the repository; ten AF buckets
  of width 0.1 built from the histogram.

Logging: INFO once per run with ids, counts and duration; WARNING for a project without annotation
files, a file with no entries for the assembly, and an unknown VCF id; DEBUG in the repository for
batches and row counts. Never the filter values: gene and chromosome are client input.

## Step 7. Routes and dependency injection

`app/api/v1/routes/analysis.py` has four thin handlers under `/analysis/{vcf_id}`; `limit` reuses
`Limit` from `pagination.py` with a default of 50. `get_analysis_service` in `app/api/deps.py`
wires the SQL repositories; `router.py` includes the router. Routes import schemas and the
`Assembly` enum only, never repositories, which is why the service returns response schemas.

## Step 8. Tests

| File | What it proves |
|---|---|
| `tests/unit/test_clinvar_parser.py` | entries from both formats, assembly filter, skipped rows, normalisation |
| `tests/unit/test_analysis_schemas.py` | query defaults, bounds, min above max, `na` |
| `tests/unit/test_in_memory_analysis_repository.py` | each filter, NULL handling, paging keys, histogram, distinct gene counts |
| `tests/unit/test_analysis_service.py` | matcher, annotate counts, replace, several files, assembly, failed download, logs, summary, high-risk |
| `tests/unit/test_file_storage.py` | `download` on moto, in memory and through the decorator; `put` with a checksum (S3 `BadDigest` stubbed with botocore Stubber, because moto does not check `ChecksumSHA256`) |
| `tests/unit/test_in_memory_file_repositories.py` | `get_by_id`, `list_all_for_project` |
| `tests/unit/test_vcf_file_service.py`, `tests/unit/test_annotation_file_service.py` | `sha256` stored from the received bytes; a wrong checksum keeps no row or object |
| `tests/api/test_vcf_files.py`, `tests/api/test_annotation_files.py` | matching, wrong and malformed `X-Checksum-SHA256` (201, 422, 422) |
| `tests/api/test_analysis.py` | every endpoint, every filter, 404 and 422 |
| `tests/integration/test_analysis_repository.py` | the same filters and aggregates in Postgres, lock, cascades |
| `tests/integration/test_files_e2e.py` | full lifecycle through the real app; `sha256` persisted; a mismatch leaves no row or object |

`sha256_hex` in `tests/samples.py` computes the digest the tests send.

Test data is built in code: `analysis_vcf()` and `analysis_clinvar()` in `tests/samples.py` give
six variants, four of them known to ClinVar, one GRCh37 row and one reference-only line.

## Step 9. Test datasets that overlap

Slices of real releases never overlap by chance: the first ClinVar rows by AlleleID are spread over
the genome, the start of the ClinVar VCF is chr1 only. `scripts/generate_test_datasets.sh` builds
pairs that do, and prints how many annotations each pair must give (table in
[README.md](../README.md#test-data)):

- `clinvar_matched.vcf`: 300 real GRCh38 ClinVar rows written as VCF records (`chr` prefix,
  generated QUAL and AF), plus 32 records that must stay unannotated: an ALT that ClinVar does not
  list at that position, and reference-only lines.
- `clinvar_overlap_full.txt` and `clinvar_overlap_simplified.tsv`: the full ClinVar summary
  streamed once and filtered to the positions of `clinvar_head.vcf.gz` (GRCh38) and the 1000
  Genomes slice around CHEK2 (GRCh37).
- The simplified files hold the VCF position in `Start`, so indels match like the full format.

## Final verification

```bash
docker compose up -d db test_db
poetry run alembic upgrade head && poetry run alembic check
poetry run python scripts/check.py
scripts/generate_test_datasets.sh
docker compose up --build    # then annotate each pair, one project per pair (README, "Test data")
```

For data that overlaps, run `scripts/generate_test_datasets.sh` and follow "Annotation by hand"
in [README.md](../README.md#test-data): each VCF has an annotation file built for it, and the
script prints how many annotations each pair must give.

## Common pitfalls

- Matching on `Start` in the full format: wrong for indels; use `PositionVCF`.
- Matching across builds: the same allele appears once for GRCh37 and once for GRCh38.
- Comparing `chr1` with `1`: normalise both sides of the match.
- Delete, then download: a failed download would lose the previous annotations.
- `Result.tuples()` is deprecated in SQLAlchemy 2.1; iterate the rows directly.
