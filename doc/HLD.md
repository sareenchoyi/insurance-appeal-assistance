# High-level design: Health Appeal Lens

Status: proposed. Built so far: SQL Server in Docker and raw ingestion.

## Goal
Answer plain-language questions about past New York external appeal decisions, comparing outcomes by health plan and treatment, with case numbers as evidence.

Out of scope: predicting whether an appeal will succeed, denial rates (no denominator), other states, and explaining why a case was decided.

## Data classification
| Kind | What we have | How the agent reads it |
|---|---|---|
| Structured | 63,516 exported rows (62,266 after removing exact duplicates), 11 columns, decision years 2019-2026 | Text-to-SQL |
| Unstructured | None. The export has no case summaries, and the project has no SOP documents | Nothing in version 1 |

## Architecture
```
DFS Excel export -> ingestion script -> raw table -> cleaning script -> clean tables
                                                                          |
                                                                     read-only views
                                                                          |
User -> Streamlit chat -> LangGraph agent -> SQL guard -> SQL Server ------+
                               |
                          language model          Streamlit app -> audit log
```

## Decisions
| Decision | Choice | Reason | Cost of the choice |
|---|---|---|---|
| Reading relational data | Text-to-SQL, one query tool | Quick to prototype and handles follow-up questions | The model can write a wrong query, so it needs the evaluation set and SQL guard |
| Alternative not taken | Fixed custom tools (for example over MCP) | More predictable | Each new kind of question needs a new tool |
| Vector search | Not in version 1 | No text to search | No "show me similar reasoning" |
| Write protection | Database permissions, plus a check before execution | The database enforces it even if the check has a bug | Separate logins to manage |
| Hosting | Local Docker, then EC2 through an SSH tunnel | Free while building | Not shareable until deployed |

## Possible later addition: guidance search (RAG)
The nearest thing to SOPs would be official public guidance on filing an external appeal. It would let the assistant answer process questions with citations. No such documents have been collected or reviewed.

If added:
- **Sources:** an explicit list of approved documents, each with URL and retrieval date. Nothing else is indexed.
- **Formats:** PDF, MD and TXT first. Tabular files (XLSX, CSV) belong in SQL, not the vector index.
- **Chunking:** by heading, keeping document title and section with each chunk.
- **Edits and deletions:** store a content hash per document. On change, delete all of that document's chunks and re-embed. On removal, delete them.
- **Answers:** cite document and section. If retrieval finds nothing relevant, say so.

## Risks
- Billing staff need is an unvalidated assumption.
- Outcome counts without reasoning may be of limited use to them.
- Only appeals that reached external review are included, so the numbers are not representative of all denials.
