# Architecture: Genomic Variant Analysis Platform

Living document: update it in the same pull request as the change it describes.
Status markers: **[done]** implemented, **[planned]** designed but not built yet.

## 1. Overview

A REST API for genomic variant analysis. Users create projects, upload VCF files, the service parses
variants into Postgres, applies annotation files, and returns filtered variants and summaries.

```mermaid
flowchart LR
    U[Client / curl / UI] -->|HTTPS| ALB[AWS ALB]
    ALB --> ECS["ECS Fargate<br/>FastAPI container"]
    ECS -->|asyncpg| RDS[(RDS Postgres)]
    ECS -->|boto3| S3[(S3: raw VCF and<br/>annotation files)]
    GH[GitHub Actions] -->|image| ECR[ECR]
    ECR --> ECS
```

| Component | Role | Status |
|---|---|---|
| FastAPI app in Docker | REST API | **[done]** week 1 |
| Postgres (local Docker) | Relational storage | **[done]** week 1 |
| GitHub Actions: lint, format, type check, tests | Quality gate on every push and PR | **[done]** week 1 |
| S3 file storage (moto server locally) | Raw uploaded files, referenced by `s3_key` | **[done]** week 2 |
| Variant analysis | ClinVar annotation, variant filters, summary, high-risk report | **[done]** week 3 |
| AWS S3 bucket | Production bucket (Terraform) | **[planned]** |
| AWS RDS Postgres | Managed production database | **[planned]** |
| ECR + ECS Fargate + ALB | Image registry, serverless containers, load balancer | **[planned]** |
| GitHub Actions: build, push, deploy | Continuous delivery | **[planned]** |

## 2. Tech stack

| Concern | Tool | Why |
|---|---|---|
| Language | Python 3.15 | Latest stable release; one version locally, in Docker and in CI |
| Web framework | FastAPI | Type hints drive validation, routing and OpenAPI docs (`/docs`) |
| Validation / DTOs | Pydantic v2, pydantic-settings | Request/response contracts; typed config from env |
| ORM | SQLAlchemy 2.1 async + asyncpg | Typed declarative models, non-blocking IO |
| Migrations | Alembic (async template) | Versioned, reviewable schema changes |
| Server | Uvicorn | ASGI server, app built by factory (`--factory`) |
| Dependencies | Poetry (`pyproject.toml`, `poetry.lock`, in-project `.venv`) | Reproducible installs |
| Tests | pytest, pytest-asyncio, pytest-cov, httpx | Async tests, in-process HTTP, 80% coverage gate |
| Quality | ruff (lint + format), mypy strict, pyright, pre-commit | Same checks locally and in CI |
| Containers | Docker multi-stage, Compose | Non-root runtime image; one-command local stack |
| CI/CD | GitHub Actions | Runs on every push and pull request |

## 3. Layers

```mermaid
flowchart TB
    R["api/v1/routes/<br/>HTTP handlers"] --> S["services/<br/>business rules"]
    R -. validates with .-> SC["schemas/<br/>Pydantic DTOs"]
    D["api/deps.py<br/>DI wiring"] -. builds .-> S
    S --> RP["repositories/<br/>database access"]
    S --> ST["storage/files.py<br/>file storage"]
    S --> P["parsers/<br/>VCF, ClinVar (pure)"]
    RP --> M["models/<br/>SQLAlchemy tables"]
    M --> PG[(Postgres)]
    ST --> S3[(S3)]
```

Dependencies point one way: routes to services to repositories and storage. Nothing imports
"upwards". Postgres and S3 cannot share a transaction, so the service decides the order of the two
writes (decision 10); hiding S3 inside a repository would hide that decision.

