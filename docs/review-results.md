# Week 2 review results: fixes for future work

Source: checklist review of branch `week_2_implementation` with the `student-reviewer-week2` agent, run with Docker
on 2026-11-30 (full report: `../REVIEW-SciInf_practical-week_2_implementation-week2-docker.md`, outside this repo).
Score: 94.5 / 100. The build, the Compose stack and an 18-request smoke test all passed, and the 216 tests reached
99.32% line coverage against PostgreSQL.

Line numbers refer to the branch as reviewed and will drift as the code changes. Each item names the function so it
can be found again.

## Summary

| # | Priority | Check | Points | Area | Item |
|---|---|---|---|---|---|
| 1 | blocker | C1.08 | 2 | `app/parsers/vcf.py` | Reference-only lines (`ALT` is `.`) are not stored |
| 2 | major | C5.05 | 1 | `app/api/uploads.py` | Uploads are read fully into memory instead of streamed |
| 3 | major | C5.10 | 0.5 | `app/services/vcf_file.py`, `annotation_file.py` | A failed commit leaves an orphaned S3 object |
| 4 | major | C5.09 | 0.5 | `app/services/vcf_file.py`, `annotation_file.py` | Duplicate uploads: no recorded decision |
| 5 | minor | C3.06 | 1 | `app/core/logging.py` | No request id in log lines |
| 6 | minor | C5.07 | 0.25 | `app/repositories/project_file.py` | File list endpoints are unbounded |
| 7 | minor | C3.07 | 0.25 | `app/services/vcf_file.py`, `annotation_file.py` | Upload summary log is missing fields |
| 8 | minor | extra | 0 | `app/api/uploads.py` | 413 responses bypass the central error table |
| 9 | minor | extra | 0 | `app/parsers/vcf.py` | Duplicate variants reject the whole file |

Items 1, 4 and 9 start with a design decision; the rest are straightforward code changes.

## Status (2026-11-30): all items done

| # | Decision or fix |
|---|---|
| 1 | Stored: `variants.alt` nullable (migration `make variant alt nullable`, downgrade writes `.` back), one row with `alt` and `af` null |
| 2 | Streamed: Starlette's spooled file is read in chunks by `iter_lines`, `parse_vcf` is lazy, variants are inserted in batches from a worker thread, S3 gets `upload_fileobj`. Memory use was not measured |
| 3 | `TransactionalFileStorage.put` queues a delete on rollback; `get_session` runs it when the handler or the COMMIT raises; integration test with a deferred constraint |
| 4 | Option B: allowed on purpose, stated in the README and the `upload` docstring, pinned by API tests |
| 5 | `X-Request-ID` in a `ContextVar`, `RequestIdFilter`, `%(request_id)s` in `LOG_FORMAT`, response header |
| 6 | `limit` (1 to 1000) and `offset` on both list routes |
| 7 | `duration_ms` on both, `invalid` and `bytes` on annotation uploads. The filename stays out of the log: an existing test and the project logging rule forbid it (users name files after patients) |
| 8 | `PayloadTooLargeError` in `STATUS_BY_ERROR`; the middleware uses `error_response` |
| 9 | Allowed: the duplicate check is removed, repeated variants are stored |

## 1. Store reference-only VCF lines (C1.08, blocker)

- Where: `_parse_record` in `app/parsers/vcf.py` (the skip is `if alt == MISSING:`, line 83).
- Problem: a data line whose `ALT` is `.` produces no row, so the number of stored variants can be lower than the
  number of data lines. The skip is deliberate and described in `docs/week-02-implementation.md`, but the course task
  says "extract all variants", and the review checklist requires one row per data line.
- Decision: store these lines, or keep skipping them and state the rule in the README as well.
- Fix (if storing): make `variants.alt` nullable, add an Alembic migration with a downgrade, and return one record with
  `alt=None` and `af=None` for these lines. Update the `variant_count` logic and the guide.
- Done when: a VCF with one `ALT=.` line stores that line with a NULL `alt`; a parser unit test and the
  integration test cover it.

## 2. Stream uploads instead of reading them into memory (C5.05, major)

- Where: `read_upload` in `app/api/uploads.py` (`data = await file.read(max_bytes + 1)`, line 41), and the parsers in
  `app/parsers/vcf.py` and `app/parsers/clinvar.py`.
- Problem: the whole upload (up to 50 MB) is held as `bytes`, decoded into a list of lines, and all variants are
  built in one list before the insert. A `.vcf.gz` file is fully decompressed in memory.
- Fix: spool the upload to a temporary file in chunks (`shutil.copyfileobj`) while enforcing the size limit; let
  `parse_vcf` and `parse_clinvar` accept `Iterable[str]` (a generator over `open(..., "rt")` or
  `gzip.open(..., "rt")`); insert variants in batches as they are produced; send the file to S3 with
  `upload_fileobj`.
