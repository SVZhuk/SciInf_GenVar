# Genomic Variant Analysis Platform

REST API to upload VCF files, filter and annotate genomic variants and retrieve summaries.
Scope so far: projects (week 1), VCF and ClinVar annotation file uploads (week 2), variant
annotation, filtering, summary and high-risk report (week 3).
Architecture: [ARCHITECTURE.md](ARCHITECTURE.md).

You are on `week_3_implementation`: the full working solution up to week 3. The step-by-step
walkthroughs are [docs/week-01-implementation.md](docs/week-01-implementation.md),
[docs/week-02-implementation.md](docs/week-02-implementation.md) and
[docs/week-03-implementation.md](docs/week-03-implementation.md).

## Branches

Each branch builds on the previous.

| Branch | Contains | Use it to |
|---|---|---|
| `main` | Task brief, architecture template, Claude Code configuration | Start from scratch and design the solution yourself |
| `week_1_setup` | `main` plus detailed guidance: concrete layer layout, filled-in architecture, extra Claude Code skill | Build week 1 with a clear target structure |
| `week_1_implementation` | `week_1_setup` plus the full working week 1 solution and a step-by-step walkthrough | Compare your work or study a reference implementation |
| `week_2_implementation` | `week_1_implementation` plus VCF and annotation file endpoints and the week 2 walkthrough | Compare your week 2 work |
| `week_3_implementation` | `week_2_implementation` plus annotation, variant filters, summary, high-risk report and the week 3 walkthrough | Compare your week 3 work |

## Requirements

Python 3.15, Poetry 2.x, Docker with Compose v2, git.

## Run everything in Docker

```bash
cp .env.example .env      # Compose reads the Postgres user and password from .env
docker compose up --build
```

Starts Postgres and a local S3 (moto server, creates the bucket at startup), applies migrations,
then serves the API on http://127.0.0.1:8000 (interactive docs: http://127.0.0.1:8000/docs).
Local S3 keeps objects in memory: they are gone after `docker compose down`.

## Local development