| Package | Responsibility | Must not |
|---|---|---|
| `app/api/v1/routes/` | Map HTTP to service calls | import `repositories/` or `db/` |
| `app/api/v1/router.py` | Mount resource routers under `/api/v1` | contain handlers |
| `app/api/deps.py` | Build services and their dependencies (the "beans") | contain logic |
| `app/api/errors.py` | Map domain error base classes to HTTP status codes; log any other error, return a generic 500 | know individual errors |
| `app/services/` | Business rules and orchestration of one use case | import FastAPI |
| `app/parsers/` | Pure functions: VCF and ClinVar validation and parsing | do IO, import other layers except `core/` |
| `app/storage/` | Only code that reads/writes S3, behind a Protocol; boto3 errors to `FileStorageError` | import FastAPI, hold business rules |
| `app/repositories/` | Only code that reads/writes the database; DB errors to domain errors | import FastAPI, hold business rules |
| `app/schemas/` | API contract (what clients send and receive) | know about storage |
| `app/models/` | Table definitions | open sessions, run queries |
| `app/db/` | Engine lifecycle, one session per request | contain business rules |
| `app/core/` | Settings, logging, domain exceptions | import other `app` layers |
| `app/main.py` | Assemble the app (factory) | contain endpoint logic |

### Design patterns

| Pattern | Where | What it buys |
|---|---|---|
| Application Factory | `create_app(settings)` in `app/main.py` | Fresh, explicitly configured app per test; no import-time side effects |
| Layered architecture | routes, services, repositories | Each change touches one layer |
| Repository | `ProjectRepository`, `VcfFileRepository`, `AnnotationFileRepository`, `AnalysisRepository` Protocols, each with a SQLAlchemy and an in-memory implementation; file repositories extend the generic `ProjectFileRepository[M]` | Storage swappable without touching services or routes |
| Strategy (via Protocol) | `FileStorage`: `S3FileStorage`, `InMemoryFileStorage` | Services and tests never need a real S3 |
| Service Layer | `ProjectService`, `VcfFileService`, `AnnotationFileService`, `AnalysisService` | One home for multi-step use cases (validate, parse, insert rows, write S3) |
| Dependency Injection | `Annotated[..., Depends(...)]` in `app/api/deps.py` | Routes receive ready services; tests override one provider |
| Unit of Work | `get_session`: `session.begin()` per request, then the commit or the rollback queue of `AfterCommit` | One transaction per request; S3 deletes run only after a successful commit, new objects are removed after a rollback |
| Decorator | `TransactionalFileStorage` wraps any `FileStorage` | Services stay unaware that deletes are deferred and writes are undone on rollback |
| Template (generics) | `ProjectFileMixin`, `ProjectFileRepository[M]`, `require_file`, `in_thread_batches[T]` | Each file type writes only what differs: its columns, its parser, its `add` |
| Query object | `VariantFilter`: one variant query path for the filter endpoint and the high-risk report (SQL `WHERE` + `EXISTS`, or a Python predicate in memory) | No second query to keep in step |
| Exception handler | `register_error_handlers` in `app/api/errors.py`, `STATUS_BY_ERROR` | Routes have no try/except; every error body has the same shape |
| DTO | `ProjectCreate`, `ProjectRead`, `ProjectFileRead` (base of `VcfFileRead`, `AnnotationFileRead`), `VcfFileDetail`, `AnnotatedVariantRead`, `VcfSummaryRead`; query models `VariantQuery`, `HighRiskQuery`; parser output `ParsedVariant`, `ClinVarEntry` | Clients cannot set server-owned fields; `s3_key` never leaves the server |

SOLID in practice:
- Single responsibility: one job per layer (table above).
- Open/closed: a new resource adds new files (schema, model, repository, service, route) and one
  `include_router` line. A new file type reuses the shared file code (mixin, generic repository,
  `require_file`, `ProjectFileRead`); a new error subclasses a base in `core/exceptions.py`, so
  `api/errors.py` does not change.
- Liskov substitution: SQL and in-memory repositories satisfy one Protocol; services cannot tell
  them apart.
- Interface segregation: the repository Protocol lists only the operations the service uses.
- Dependency inversion: services depend on repository Protocols; only `api/deps.py` chooses the
  concrete classes.

## 4. Directory layout

