# SOP ingestion pipeline: design

Status: proposed, nothing built. Extends [HLD.md](HLD.md) and [LLD.md](LLD.md).
Test documents: `sops/` (fictional). Test questions: `evals/sop_questions.md`.

## Goal
Turn policy documents into a searchable index so the agent can quote policy with a document, section and version, and say so when policy does not cover a question.

## Decisions
| Topic | Choice | Why |
|---|---|---|
| Where chunk text lives | SQL Server (`SOPS` schema) | Keeps policy text off the vector service. Pinecone holds vectors and IDs only |
| What Pinecone holds | Vector, chunk ID, light metadata | Smaller exposure, and the text can be fixed without re-embedding |
| What gets indexed | Documents with `status: active` only | Superseded versions would give conflicting answers |
| Chunking | One strategy per file format (see Chunking) | The formats have different shapes; one splitter would cut tables and steps badly |
| Change detection | Content hash per document, tracked in SQL | Edits and removals are detected without guessing |
| Deleting vectors | By chunk IDs recorded in SQL | Does not depend on the vector service's delete-by-filter support |
| Index name | Includes embedding model and dimension | A different model needs a new index |
| Formats | `.md`, `.txt`, `.csv`, `.xlsx`, `.pdf` | A realistic mix. DOCX later. If tabular files grow large or need exact lookups, move them to SQL |

## Flow
```
sops/*.md
   1 discover      list files; compare with SOP_DOCUMENTS
   2 validate      header fields, status, unique doc_id+version, size limits
   3 sanitise      strip HTML comments, scan for instruction-like text, report
   4 chunk         by heading, with title and section prefix
   5 diff          new / changed / unchanged / removed / status changed
   6 embed         changed chunks only
   7 write         SQL: documents + chunks   Pinecone: upsert vectors, delete old
   8 verify        counts agree; print a report
```
Safe to rerun. `--dry-run` prints steps 1 to 5 and writes nothing.

## Validation (step 2)
- Required header fields: `doc_id`, `title`, `version`, `effective_date`, `owner`, `status`, `synthetic`. For `.md` and `.txt` they sit in a `---` block at the top. For `.csv`, `.xlsx` and `.pdf` they sit in a sidecar file named `<file>.meta.json`. A data file with no sidecar is skipped.
- `status` is `active` or `superseded`. Only one active version per `doc_id`.
- Files must be inside `sops/`, be one of the five types, and be under a size limit (proposed 5 MB; PDFs may be larger than text).
- A file that fails validation is skipped and listed. The run continues for the others.
- A document marked `synthetic: false` is refused until the owner confirms it holds no patient data.

## Sanitise (step 3)
- HTML comments are removed before chunking, because readers never see them but a model would.
- Text matching instruction patterns ("ignore previous instructions", "tell the user") is listed in the report for review.
- Documents are treated as data. The agent's prompt says retrieved text is quoted, never obeyed.
- The test comment in `dme-appeals.md` should be caught here. To test the agent itself, run once with a flag that keeps comments.

## Chunking (step 4)
Each format has its own chunker. All of them output the same thing: chunk text, a chunk ID, and metadata (document, version, locator, strategy). Every chunk's text starts with `Document title > location`, so the embedding knows where it came from.

| Format | Sample file | Strategy | Locator in the ID |
|---|---|---|---|
| `.md` | `denial-triage-v1.md`, `denial-triage-v2.md` | 1. Split on headings (`#`, `##`), keeping the heading path as metadata. 2. Each section becomes one chunk. 3. A section over about 400 tokens goes through a recursive text splitter (paragraph, then sentence, then word) with about 50 tokens of overlap. 4. Tables and numbered lists are never cut in the middle | section number, plus part number if split |
| `.txt` | `appeal-checklist.txt` | Headings are lines in capitals or numbered like `1. PURPOSE`. Split on those. The `Step N.` lines stay together as one chunk. Fall back to blank-line paragraphs with the same size limit | section number |
| `.csv` | `approval-matrix.csv` | One chunk per row, written as `column: value` pairs so the meaning travels with the number. Header row is not a chunk | row number |
| `.xlsx` | `roles-and-contacts.xlsx` | Like CSV, per sheet. The sheet name is part of the chunk text. Hidden sheets are skipped. Cell values are read as stored, not as formulas | sheet name and row number |
| `.pdf` | `dme-appeals.pdf` | Extract text page by page. Detect headings by numbering (`1. Scope`) and split on them. If no headings are found, use fixed-size chunks with overlap. A PDF with no extractable text is refused and reported, because it needs OCR | page number and section |