- Done when: the parsers take an iterator, existing tests pass, and memory use stays flat for a large VCF file.

## 3. Clean up the S3 object when the commit fails (C5.10, major)

- Where: `VcfFileService.upload` in `app/services/vcf_file.py` (`await self._storage.put(...)`, line 52) and the
  same call in `AnnotationFileService.upload` in `app/services/annotation_file.py` (line 54).
- Problem: rows are flushed, then the object is written, then the request transaction commits. If the commit fails,
  the object stays in S3 with no row pointing to it. The docstring accepts this trade-off, but the review counts a
  documented gap as a gap. Deletes are already handled correctly (`DeleteAfterCommitStorage`).
- Fix: extend the after-commit mechanism with an on-rollback list and register `storage.delete(key)` there right
  after the `put`; or add a periodic sweep that removes objects with no matching row.
- Done when: a test that forces the commit to fail after the `put` finds no object left in storage.

## 4. Decide how duplicate uploads behave (C5.09, major)

- Where: `VcfFileService.upload` (line 32) and `AnnotationFileService.upload`.
- Problem: uploading the same file twice to a project gives two rows and two S3 objects (seen in the smoke test: two
  201 responses with different ids). That is safe, but it is not a recorded decision.
- Option A: store a SHA-256 of the content, add a unique constraint on `(project_id, sha256)` with a migration, catch
  the `IntegrityError` and return 409.
- Option B: keep the behaviour and add one sentence to the README (or the `upload` docstring) saying duplicates are
  allowed on purpose and get separate rows and objects.
- Done when: either option is in place, and an API test pins the chosen behaviour.

## 5. Add a request id to log lines (C3.06, minor)

- Where: `LOG_FORMAT` in `app/core/logging.py` (line 10) and the `log_requests` middleware.
- Problem: the access log line and the service log lines of one request cannot be tied together.
- Fix: in the middleware, take `X-Request-ID` from the request or generate a UUID, store it in a `ContextVar`, return
  it in the response header, add a logging filter that copies it onto each record, and add `%(request_id)s` to
  `LOG_FORMAT`.
- Done when: every log line of one request shows the same id, and a test checks the response header.

## 6. Bound the file list endpoints (C5.07, minor)

- Where: the list query in `app/repositories/project_file.py` (`select(self.model)`, line 36), used by
  `GET /projects/{project_id}/vcf/` and `GET /projects/{project_id}/annotation/`.
- Problem: both endpoints return every file of the project. The variants endpoint is already paginated
  (`limit` 1 to 1000).
- Fix: add `limit` and `offset` query parameters with a maximum page size, as on the variants endpoint. Documenting
  that the list is unbounded is not enough: the review requires an enforced limit.
- Done when: both list routes accept `limit` and `offset`, reject a limit above the maximum with 422, and have API
  tests.

## 7. Complete the upload summary log (C3.07, minor)

- Where: the `logger.info(` call in `VcfFileService.upload` (`app/services/vcf_file.py:53`) and in
  `AnnotationFileService.upload` (`app/services/annotation_file.py:55`).
- Problem: the summary has the file id, the counts and the size, but not the original file name, the number of
  skipped rows or the duration.
- Fix: time the upload with `time.perf_counter()` and log `filename`, `skipped` (reference-only lines or invalid
  annotation rows) and `duration_ms`.

## 8. Map the 413 through the error table (extra observation)

- Where: `app/api/uploads.py`: the `HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, ...)` in the dependency
  (line 43) and the `JSONResponse(` in the middleware (line 32).
- Problem: the 413 is built in two places, outside the central domain-error mapping in `app/api/errors.py`.
- Fix: add a `PayloadTooLargeError` domain error, raise it in both places, and map it in `STATUS_BY_ERROR`.

## 9. Reconsider rejecting duplicate variants (extra observation)

- Where: `app/parsers/vcf.py:64` (`raise InvalidFileFormatError("duplicate variant (CHROM, POS, REF, ALT)", no)`).
- Problem: a VCF with a repeated `(CHROM, POS, REF, ALT)` is rejected with 422. Real-world VCF files can contain such
  lines, so valid uploads may be refused. The rule is described in the guide, but not in the README.
- Decision: allow duplicates (and drop or relax the matching unique constraint), or keep the rule and state it in the
  README.

## Not covered by the review

- The GitHub Actions workflow was not run; CI was judged by reading `.github/workflows/`.
- Memory use on large files was not measured (relevant to item 2).
- The commit-failure path in item 3 was judged from the code; no test exercises it yet.