```text
app/
  main.py                    factory, lifespan, /health
  core/                      config.py, logging.py, exceptions.py
  db/                        base.py (Base + naming convention), session.py (engine, get_session)
  models/                    one module per table; project_file.py: ProjectFileMixin (shared file columns)
  schemas/                   one module per resource; project_file.py: ProjectFileRead base
  repositories/              one module per aggregate; project_file.py: generic ProjectFileRepository[M]
  services/                  one module per resource; project_files.py: shared file steps;
                             analysis.py: matcher (match_key, match_variants), queries, summary
  storage/                   files.py: FileStorage Protocol, S3 and in-memory implementations
  parsers/                   text.py (filename, gunzip, lines), vcf.py, clinvar.py (counts, entries)
  api/uploads.py             Upload, check_upload: the spooled upload with the size limit (413)
  api/errors.py              register_error_handlers: domain error base class to HTTP status
  api/deps.py                services, storage, UploadDep
  api/v1/router.py
  api/v1/routes/             one module per resource
alembic/versions/            one revision per schema change
tests/unit/ tests/api/ tests/integration/
scripts/                     check.py (quality gate), generate_test_datasets.sh, moto_server.py
docs/                        week-NN-implementation.md guides
```

## 5. Request lifecycle

`POST /api/v1/projects/`:

```mermaid
sequenceDiagram
    participant C as Client
    participant MW as log_requests
    participant F as FastAPI
    participant R as create_project route
    participant S as ProjectService
    participant RP as SqlAlchemyProjectRepository
    participant DB as Postgres
    C->>MW: POST /api/v1/projects/ {name, lead_scientist, description}
    MW->>F: call_next
    F->>F: validate body as ProjectCreate
    alt invalid body
        F-->>C: 422
    end
    F->>F: get_session opens session + transaction
    F->>R: payload, ProjectServiceDep
    R->>S: create_project(payload)
    S->>RP: add(payload)
    RP->>DB: INSERT ... RETURNING created_at
    alt name exists (uq_projects_name)
        DB-->>RP: IntegrityError
        RP-->>S: ProjectNameConflictError
        S-->>F: re-raise (WARNING logged), session rolls back
        F-->>C: 409 from the ConflictError handler (api/errors.py)
    end
    RP-->>S: ProjectModel
    S-->>R: ProjectModel (INFO "Project created project_id=...")
    R->>R: ProjectRead.model_validate
    F->>DB: COMMIT (session scope ends before the response)
    MW-->>C: 201 + JSON (INFO "POST ... -> 201 (x ms)")
```

1. Validation runs before any of our code; bad input never reaches the service.
2. One session and one transaction per request; any exception rolls everything back.
3. Domain errors are plain exceptions; `app/api/errors.py` maps each base class to one status
   code. Any other exception is logged with its traceback and becomes a generic 500.
4. Output always goes through a response schema, never a raw ORM object.

## 6. Data model

Implemented: `projects` (week 1), `vcf_files`, `variants`, `annotation_files` (week 2), `annotations`
(week 3).

```mermaid
erDiagram
    projects ||--o{ vcf_files : contains
    projects ||--o{ annotation_files : contains
    vcf_files ||--o{ variants : "parsed into"
    variants ||--o{ annotations : "annotated by"
    annotation_files ||--o{ annotations : provides

    projects {
        uuid project_id PK
        varchar(100) name UK
        varchar(100) lead_scientist
        text description "nullable"
        timestamptz created_at "default now()"
        timestamptz completed_at "nullable, NULL while running"
    }
    vcf_files {
        uuid vcf_file_id PK
        uuid project_id FK "on delete cascade"
        varchar(255) filename
        varchar(1024) s3_key UK
        int sample_count
        int variant_count
        char64 sha256 "nullable, NULL before migration cb72a79988e2"
        timestamptz uploaded_at "default now()"
    }
    variants {
        bigint variant_id PK "identity"
        uuid vcf_file_id FK "on delete cascade"
        text chrom
        bigint pos "1-based, as in VCF"
        text vcf_id "VCF ID column, e.g. rs123, nullable"
        text ref
        text alt "one ALT allele per row, NULL for reference-only"
        float qual "nullable"
        text filter "nullable"
        float af "allele frequency of this ALT, nullable"
        jsonb info
    }
    annotation_files {
        uuid annotation_file_id PK
        uuid project_id FK "on delete cascade"
        varchar(255) filename
        varchar(1024) s3_key UK
        varchar(20) column_format "full or simplified (ClinVar)"
        int entry_count "valid entries"
        char64 sha256 "nullable, NULL before migration cb72a79988e2"
        timestamptz uploaded_at "default now()"
    }
    annotations {
        bigint annotation_id PK "identity"
        bigint variant_id FK "on delete cascade"
        uuid annotation_file_id FK "on delete cascade"
        text gene "nullable, GeneSymbol"
        text clinical_significance "nullable, e.g. Likely_pathogenic"
    }
```