```bash
poetry install
cp .env.example .env
docker compose up -d db s3             # s3 creates the bucket at startup
poetry run alembic upgrade head
poetry run uvicorn app.main:create_app --factory --reload --env-file .env
poetry run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## Tests

```bash
docker compose up -d test_db
poetry run pytest --cov                  # all tests, 80% coverage gate
poetry run pytest -m "not integration"   # fast, no database
```

## Migrations

```bash
poetry run alembic revision --autogenerate -m "describe the change"   # review the file!
poetry run alembic upgrade head
poetry run alembic downgrade -1
```

Rebuild the image (`docker compose up --build`) after adding a migration.

## API

| Method | Path | Success | Errors |
|---|---|---|---|
| POST | /api/v1/projects/ | 201 | 409, 422 |
| GET | /api/v1/projects/ | 200 | |
| DELETE | /api/v1/projects/{project_id} | 204 | 404, 422 |
| POST | /api/v1/projects/{project_id}/vcf/ (multipart `file`: .vcf, .vcf.gz) | 201 + Location | 404, 413, 422 |
| GET | /api/v1/projects/{project_id}/vcf/?limit=&offset= | 200 | 404, 422 |
| GET | /api/v1/projects/{project_id}/vcf/{vcf_id}?limit=&offset= | 200 | 404, 422 |
| DELETE | /api/v1/projects/{project_id}/vcf/{vcf_id} | 204 | 404 |
| POST | /api/v1/projects/{project_id}/annotation/ (multipart `file`: .txt, .tsv, optionally .gz) | 201 + Location | 404, 413, 422 |
| GET | /api/v1/projects/{project_id}/annotation/?limit=&offset= | 200 | 404, 422 |
| GET | /api/v1/projects/{project_id}/annotation/{annotation_id} | 200 | 404 |
| DELETE | /api/v1/projects/{project_id}/annotation/{annotation_id} | 204 | 404 |
| POST | /api/v1/analysis/{vcf_id}/annotate?assembly=GRCh38 | 200 run counts | 404, 422 |
| GET | /api/v1/analysis/{vcf_id}/variants?min_quality=&max_quality=&min_af=&max_af=&chrom=&gene=&significance=&limit=50&offset= | 200 | 404, 422 |
| GET | /api/v1/analysis/{vcf_id}/summary | 200 | 404, 422 |
| GET | /api/v1/analysis/{vcf_id}/high-risk-variants?min_qual=100&min_af=0.1&limit=50&offset= | 200 | 404, 422 |
| GET | /health | 200 | |

Upload rules:

- Lists are paged: `limit` 1 to 1000 (default 100), `offset` from 0; files are listed oldest first.
- Every VCF data line is stored. A multi-allelic line gives one variant per ALT allele; a
  reference-only line (`ALT` is `.`) gives one variant with `alt` and `af` null; a repeated
  (`CHROM`, `POS`, `REF`, `ALT`) is stored again, as in the file.
- A ClinVar row is a valid entry when it has as many fields as the header, `AlleleID`, `Start`
  and `Stop` are positive integers with `Start` <= `Stop`, and `Chromosome` is known (not empty,
  `na` or `-`). Other rows are skipped and counted as invalid (the count is logged, only
  `entry_count` is stored); a file with no valid entry is rejected with 422.
- Uploading the same file twice is allowed on purpose: each upload gets its own id, row and
  stored object.
- Every response carries an `X-Request-ID` header (the client's own if it is 1 to 64 characters
  of letters, digits, `.`, `_` or `-`); every log line of the request shows the same id. Upload logs carry ids and counts, never the
  file name, which is client input.

Analysis rules:

- Annotate applies every annotation file of the VCF's project and replaces the annotations of an
  earlier run. A variant matches a ClinVar row of the chosen `assembly` (GRCh37 or GRCh38, default
  GRCh38) on chromosome (`chr1` and `1` are the same, `chrM` is `MT`), position, reference and
  alternate allele. ClinVar positions come from `Start` (simplified format) or `PositionVCF` (full
  format), alleles from `ReferenceAlleleVCF` and `AlternateAlleleVCF`.
- Clinical significance is stored as the ClinVar VCF writes it: `Likely pathogenic` becomes
  `Likely_pathogenic`; the `significance` filter accepts either spelling.
  Matching is otherwise exact and case-sensitive (`Pathogenic`, not `pathogenic`); `na` or `-` is 422.
- The `chrom` filter is exact: it compares the chromosome as the VCF file writes it (`chr1`).
- Bounds are inclusive; a variant without QUAL (or AF) fails any QUAL (or AF) bound; a minimum
  above its maximum is 422. `gene` and `significance` must hold on the same annotation.
- High-risk variants are `Pathogenic`, `Likely_pathogenic` or `Pathogenic/Likely_pathogenic`
  with QUAL >= `min_qual` and AF >= `min_af`.
- The summary has QUAL statistics (variants with a QUAL), AF in ten buckets of width 0.1 (AF 1.0
  in the last) plus a count without AF, the top 10 genes and the counts per significance (both
  count distinct variants).

Example (files from [Test data](#test-data)):

```bash
curl -F file=@datasets/calls.vcf.gz http://127.0.0.1:8000/api/v1/projects/<project_id>/vcf/
curl -F file=@datasets/clinvar_simplified.tsv http://127.0.0.1:8000/api/v1/projects/<project_id>/annotation/
curl -X POST http://127.0.0.1:8000/api/v1/analysis/<vcf_file_id>/annotate
curl 'http://127.0.0.1:8000/api/v1/analysis/<vcf_file_id>/variants?significance=Pathogenic&min_quality=30'
curl http://127.0.0.1:8000/api/v1/analysis/<vcf_file_id>/summary
curl 'http://127.0.0.1:8000/api/v1/analysis/<vcf_file_id>/high-risk-variants?min_qual=50'
```

## Test data

Automated tests build their inputs in code (`tests/samples.py`). For trying the API by hand,
`scripts/generate_test_datasets.sh` fills the git-ignored `datasets/` folder with small synthetic
files, slices of real public releases (ClinVar, 1000 Genomes), VCF and ClinVar files that overlap
so annotation has matches, and files the API must reject. Never commit them.

```bash
scripts/generate_test_datasets.sh              # into datasets/
scripts/generate_test_datasets.sh /tmp/gva     # or any other folder
FORCE=1 scripts/generate_test_datasets.sh      # download again; otherwise existing files are kept
```

Needs `curl`, `gzip`, `awk` and `sort`; the 1000 Genomes slice also needs `bcftools`
(`sudo apt install bcftools`, or `conda install -c bioconda bcftools`) with https support: a
build from source needs libcurl (`sudo apt install libcurl4-openssl-dev` before `./configure`).
Without it the slice is skipped and the overlap files have GRCh38 rows only; rebuild them with
`FORCE=1` once bcftools works. Only the first lines or one region of each release are kept, a
few MB in all; building the overlap files streams the full ClinVar summary once (about 400 MB,
about a minute, nothing stored). The script prints the number of matches each pair should give.

| File | Endpoint | Expected |
|---|---|---|
| `calls.vcf`, `calls.vcf.gz` | vcf | 201, 3 variants (one multi-allelic line), AF on each |
| `1kg_chr22_small.vcf.gz` | vcf | 201, 1000 Genomes chr22 region around CHEK2 (GRCh37) with AF per ALT allele |
| `clinvar_head.vcf.gz` | vcf | 201, ClinVar VCF without an AF key, so `af` is null on every variant |
| `variant_summary_head.txt` | annotation | 201, full format, first 20,000 rows; some rows lack coordinates and count as invalid |
| `clinvar_simplified.tsv` | annotation | 201, the same rows in the simplified 12-column format; `Start`/`Stop` are the VCF position and span (`PositionVCF`), so indels match like the full format |
| `clinvar_matched.vcf`, `clinvar_matched.vcf.gz` | vcf | 201, 332 records built from 300 GRCh38 rows of `variant_summary_head.txt` (`chr` prefix, generated QUAL and AF) plus 32 records that must stay unannotated |
| `clinvar_overlap_full.txt` | annotation | 201, full format, the real ClinVar rows at the positions of `clinvar_head.vcf.gz` (GRCh38) and `1kg_chr22_small.vcf.gz` (GRCh37) |
| `clinvar_overlap_simplified.tsv` | annotation | 201, the same rows in the simplified format |
| `rejected/calls.txt` | vcf | 422, wrong extension |
| `rejected/fake.vcf.gz` | vcf | 422, `.gz` name but not gzip |
| `rejected/bad_af.vcf` | vcf | 422, one AF value for two ALT alleles |

Annotation by hand: annotate applies every annotation file of a project, so use one project per
pair. Expected `annotations` in the annotate response (counts from the current ClinVar release;
the script prints them for yours):

| VCF | Annotation file | `assembly` | Annotations |
|---|---|---|---|
| `clinvar_matched.vcf[.gz]` | `clinvar_simplified.tsv` or `variant_summary_head.txt` | GRCh38 | 300 (the 32 other records stay unannotated) |
| `clinvar_matched.vcf` | `clinvar_simplified.tsv` | GRCh37 | 0 (wrong build) |
| `clinvar_head.vcf.gz` | `clinvar_overlap_full.txt` or `clinvar_overlap_simplified.tsv` | GRCh38 | 4954 |
| `1kg_chr22_small.vcf.gz` | `clinvar_overlap_full.txt` or `clinvar_overlap_simplified.tsv` | GRCh37 | 171 |

`clinvar_matched.vcf` also exercises the other endpoints: every significance appears, and
`high-risk-variants` returns hits with the default thresholds.

## Quality checks

`poetry run python scripts/check.py` runs the full gate: dash check, ruff lint and format,
`mypy app tests` (strict), pytest with the 80% coverage gate. CI
(`.github/workflows/ci.yml`) runs the same checks on every push and pull request.