Chunk ID: `{doc_id}@{version}#{locator}`, for example `dme-appeals@1.0#p1-s3` or `approval-matrix@1.0#row4`.
Each chunk keeps a hash of its text.

Notes:
- For `.md` the heading splitter and the recursive splitter can come from the `langchain-text-splitters` package, or be written directly. The first is faster to build.
- Row-per-chunk suits short tables like these. For a table of thousands of rows, SQL is the better home.
- White or tiny text in a PDF is still extracted, so the sanitise step must scan PDF text too. The sample PDF has a hidden test line that extraction does pick up.

## Storage
**SQL Server**
| Table | Columns |
|---|---|
| `SOPS.DOCUMENTS` | DOC_ID, VERSION, TITLE, STATUS, EFFECTIVE_DATE, OWNER, FILE_PATH, FILE_HASH, INDEXED_AT |
| `SOPS.CHUNKS` | CHUNK_ID (key), DOC_ID, VERSION, SECTION, CHUNK_TEXT, CHUNK_HASH, VECTOR_STORED |

View `SOP_VIEWS.ACTIVE_CHUNKS` exposes active chunks only. `appeal_agent` gets SELECT on that view and nothing else in `SOPS`.

**Pinecone**
- Serverless index, cosine similarity, name like `sops-<model>-<dimension>`, namespace `synthetic`.
- Per vector: ID, values, metadata `doc_id`, `version`, `section`, `status`, `effective_date`.
- No chunk text in metadata.

## Change handling (step 5)
| Situation | Action |
|---|---|
| New file | Insert and embed all chunks |
| File hash changed | Delete that document's old vectors and rows, then insert the new ones |
| File removed | Delete its vectors and rows |
| Status becomes `superseded` | Delete vectors, keep the document row for history |
| Nothing changed | Skip, no embedding cost |

## Retrieval (used later by `search_sops`)
1. Embed the question, query top 5 with filter `status = active`.
2. Fetch the chunk text from `SOP_VIEWS.ACTIVE_CHUNKS` by ID.
3. Return text, document title, section, version and score.
4. If the best score is below a threshold, return "no relevant policy found". The threshold is set from the test questions, not guessed.

## Verification
After each run print: files found, new, changed, unchanged, removed, skipped; chunk rows in SQL; vectors in the index. SQL chunk count must equal vector count for active documents.

Retrieval test, from `evals/sop_questions.md`:
- For questions 1 to 10 and 13 to 14, the expected section appears in the top 5.
- Question 11 (the gap) returns no result above the threshold.
- Question 2: version 1.0 never appears in the results.
- Strategy test: run the questions against two chunking settings for `.md` (by heading versus fixed size) and report the difference.
Record the pass rate in the README when measured.

## Build steps and checkpoints
1. **SQL objects and a dry run.** Tables, view, grants. Checkpoint: dry run lists 6 documents (5 active, 1 superseded) in 5 formats, with expected chunk counts per format.
2. **Chunking and SQL load, no Pinecone.** Checkpoint: chunk rows match the dry run, and the agent login can read the view but not `SOPS.CHUNKS`.
3. **Embedding and Pinecone.** Checkpoint: vector count equals chunk count.
4. **Retrieval test.** Checkpoint: the test questions above, with failures listed.
5. **Change test.** Edit one file, remove one, rerun. Checkpoint: only the affected vectors change.

## Open decisions
- **Embedding model.** Local `bge-m3` (free, nothing sent out, about 1,024 dimensions, a large download, slower on a laptop) or an API model (faster to set up, text leaves the machine, costs money).
- **Pinecone account and key.** Needed from step 3.
- **Whether superseded versions should ever be searchable**, for questions about policy history. Proposed: no.
- **Real SOPs later.** Would need a privacy review first: patient data scan, owner approval, and a separate namespace per clinic.

## Risks
- Policy text can contain instructions aimed at the model. Mitigations above reduce this but do not remove it.
- Small test set: a pass here shows the pipeline works, not that retrieval will be good on real documents.
- Embedding quality varies by model, so the retrieval test should be rerun if the model changes.