| Table | Status | Constraints and indexes |
|---|---|---|
| `projects` | **[done]** | `pk_projects`, `uq_projects_name` |
| `vcf_files` | **[done]** | `fk_vcf_files_project_id_projects` (cascade), `uq_vcf_files_s3_key`, `ix_vcf_files_project_id` |
| `variants` | **[done]** | FK to vcf_files (cascade); `ix_variants_vcf_file_id_variant_id` (paging, cascade); `ix_variants_chrom_pos` for region queries; no unique index on alleles (decision 16) |
| `annotation_files` | **[done]** | FK to projects (cascade), `uq_annotation_files_s3_key`, `ix_annotation_files_project_id` |
| `annotations` | **[done]** | FKs to variants and annotation_files (cascade); `uq_annotations_variant_id_annotation_file_id` (also serves joins on `variant_id`); `ix_annotations_annotation_file_id`, `ix_annotations_gene`, `ix_annotations_clinical_significance` |

Design decisions:
- File bytes live in S3; the database stores only metadata and `s3_key`. Rows stay small and
  backups stay cheap.
- `variants.variant_id` is `bigint` (identity), not UUID: a single VCF can hold millions of rows, and a
  sequential 8-byte key keeps the index compact. Resources clients address directly (projects,
  files) use UUIDs, which do not leak counts and can be generated anywhere.
- Multi-allelic VCF lines are split into one row per ALT allele; a reference-only line is one row
  with `alt` NULL. Every data line is stored, repeated variants included, so there is no unique
  key over the alleles (a unique index could not hold one anyway: long indel alleles exceed the
  B-tree entry limit of about 2.7 KB).
- `af` has its own column (one value per ALT allele) because variants are filtered by it.
- Free text read from a VCF (`chrom`, `ref`, `alt`, ...) is `text`: no natural length limit, and
  Postgres stores `text` and `varchar` the same way.
- No `status` column on `vcf_files`: parsing is synchronous, so a row exists only for a parsed file.
- `info` is `jsonb`: VCF INFO fields differ by caller. Fields used as filters get their own
  columns (`af`; `gene` and `clinical_significance` on `annotations`).
- Enumerated values (`annotation_files.column_format`) are `VARCHAR` validated by a Python
  `StrEnum`, not native Postgres enums: adding a value is then an ordinary migration.
- Deleting a project cascades to its files, variants and annotations (`ON DELETE CASCADE`).
  `ProjectService` deletes the S3 objects under `projects/{project_id}/` once the delete has
  committed.
- S3 keys are built from ids only: `projects/{project_id}/vcf/{vcf_file_id}.vcf[.gz]` and
  `projects/{project_id}/annotation/{annotation_file_id}.txt[.gz]`.
- Column naming: snake_case; plural table names; primary key `<entity>_id` (`project_id`,
  `vcf_file_id`, ...), so a foreign key column has the same name as the key it references; no table
  prefix on other columns (`projects.name`, not `project_name`); timestamps end in `_at` and are
  `timestamptz`; booleans start with `is_`/`has_`.
- All constraint names come from the naming convention in `app/db/base.py`; a unique constraint is
  named after all its columns.

## 7. REST API

