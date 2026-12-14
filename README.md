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
| POST | /api/v1/projects/{project_id}/vcf/ (multipart `file`: .vcf, .vcf.gz; optional `X-Checksum-SHA256`) | 201 + Location | 404, 413, 422 |
| GET | /api/v1/projects/{project_id}/vcf/?limit=&offset= | 200 | 404, 422 |
| GET | /api/v1/projects/{project_id}/vcf/{vcf_id}?limit=&offset= | 200 | 404, 422 |
| DELETE | /api/v1/projects/{project_id}/vcf/{vcf_id} | 204 | 404 |
| POST | /api/v1/projects/{project_id}/annotation/ (multipart `file`: .txt, .tsv, optionally .gz; optional `X-Checksum-SHA256`) | 201 + Location | 404, 413, 422 |
| GET | /api/v1/projects/{project_id}/annotation/?limit=&offset= | 200 | 404, 422 |
| GET | /api/v1/projects/{project_id}/annotation/{annotation_id} | 200 | 404 |
| DELETE | /api/v1/projects/{project_id}/annotation/{annotation_id} | 204 | 404 |
| POST | /api/v1/analysis/{vcf_id}/annotate?assembly=GRCh38 | 200 run counts | 404, 422 |
| GET | /api/v1/analysis/{vcf_id}/variants?min_quality=&max_quality=&min_af=&max_af=&chrom=&gene=&significance=&limit=50&offset= | 200 | 404, 422 |
| GET | /api/v1/analysis/{vcf_id}/summary | 200 | 404, 422 |
| GET | /api/v1/analysis/{vcf_id}/high-risk-variants?min_qual=100&min_af=0.1&limit=50&offset= | 200 | 404, 422 |
| GET | /health | 200 | |

Upload rules:

- Lists are paged: `limit` 1 to 1000 (default 100), `offset` from 0, oldest first.
- Every VCF data line is stored: one variant per ALT allele; a reference-only line (`ALT` is `.`)
  gives one variant with `alt` and `af` null; repeated variants are stored again.
- A ClinVar row is valid when it has as many fields as the header, positive integer `AlleleID`,
  `Start` and `Stop` with `Start` <= `Stop`, and a known `Chromosome` (not empty, `na` or `-`).
  Invalid rows are counted and logged; a file without a valid row is rejected with 422.
- `X-Checksum-SHA256` (64 hex characters) is optional on uploads; a malformed value or a digest that
  does not match the received bytes is 422 and nothing is stored. The digest is always stored and
  returned as `sha256` (null for files uploaded before the migration).
- The same file may be uploaded twice; each upload gets its own id, rows and stored object.
- Every response carries `X-Request-ID` (the client's own if it is 1 to 64 characters of letters,
  digits, `.`, `_` or `-`), and every log line of the request shows it. Logs carry ids and counts,
  never file names.

Analysis rules:

- Annotate applies every annotation file of the VCF's project and replaces an earlier run's
  annotations. A variant matches a ClinVar row of the chosen `assembly` (GRCh37 or GRCh38, default
  GRCh38) on chromosome (`chr1` is `1`, `chrM` is `MT`), position, REF and ALT.
- ClinVar columns used for matching: `Assembly`, `Chromosome`, the position (`Start` in the
  simplified format, `PositionVCF` in the full one), `ReferenceAlleleVCF` and `AlternateAlleleVCF`;
  `GeneSymbol` and `ClinicalSignificance` are stored on each match.
- Significance is stored as the ClinVar VCF writes it (`Likely_pathogenic`). The filter also
  accepts `Likely pathogenic`, is otherwise exact and case-sensitive, and rejects `na` or `-` (422).
- The `chrom` filter is exact (`chr1`, as in the file). Bounds are inclusive; a variant without QUAL
  or AF fails a bound on it; a minimum above its maximum is 422; `gene` and `significance` must
  hold on the same annotation.
- High-risk: `Pathogenic`, `Likely_pathogenic` or `Pathogenic/Likely_pathogenic` with QUAL >=
  `min_qual` and AF >= `min_af`.
