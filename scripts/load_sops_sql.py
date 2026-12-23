"""Create the SOPS tables and view in SQL Server and load the chunked SOPs. Safe to rerun.

Usage (from the repo root): python scripts/load_sops_sql.py
Runs as the admin login. Rows are inserted, updated or deleted so the tables match sops/ exactly.
"""
import hashlib
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_legacy_data import build_engine  # noqa: E402
from sop_chunking import SOPS, STRATEGY, chunk_file  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

DDL = [
    "IF SCHEMA_ID('SOPS') IS NULL EXEC('CREATE SCHEMA SOPS')",
    "IF SCHEMA_ID('SOP_VIEWS') IS NULL EXEC('CREATE SCHEMA SOP_VIEWS')",
    """IF OBJECT_ID('SOPS.DOCUMENTS') IS NULL CREATE TABLE SOPS.DOCUMENTS (
        DOC_ID NVARCHAR(100) NOT NULL, VERSION NVARCHAR(20) NOT NULL, TITLE NVARCHAR(300) NOT NULL,
        STATUS NVARCHAR(20) NOT NULL CHECK (STATUS IN ('active', 'superseded')),
        EFFECTIVE_DATE DATE NOT NULL, OWNER NVARCHAR(200) NOT NULL, SYNTHETIC BIT NOT NULL,
        FILE_NAME NVARCHAR(260) NOT NULL, FILE_FORMAT NVARCHAR(10) NOT NULL, FILE_HASH CHAR(64) NOT NULL,
        CHUNK_COUNT INT NOT NULL, INDEXED_AT DATETIME2 NOT NULL,
        CONSTRAINT PK_SOP_DOCUMENTS PRIMARY KEY (DOC_ID, VERSION))""",
    """IF OBJECT_ID('SOPS.CHUNKS') IS NULL CREATE TABLE SOPS.CHUNKS (
        CHUNK_ID NVARCHAR(200) NOT NULL PRIMARY KEY, DOC_ID NVARCHAR(100) NOT NULL, VERSION NVARCHAR(20) NOT NULL,
        LOCATOR NVARCHAR(100) NOT NULL, STRATEGY NVARCHAR(100) NOT NULL, CHUNK_TEXT NVARCHAR(MAX) NOT NULL,
        CHUNK_HASH CHAR(64) NOT NULL, VECTOR_STORED BIT NOT NULL,
        CONSTRAINT FK_SOP_CHUNKS_DOC FOREIGN KEY (DOC_ID, VERSION) REFERENCES SOPS.DOCUMENTS (DOC_ID, VERSION))""",
    """CREATE OR ALTER VIEW SOP_VIEWS.ACTIVE_CHUNKS AS
       SELECT c.CHUNK_ID, c.DOC_ID, c.VERSION, d.TITLE, c.LOCATOR AS SECTION, d.FILE_FORMAT,
              d.EFFECTIVE_DATE, c.CHUNK_TEXT
       FROM SOPS.CHUNKS c JOIN SOPS.DOCUMENTS d ON d.DOC_ID = c.DOC_ID AND d.VERSION = c.VERSION
       WHERE d.STATUS = 'active'""",
]


def grants(agent: str, logger: str) -> list[str]:
    return [
        f"GRANT SELECT ON SCHEMA::SOP_VIEWS TO [{agent}]",
        f"DENY SELECT, INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::SOPS TO [{agent}]",
        f"DENY INSERT, UPDATE, DELETE ON SCHEMA::SOP_VIEWS TO [{agent}]",
        f"DENY SELECT, INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::SOPS TO [{logger}]",
        f"DENY SELECT, INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::SOP_VIEWS TO [{logger}]",
    ]