| Method | Path | Success | Errors | Status |
|---|---|---|---|---|
| GET | `/health` | 200 `{"status": "ok"}` | | **[done]** |
| POST | `/api/v1/projects/` | 201 `ProjectRead` | 409 name exists, 422 | **[done]** |
| GET | `/api/v1/projects/` | 200 `list[ProjectRead]`, oldest first | | **[done]** |
| DELETE | `/api/v1/projects/{project_id}` | 204 | 404, 422 bad UUID | **[done]** |
| GET | `/api/v1/projects/{project_id}` | 200 | 404 | **[planned]** |
| POST | `/api/v1/projects/{project_id}/complete/` | 200, sets `completed_at` | 404, 409 already completed | **[planned]** |
| POST | `/api/v1/projects/{project_id}/vcf/` | 201 `VcfFileRead` + `Location`, multipart `file`, optional `X-Checksum-SHA256` | 404, 413, 422 | **[done]** |
| GET | `/api/v1/projects/{project_id}/vcf/?limit=&offset=` | 200 `list[VcfFileRead]` | 404, 422 | **[done]** |
| GET | `/api/v1/projects/{project_id}/vcf/{vcf_id}?limit=&offset=` | 200 `VcfFileDetail` (metadata + variant page) | 404, 422 | **[done]** |
| DELETE | `/api/v1/projects/{project_id}/vcf/{vcf_id}` | 204 | 404 | **[done]** |
| POST | `/api/v1/projects/{project_id}/annotation/` | 201 `AnnotationFileRead` + `Location`, multipart `file`, optional `X-Checksum-SHA256` | 404, 413, 422 | **[done]** |
| GET | `/api/v1/projects/{project_id}/annotation/?limit=&offset=` | 200 `list[AnnotationFileRead]` | 404, 422 | **[done]** |
| GET | `/api/v1/projects/{project_id}/annotation/{annotation_id}` | 200 `AnnotationFileRead` | 404 | **[done]** |
| DELETE | `/api/v1/projects/{project_id}/annotation/{annotation_id}` | 204 | 404 | **[done]** |
| POST | `/api/v1/analysis/{vcf_id}/annotate?assembly=GRCh38` | 200 `AnnotationRunRead` (files, entries, annotations, annotated variants) | 404, 422 | **[done]** |
| GET | `/api/v1/analysis/{vcf_id}/variants?min_quality=&max_quality=&min_af=&max_af=&chrom=&gene=&significance=&limit=50&offset=` | 200 `list[AnnotatedVariantRead]` | 404, 422 (also min above max) | **[done]** |
| GET | `/api/v1/analysis/{vcf_id}/summary` | 200 `VcfSummaryRead` | 404, 422 | **[done]** |
| GET | `/api/v1/analysis/{vcf_id}/high-risk-variants?min_qual=100&min_af=0.1&limit=50&offset=` | 200 `list[AnnotatedVariantRead]` | 404, 422 | **[done]** |

Conventions: `/api/v1` prefix; collection paths end with a slash, item paths do not (FastAPI
answers the old `/{project_id}/` delete path with a 307); 201 with a `Location` a GET resolves; 204
for delete; 404 for unknown ids (also after a concurrent delete); 409 for conflicts; 422 for invalid
input. Lists that can grow (files, variants) are paged with `limit`/`offset`; the project list is not
paged yet.

## 8. Cross-cutting concerns

### Configuration
Environment variables, read once by `Settings` (`app/core/config.py`); `.env` locally, ECS task
definition plus Secrets Manager in AWS.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `DATABASE_URL` | yes | | `postgresql+asyncpg://...`; held as `SecretStr` |
| `LOG_LEVEL` | no | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `LOG_SQL` | no | `false` | Dev only: SQL statements and bound parameters; never in AWS |
| `LOG_PAYLOADS` | no | `false` | Dev only: JSON request and response bodies; never in AWS |
| `TEST_DATABASE_URL` | tests only | `...localhost:5433/gva_test` | Integration tests |
| `S3_BUCKET` | no | `gva-files` | Bucket for uploaded files |
| `S3_ENDPOINT_URL` | no | none (AWS) | Local S3: `http://localhost:9000`, in Compose `http://s3:5000` |
| `AWS_REGION` | no | `us-east-1` | Read as `aws_region` |
| `MAX_UPLOAD_BYTES` | no | 52428800 (50 MB) | Upload limit (413); also caps `.gz` content after decompression |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | local only | | Read by boto3, never by `Settings`; fake values for moto; ECS uses the task role |