- Summary: QUAL statistics over variants with a QUAL; AF in ten buckets of width 0.1 (1.0 in the
  last) plus a count without AF; top 10 genes and counts per significance, by distinct variant.

Example with files from [Test data](#test-data) (use the ids each response returns):

```bash
API=http://127.0.0.1:8000/api/v1
curl -F file=@datasets/clinvar_simplified.tsv $API/projects/<project_id>/annotation/
curl -F file=@datasets/clinvar_matched.vcf $API/projects/<project_id>/vcf/
curl -X POST $API/analysis/<vcf_file_id>/annotate
curl "$API/analysis/<vcf_file_id>/variants?significance=Pathogenic&min_quality=30"
curl $API/analysis/<vcf_file_id>/summary
curl $API/analysis/<vcf_file_id>/high-risk-variants
```

## Test data

Automated tests build their inputs in code (`tests/samples.py`). For trying the API by hand,
`scripts/generate_test_datasets.sh` fills the git-ignored `datasets/` folder (never commit it):

```bash
scripts/generate_test_datasets.sh              # into datasets/; existing files are kept
scripts/generate_test_datasets.sh /tmp/gva     # or any other folder
FORCE=1 scripts/generate_test_datasets.sh      # rebuild everything
```

Needs `curl`, `gzip`, `awk`, `sort`, and `bcftools` with https support for the 1000 Genomes slice
(`sudo apt install bcftools` or `conda install -c bioconda bcftools`; a source build needs
libcurl). Without bcftools the slice is skipped and the overlap files have GRCh38 rows only. The
overlap files stream the full ClinVar summary once (about 400 MB, nothing stored); the script
prints how many annotations each VCF and annotation file pair should give.

| File | Endpoint | Expected |
|---|---|---|
| `calls.vcf`, `calls.vcf.gz` | vcf | 201, 3 variants (one multi-allelic line), AF on each |
| `clinvar_matched.vcf`, `.vcf.gz` | vcf | 201, 300 variants from real GRCh38 ClinVar rows (`chr` prefix, generated QUAL and AF) plus 32 that must stay unannotated |
| `clinvar_head.vcf.gz` | vcf | 201, start of the ClinVar VCF (GRCh38); no AF key, so `af` is null |
| `1kg_chr22_small.vcf.gz` | vcf | 201, 1000 Genomes around CHEK2 (GRCh37), AF per ALT allele |
| `variant_summary_head.txt` | annotation | 201, full format, first 20,000 rows; some invalid (no coordinates) |
| `clinvar_simplified.tsv` | annotation | 201, the same rows, simplified format; `Start`/`Stop` hold the VCF position and span |
| `clinvar_overlap_full.txt` | annotation | 201, full format, the real ClinVar rows at the positions of `clinvar_head.vcf.gz` and `1kg_chr22_small.vcf.gz` |
| `clinvar_overlap_simplified.tsv` | annotation | 201, the same rows, simplified format |
| `rejected/calls.txt` | vcf | 422, wrong extension |
| `rejected/fake.vcf.gz` | vcf | 422, `.gz` name but not gzip |
| `rejected/bad_af.vcf` | vcf | 422, one AF value for two ALT alleles |

Annotation by hand: annotate applies every annotation file of a project, so use one project per
pair. Expected `annotations` (current ClinVar release; the script prints yours):

| VCF | Annotation file (either) | `assembly` | Annotations |
|---|---|---|---|
| `clinvar_matched.vcf` | `clinvar_simplified.tsv`, `variant_summary_head.txt` | GRCh38 | 300 |
| `clinvar_matched.vcf` | `clinvar_simplified.tsv` | GRCh37 | 0 (wrong build) |
| `clinvar_head.vcf.gz` | `clinvar_overlap_full.txt`, `clinvar_overlap_simplified.tsv` | GRCh38 | 4954 |
| `1kg_chr22_small.vcf.gz` | `clinvar_overlap_full.txt`, `clinvar_overlap_simplified.tsv` | GRCh37 | 171 |

## Quality checks

`poetry run python scripts/check.py` runs the full gate: dash check, ruff lint and format, mypy
(strict), pytest with the 80% coverage gate. CI (`.github/workflows/ci.yml`) runs the same checks
on every push and pull request.