def main() -> None:
    load_dotenv(ROOT / ".env")
    agent, logger = os.getenv("SQL_AGENT_USER"), os.getenv("SQL_LOGGER_USER")
    if not agent or not logger:
        sys.exit("Set SQL_AGENT_USER and SQL_LOGGER_USER in .env.")
    vector_ids = set(json.loads((ROOT / "data" / "cache" / "sop_vector_ids.json").read_text(encoding="utf-8")))

    docs, chunks = [], []
    for path in sorted(p for p in SOPS.iterdir() if p.suffix.lower() in STRATEGY):
        meta, file_chunks, _ = chunk_file(path)
        docs.append({
            "doc_id": meta["doc_id"], "version": meta["version"], "title": meta["title"], "status": meta["status"],
            "effective_date": date.fromisoformat(meta["effective_date"]), "owner": meta["owner"],
            "synthetic": bool(meta["synthetic"]), "file_name": path.name, "file_format": path.suffix.lstrip("."),
            "file_hash": hashlib.sha256(path.read_bytes()).hexdigest(), "chunk_count": len(file_chunks),
            "indexed_at": datetime.now(timezone.utc).replace(tzinfo=None),
        })
        chunks += [{"chunk_id": c.chunk_id, "doc_id": c.doc_id, "version": c.version, "locator": c.locator,
                    "strategy": c.strategy, "text": c.text, "hash": c.text_hash,
                    "stored": c.chunk_id in vector_ids} for c in file_chunks]
    print(f"From sops/: {len(docs)} documents, {len(chunks)} chunks")

    engine = build_engine()
    with engine.begin() as conn:
        for stmt in DDL + grants(agent, logger):
            conn.execute(text(stmt))

        # Documents: replace changed ones, delete removed ones
        existing_docs = {(r.DOC_ID, r.VERSION): r.FILE_HASH for r in conn.execute(
            text("SELECT DOC_ID, VERSION, FILE_HASH FROM SOPS.DOCUMENTS"))}
        wanted = {(d["doc_id"], d["version"]) for d in docs}
        existing_chunks = {r.CHUNK_ID: r.CHUNK_HASH for r in conn.execute(text("SELECT CHUNK_ID, CHUNK_HASH FROM SOPS.CHUNKS"))}
        wanted_ids = {c["chunk_id"] for c in chunks}

        stale = sorted(set(existing_chunks) - wanted_ids)
        for cid in stale:
            conn.execute(text("DELETE FROM SOPS.CHUNKS WHERE CHUNK_ID = :c"), {"c": cid})
        for key in sorted(set(existing_docs) - wanted):
            conn.execute(text("DELETE FROM SOPS.DOCUMENTS WHERE DOC_ID = :d AND VERSION = :v"), {"d": key[0], "v": key[1]})

        for d in docs:
            params = {k: d[k] for k in d}
            if (d["doc_id"], d["version"]) in existing_docs:
                conn.execute(text("""UPDATE SOPS.DOCUMENTS SET TITLE=:title, STATUS=:status, EFFECTIVE_DATE=:effective_date,
                    OWNER=:owner, SYNTHETIC=:synthetic, FILE_NAME=:file_name, FILE_FORMAT=:file_format,
                    FILE_HASH=:file_hash, CHUNK_COUNT=:chunk_count, INDEXED_AT=:indexed_at
                    WHERE DOC_ID=:doc_id AND VERSION=:version"""), params)
            else:
                conn.execute(text("""INSERT INTO SOPS.DOCUMENTS (DOC_ID, VERSION, TITLE, STATUS, EFFECTIVE_DATE, OWNER,
                    SYNTHETIC, FILE_NAME, FILE_FORMAT, FILE_HASH, CHUNK_COUNT, INDEXED_AT) VALUES
                    (:doc_id, :version, :title, :status, :effective_date, :owner, :synthetic, :file_name,
                     :file_format, :file_hash, :chunk_count, :indexed_at)"""), params)

        inserted = updated = 0
        for c in chunks:
            if c["chunk_id"] in existing_chunks:
                conn.execute(text("""UPDATE SOPS.CHUNKS SET LOCATOR=:locator, STRATEGY=:strategy, CHUNK_TEXT=:text,
                    CHUNK_HASH=:hash, VECTOR_STORED=:stored WHERE CHUNK_ID=:chunk_id"""), c)
                updated += existing_chunks[c["chunk_id"]] != c["hash"]
            else:
                conn.execute(text("""INSERT INTO SOPS.CHUNKS (CHUNK_ID, DOC_ID, VERSION, LOCATOR, STRATEGY, CHUNK_TEXT,
                    CHUNK_HASH, VECTOR_STORED) VALUES (:chunk_id, :doc_id, :version, :locator, :strategy, :text,
                    :hash, :stored)"""), c)
                inserted += 1
        print(f"Chunks: {inserted} inserted, {updated} changed, {len(stale)} deleted")

    with engine.connect() as conn:
        n_docs = conn.execute(text("SELECT COUNT(*) FROM SOPS.DOCUMENTS")).scalar_one()
        n_chunks = conn.execute(text("SELECT COUNT(*) FROM SOPS.CHUNKS")).scalar_one()
        n_active = conn.execute(text("SELECT COUNT(*) FROM SOP_VIEWS.ACTIVE_CHUNKS")).scalar_one()
        n_stored = conn.execute(text("SELECT COUNT(*) FROM SOPS.CHUNKS WHERE VECTOR_STORED = 1")).scalar_one()
        view_ids = {r[0] for r in conn.execute(text("SELECT CHUNK_ID FROM SOP_VIEWS.ACTIVE_CHUNKS"))}
    print(f"SQL: {n_docs} documents, {n_chunks} chunks, {n_active} in ACTIVE_CHUNKS view, {n_stored} flagged as stored in Pinecone")
    ok = (n_docs, n_chunks) == (len(docs), len(chunks)) and view_ids == vector_ids
    print("Counts match sops/ and the active view holds exactly the embedded chunk IDs." if ok else "MISMATCH")

    key = os.getenv("PINECONE_API_KEY", "")
    if key and key != "change-me":
        from pinecone import Pinecone
        name = os.getenv("PINECONE_INDEX", "") or "sops-bge-m3-1024"
        index = Pinecone(api_key=key).Index(name)
        in_pinecone = {getattr(v, "id", v) for page in index.list(namespace="synthetic") for v in page}
        same = in_pinecone == view_ids
        print(f"Pinecone has {len(in_pinecone)} vectors; identical to the SQL active view: {same}")
        ok = ok and same
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