### Logging
- stdlib `logging`, configured once in the lifespan (`configure_logging`), output to stdout
  (collected by Docker and, later, CloudWatch).
- `log_requests` middleware: one line per request with method, path, status, duration; level INFO
  for 2xx/3xx, WARNING for 4xx, ERROR for 5xx.
- Services log state changes at INFO and rejected requests at WARNING; repositories log at DEBUG
  only what the service log does not say (row counts, variant batches).
- Never logged by default: request bodies, query strings, `DATABASE_URL`, credentials, file content,
  uploaded filenames. Parse errors log the line number and a fixed reason only.
- Dev-only switches, off by default and never set in `infra/`: `LOG_SQL=true` sets the
  `sqlalchemy.engine` logger to INFO (statements and parameters, through the same handler, so each
  line has the request id; not `echo=True`). `LOG_PAYLOADS=true` registers `log_payloads`, which
  logs JSON request and response bodies (first 2000 characters) at DEBUG on `app.payload`;
  uploaded files are never read, only their content type and size are logged.
  Example: `LOG_SQL=true LOG_PAYLOADS=true docker compose up --build`.
- Request id: `log_requests` takes a safe `X-Request-ID` (1 to 64 of `[A-Za-z0-9._-]`) or generates
  one, keeps it in a `ContextVar`, returns it in the response header; `RequestIdFilter` puts it on
  every record and `LOG_FORMAT` prints it, so the lines of one request can be grepped together.
- **[planned]** JSON log format for CloudWatch Logs Insights.

### Migrations
- Every schema change is an Alembic revision generated with `--autogenerate`, then reviewed by hand.
- Each revision must downgrade cleanly; CI runs `upgrade head`, `check`, `downgrade base`.
- In Docker Compose (and later ECS), a one-off `migrate` container runs `alembic upgrade head`
  before the API starts.

### Testing
| Layer | Scope | Storage |
|---|---|---|
| `tests/unit/` | parsers, schemas, services, in-memory repositories, storage (moto) | in memory |
| `tests/api/` | HTTP contract through the real app | in memory (dependency override) |
| `tests/integration/` | SQL repositories, full stack with lifespan | Postgres `test_db`, rolled back per test |

Line coverage gate: 80% (`[tool.coverage.report] fail_under`), currently about 99% (376 tests).
API and integration tests use `InMemoryFileStorage`. Tests follow FIRST and Arrange, Act, Assert;
every endpoint has a happy-path test plus one per documented error status. Manual test files come
from `scripts/generate_test_datasets.sh` (see README, "Test data").

### CI/CD
| Stage | Tool | Status |
|---|---|---|
| Lint + format + whitespace/EOF | pre-commit (ruff, pre-commit-hooks) | **[done]** |
| Type check | mypy strict | **[done]** |
| Migrations up/check/down | Alembic against a Postgres service container | **[done]** |
| Tests + coverage gate + coverage artifact | pytest-cov | **[done]** |
| Build and push image | Docker, ECR | **[planned]** |
| Deploy | ECS service update, migrations as one-off task | **[planned]** |

## 9. Decision log

| # | Decision | Reason |
|---|---|---|
| 1 | Poetry for dependencies, in-project `.venv` | Course requirement; lock file for reproducible installs |
| 2 | Routes, services, repositories as separate layers | Business logic for VCF/S3 workflows needs a home that is neither HTTP nor SQL |
| 3 | Repository as `Protocol` with an in-memory implementation | Fast, DB-free unit and API tests; storage can change without touching services |
| 4 | `/api/v1` prefix around the specified paths | Room for a breaking v2 without breaking v1 clients |
| 5 | UUID keys for client-facing resources, bigint for variants | Non-guessable public ids; compact index for millions of variant rows |
| 6 | Uniqueness enforced by DB constraints (`projects.name` mapped to 409; `s3_key` and annotations as safety nets) | No race between "check" and "insert" |
| 7 | Settings injected into `create_app` | Tests never depend on `.env`; no import-time side effects |
| 8 | Python 3.15, the latest stable release | Same version locally, in Docker and in CI |
| 9 | Parse uploads synchronously, 201, no status column | KISS for files up to 50 MB; a queue can come when needed |
| 10 | Upload: flush rows, then write S3; a rollback, including a failed COMMIT, deletes the new object. Delete: delete rows, commit, then delete S3 (`AfterCommit`). Services orchestrate both stores | No row ever points at a missing file and no new object outlives a rollback; only a failed cleanup leaves an orphan, logged at ERROR |
| 11 | One `variants` row per ALT allele with its own `af`; a reference-only line (`ALT` is `.`) is one row with `alt` and `af` NULL | Every data line is stored; AF filters are plain SQL |
| 12 | Hand-written VCF and ClinVar parsers | No C extensions; explicit, tested rules with line numbers in errors |
| 13 | ClinVar full format = `AlleleID` first, at least 32 columns, required columns present | NCBI appends columns over time (40 in 2026); the simplified 12-column format is exact |
| 14 | Local S3 is moto server | MinIO stopped publishing Docker images; moto is also the test fake |
| 15 | Decompression capped at `MAX_UPLOAD_BYTES`, all gzip members read | Gzip bomb protection; bgzip files have many members |
| 16 | No unique constraint on (`vcf_file_id`, `chrom`, `pos`, `ref`, `alt`) | Long indel alleles exceed the B-tree entry limit; repeated variants are stored as they appear in the file |
| 17 | Uploads stream: the spooled file is read in 1 MiB chunks, parsed lazily, inserted in batches of 5000 from a worker thread (`in_thread_batches`) and sent to S3 with one `put_object` (see 35) | Memory stays flat for any file size; CPU work never blocks the event loop |
| 18 | `Content-Length` checked in a middleware before the body is read | Starlette spools multipart bodies to disk before the route runs |
| 19 | Domain errors subclass a base in `STATUS_BY_ERROR` (`NotFoundError`, `ConflictError`, `InvalidInputError`, `PayloadTooLargeError`); one handler per base class, and `error_response` for the middleware | Routes stay thin; a new error needs no HTTP code; `FileStorageError` stays a 500 |
| 20 | File models share `ProjectFileMixin`; `file_id` is a `synonym` of each primary key | Generic repository code without renaming columns, so no migration and no API change |
| 21 | Races mapped in the repository: delete by statement with `RETURNING` (no row means 404), a foreign key violation on a file insert means the project is gone (404) | Two requests on the same row get 204 and 404, never a 500 from `StaleDataError` or `IntegrityError` |
| 22 | Lines split on LF and CRLF only; zero padding after the last gzip member ignored | `str.splitlines` also splits on form feed and U+2028, which text fields may contain |
| 23 | Local S3 creates its bucket at startup (`scripts/moto_server.py`) | moto keeps everything in memory; a one-off init container would leave a restarted `s3` without a bucket |
| 24 | Duplicate uploads allowed: each gets its own id, rows and object | Safe and simple; rejecting would need a content hash column and a unique constraint |
| 25 | File lists paged with `limit` (1 to 1000, default 100) and `offset`, oldest first | No response grows with the number of files |
| 26 | Annotation runs synchronously over every annotation file of the VCF's project; a run locks the VCF row (`FOR UPDATE`) and replaces the previous annotations in the same transaction | KISS like decision 9; re-running is idempotent; concurrent runs wait instead of failing on the unique constraint |
| 27 | Matching in the service: ClinVar entries in a dict keyed by (chrom, pos, ref, alt), variants streamed in keyset pages of 5000 | Each ClinVar file is capped by `MAX_UPLOAD_BYTES`, a VCF is not; the matcher is a pure, unit-tested function |
| 28 | `assembly` query parameter (GRCh37 or GRCh38, default GRCh38); only rows of that build match | ClinVar lists every allele once per build at different positions; a VCF does not say its build |
| 29 | Keys normalised on both sides: `chr` prefix dropped, `M` is `MT`, alleles upper case; ClinVar positions from `Start` (simplified) or `PositionVCF` (full), alleles from `ReferenceAlleleVCF`/`AlternateAlleleVCF` | VCF and ClinVar name chromosomes differently; only the VCF-style columns line up with VCF records |
| 30 | Clinical significance stored as the ClinVar VCF writes it (`Likely_pathogenic`), query input normalised the same way | `Likely pathogenic` and `Likely_pathogenic` mean one thing; exact match keeps the index usable |
| 31 | Filters are inclusive; a variant without QUAL or AF fails any bound on it; min above max is 422; gene and significance must hold on the same annotation | Same answer from SQL and from memory; an impossible range is a client error, not an empty page |
| 32 | Summary aggregates run in Postgres (`avg`, `percentile_cont`, `width_bucket` into 10 AF buckets, AF 1.0 in the last); top genes and significance count distinct variants | Millions of rows never leave the database; a variant annotated by two files counts once |
| 33 | Analysis endpoints address a VCF by id alone (`/analysis/{vcf_id}`), as the task specifies | The id is a UUID, unique on its own; the project is read from the VCF row |
| 34 | Manual test datasets overlap by construction: a VCF built from real ClinVar rows, and real ClinVar rows filtered to the positions of real VCFs | Slices of real releases never overlap by chance; expected match counts make annotation checkable by hand |
| 35 | Upload integrity: optional `X-Checksum-SHA256` header (64 hex, pattern in `get_upload`, else 422); the digest of the received bytes (still compressed for `.gz`) is always computed and stored in `sha256`; a mismatch is `ChecksumMismatchError` (422) before parsing, nothing stored. S3 gets one `put_object` with `ChecksumSHA256`, so S3 verifies the whole object; `BadDigest` is `FileStorageError` (500) | Sender to receiver and receiver to S3 are checked separately; a bad client digest is a client error, a bad S3 transfer is a server fault. `put_object` replaces multipart `upload_fileobj` (files are capped at 50 MB). Re-verifying on download is out of scope |

## 10. Changelog by week

### Week 1
Project skeleton, Poetry, Docker and Compose (db, test_db, migrate, api), settings, logging,
`projects` table (`project_id`, `name`, `lead_scientist`, `description`, `created_at`,
`completed_at`) and first migration, `POST`/`GET`/`DELETE` projects endpoints, unit/API/integration
tests (coverage about 98%), pre-commit, GitHub Actions CI.

### Week 2
`vcf_files`, `variants`, `annotation_files` tables; VCF parser (one row per ALT allele, AF per
allele, gzip/bgzip, streamed in batches) and ClinVar parser (full and simplified formats); S3
storage with a moto server in Compose; VCF and annotation file upload, list, get and delete; S3
objects removed after the commit and new ones on rollback. Domain error hierarchy mapped in
`api/errors.py`; shared file code (`ProjectFileMixin`, `ProjectFileRepository[M]`,
`services/project_files.py`); races mapped to 404; paged file lists; request id in logs and
responses. 214 tests after the first review, coverage about 99%.

### Week 3
`annotations` table and migration. ClinVar entries parsed for matching (both formats, assembly
filter, normalised significance). Analysis endpoints: annotate against every annotation file of the
project (read back from S3), filtered variant query, summary computed in SQL, high-risk report.
Review fixes: VCF row lock against concurrent runs, `na` significance rejected, deterministic tie
order. Test dataset script builds overlapping VCF and ClinVar files with expected match counts.
376 tests, coverage about 99%.
Upload integrity: optional `X-Checksum-SHA256` header on both upload endpoints (422 on mismatch or malformed value), `sha256` stored (migration `cb72a79988e2`) and returned in file responses, S3 verifies the object with `put_object`.
