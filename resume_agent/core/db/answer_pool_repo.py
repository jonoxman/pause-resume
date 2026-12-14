"""Answer pool and per-job application_answers repository."""

from __future__ import annotations

import difflib
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional, Sequence

from .connection import (
    DEFAULT_DB_PATH,
    _get_connection,
    _init_db,
    _pkg_attr,
    _run_write_transaction,
    _utc_now_iso,
)
from .schema import (
    ALLOWED_ANSWER_SOURCES,
    ALLOWED_POOL_TAGS,
    _SENTINEL_ANSWERS,
)

def normalize_question_text(question_text: str) -> str:
    """Normalizes question text by collapsing whitespace, stripping trailing '*', and lowercasing."""
    return re.sub(r"\s+", " ", (question_text or "").strip().rstrip("*").strip()).lower()



def upsert_application_answer(
    job_db_id: int,
    question_text: str,
    answer_text: Optional[str],
    source: str = "human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """
    Idempotently inserts or updates an application_answers row matched by (job_db_id, normalized question).
    Does not overwrite an existing non-empty answer_text with None. Returns the row ID.
    """
    if not isinstance(question_text, str) or not question_text.strip():
        raise ValueError("question_text must be a non-empty string.")
    if source is not None and source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")

    norm_q = normalize_question_text(question_text)
    clean_q = question_text.strip()
    _init_db(db_path)
    now = _utc_now_iso()

    conn = _get_connection(db_path)
    try:
        with conn:
            existing_rows = conn.execute(
                """
                SELECT id, question_text, answer_text
                  FROM application_answers
                 WHERE job_db_id = ?
                 ORDER BY id ASC
                """,
                (int(job_db_id),),
            ).fetchall()
            matched = None
            for r in existing_rows:
                if normalize_question_text(r["question_text"]) == norm_q:
                    matched = r
                    break

            if matched is not None:
                row_id = int(matched["id"])
                existing_has_answer = bool(
                    matched["answer_text"] is not None and str(matched["answer_text"]).strip()
                )
                if answer_text is None and existing_has_answer:
                    return row_id

                conn.execute(
                    """
                    UPDATE application_answers
                       SET question_text = ?,
                           answer_text = ?,
                           source = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (clean_q, answer_text, source, now, row_id),
                )
                return row_id

            cur = conn.execute(
                """
                INSERT INTO application_answers (job_db_id, question_text, answer_text, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(job_db_id), clean_q, answer_text, source, now),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def find_reusable_answer(
    question_text: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[str]:
    """
    Returns the most recent non-empty human/vault answer matching normalized question_text,
    ignoring sentinel placeholders ('FILL_ME', 'PAUSE_FOR_HUMAN').
    """
    norm_q = normalize_question_text(question_text)
    if not norm_q:
        return None

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT question_text, answer_text
              FROM application_answers
             WHERE source IN ('human', 'vault')
               AND answer_text IS NOT NULL
               AND TRIM(answer_text) != ''
             ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
        for r in rows:
            ans = str(r["answer_text"]).strip()
            if not ans or ans in ("FILL_ME", "PAUSE_FOR_HUMAN"):
                continue
            if normalize_question_text(r["question_text"]) == norm_q:
                return ans
        return None
    finally:
        conn.close()


def find_answer_for_job_or_vault(
    job_db_id: int,
    question_text: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[Optional[str], Optional[str]]:
    """
    Looks up a non-empty, non-sentinel answer for `job_db_id` matching normalized
    `question_text` (prioritizing source='human', then 'vault', then 'llm_draft').
    Falls back to `find_reusable_answer` and returns (ans, 'vault') if found,
    else (None, None).
    """
    norm_q = normalize_question_text(question_text)
    if not norm_q:
        return (None, None)

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT question_text, answer_text, source
              FROM application_answers
             WHERE job_db_id = ?
               AND answer_text IS NOT NULL
               AND TRIM(answer_text) != ''
             ORDER BY CASE source
                        WHEN 'human' THEN 0
                        WHEN 'vault' THEN 1
                        WHEN 'llm_draft' THEN 2
                        ELSE 3
                      END ASC,
                      updated_at DESC,
                      id DESC
            """,
            (int(job_db_id),),
        ).fetchall()
        for r in rows:
            ans = str(r["answer_text"]).strip()
            if not ans or ans in ("FILL_ME", "PAUSE_FOR_HUMAN"):
                continue
            if normalize_question_text(r["question_text"]) == norm_q:
                return (ans, str(r["source"]) if r["source"] is not None else None)
    finally:
        conn.close()

    reusable = find_reusable_answer(question_text, db_path=db_path)
    if reusable is not None:
        return (reusable, "vault")
    return (None, None)



def list_answers_for_job(
    job_db_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns all application_answers rows for a job ordered by id ASC."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM application_answers WHERE job_db_id = ? ORDER BY id ASC",
            (int(job_db_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_answer_by_id(
    answer_id: int,
    answer_text: Optional[str],
    source: str = "human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict:
    """Updates answer_text, source, and updated_at for an application_answers row and returns it."""
    if source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")

    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE application_answers
                   SET answer_text = ?,
                       source = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (answer_text, source, now, int(answer_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Answer ID {answer_id} does not exist in {db_path}")
            row = conn.execute(
                "SELECT * FROM application_answers WHERE id = ?",
                (int(answer_id),),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def find_similar_human_answers(
    question_text: str,
    min_ratio: float = 0.75,
    limit: int = 3,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Finds prior non-empty, non-sentinel human answers fuzzy-matched against question_text,
    deduplicated by normalized question keeping newest, sorted by similarity DESC.
    """
    norm_target = normalize_question_text(question_text)
    if not norm_target or int(limit) <= 0:
        return []

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, job_db_id, question_text, answer_text, source, updated_at
              FROM application_answers
             WHERE source IN ('human', 'vault')
               AND answer_text IS NOT NULL
               AND TRIM(answer_text) != ''
             ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
    finally:
        conn.close()

    seen_questions: set[str] = set()
    matches: list[dict] = []
    threshold = float(min_ratio)

    for r in rows:
        ans = str(r["answer_text"]).strip()
        if not ans or ans in ("FILL_ME", "PAUSE_FOR_HUMAN"):
            continue
        norm_q = normalize_question_text(r["question_text"])
        if not norm_q or norm_q in seen_questions:
            continue
        seen_questions.add(norm_q)

        ratio = float(difflib.SequenceMatcher(None, norm_target, norm_q).ratio())
        if ratio >= threshold:
            matches.append(
                {
                    "id": int(r["id"]),
                    "job_db_id": int(r["job_db_id"]) if r["job_db_id"] is not None else None,
                    "question_text": r["question_text"],
                    "answer_text": ans,
                    "source": r["source"],
                    "updated_at": r["updated_at"],
                    "similarity": ratio,
                    "ratio": ratio,
                }
            )

    matches.sort(key=lambda item: item["similarity"], reverse=True)
    return matches[: int(limit)]


def get_jobs_with_unanswered_questions(
    job_id: Optional[int] = None,
    statuses: Optional[Sequence[str]] = ("PREFILTER_PASSED", "TAILORED", "READY_FOR_REVIEW"),
    include_answered: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Returns jobs that have application_answers rows (unanswered by default, or all
    when include_answered=True), scoped to open actionable statuses when job_id is None,
    attaching 'unanswered_questions'.
    """
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        clauses = ["a.job_db_id IS NOT NULL"]
        params: list[Any] = []
        if not include_answered:
            clauses.append("(a.answer_text IS NULL OR TRIM(a.answer_text) = '')")

        if job_id is not None:
            clauses.append("a.job_db_id = ?")
            params.append(int(job_id))
        elif statuses is not None:
            status_list = [str(s) for s in statuses]
            if not status_list:
                return []
            status_placeholders = ", ".join("?" for _ in status_list)
            clauses.append(f"j.status IN ({status_placeholders})")
            params.extend(status_list)

        ans_rows = conn.execute(
            f"""
            SELECT a.*
              FROM application_answers a
              JOIN jobs j ON a.job_db_id = j.id
             WHERE {' AND '.join(clauses)}
             ORDER BY a.job_db_id ASC, a.id ASC
            """,
            tuple(params),
        ).fetchall()

        if not ans_rows:
            return []

        grouped: dict[int, list[dict]] = {}
        for r in ans_rows:
            jid = int(r["job_db_id"])
            grouped.setdefault(jid, []).append(dict(r))

        job_ids = list(grouped.keys())
        placeholders = ", ".join("?" for _ in job_ids)
        job_rows = conn.execute(
            f"""
            SELECT *
              FROM jobs
             WHERE id IN ({placeholders})
             ORDER BY (fit_score IS NULL) ASC, fit_score DESC, id ASC
            """,
            tuple(job_ids),
        ).fetchall()

        results: list[dict] = []
        for jr in job_rows:
            job_dict = dict(jr)
            job_dict["unanswered_questions"] = grouped.get(int(jr["id"]), [])
            results.append(job_dict)
        return results
    finally:
        conn.close()



def list_reusable_answers(
    search: Optional[str] = None,
    source: Optional[str] = None,
    limit: int = 200,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """
    Lists non-empty, non-sentinel reusable answers (with optional source and case-insensitive
    search on question_text / answer_text), LEFT JOINing jobs for company and role.
    """
    if source is not None and source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")
    lim = int(limit)
    if lim <= 0:
        return []

    _init_db(db_path)
    clauses = [
        "a.answer_text IS NOT NULL",
        "TRIM(a.answer_text) != ''",
        "TRIM(a.answer_text) NOT IN ('FILL_ME', 'PAUSE_FOR_HUMAN')",
    ]
    params: list[Any] = []

    if source is not None:
        clauses.append("a.source = ?")
        params.append(source)
    else:
        clauses.append("a.source IN ('human', 'vault')")

    if search is not None and str(search).strip():
        term = str(search).strip().lower()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{escaped}%"
        clauses.append(
            "(LOWER(COALESCE(a.question_text, '')) LIKE ? ESCAPE '\\' "
            "OR LOWER(COALESCE(a.answer_text, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pat, pat])

    sql = f"""
        SELECT a.id, a.job_db_id, a.question_text, a.answer_text, a.source, a.updated_at,
               j.company, j.role
          FROM application_answers a
          LEFT JOIN jobs j ON a.job_db_id = j.id
         WHERE {' AND '.join(clauses)}
         ORDER BY (a.job_db_id IS NOT NULL) ASC, a.updated_at DESC, a.id DESC
    """

    conn = _get_connection(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        seen: set[tuple[str, str]] = set()
        deduped: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            key = (
                normalize_question_text(item.get("question_text") or ""),
                str(item.get("answer_text") or "").strip(),
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
            if len(deduped) >= lim:
                break
        return deduped
    finally:
        conn.close()


def create_reusable_answer(
    question_text: str,
    answer_text: str,
    source: str = "human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Upserts a standalone Answer Vault row (job_db_id IS NULL) matched by normalized question_text.
    Validates non-empty question_text and non-empty, non-sentinel answer_text.
    """
    if not isinstance(question_text, str) or not question_text.strip():
        raise ValueError("question_text must be a non-empty string.")
    if not isinstance(answer_text, str) or not answer_text.strip():
        raise ValueError("answer_text must be a non-empty string.")
    clean_ans = answer_text.strip()
    if clean_ans in _SENTINEL_ANSWERS:
        raise ValueError(f"answer_text cannot be sentinel value '{clean_ans}'.")
    if source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")

    norm_q = normalize_question_text(question_text)
    if not norm_q:
        raise ValueError("question_text must contain non-punctuation characters.")
    clean_q = question_text.strip()

    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            standalone_rows = conn.execute(
                """
                SELECT id, question_text
                  FROM application_answers
                 WHERE job_db_id IS NULL
                 ORDER BY id ASC
                """
            ).fetchall()
            matched_id: Optional[int] = None
            for r in standalone_rows:
                if normalize_question_text(r["question_text"]) == norm_q:
                    matched_id = int(r["id"])
                    break

            if matched_id is not None:
                conn.execute(
                    """
                    UPDATE application_answers
                       SET question_text = ?,
                           answer_text = ?,
                           source = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (clean_q, clean_ans, source, now, matched_id),
                )
                row_id = matched_id
            else:
                cur = conn.execute(
                    """
                    INSERT INTO application_answers (
                        job_db_id, question_text, answer_text, source, updated_at
                    ) VALUES (NULL, ?, ?, ?, ?)
                    """,
                    (clean_q, clean_ans, source, now),
                )
                row_id = int(cur.lastrowid)

            row = conn.execute(
                """
                SELECT id, job_db_id, question_text, answer_text, source, updated_at
                  FROM application_answers
                 WHERE id = ?
                """,
                (row_id,),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def delete_reusable_answer(
    answer_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Deletes an application_answers row by ID. Returns True if deleted, else False."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "DELETE FROM application_answers WHERE id = ?",
                (int(answer_id),),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def _validate_pool_tag(tag: str) -> str:
    if not isinstance(tag, str) or tag not in ALLOWED_POOL_TAGS:
        raise ValueError(f"Invalid pool tag '{tag}'. Allowed: {ALLOWED_POOL_TAGS}")
    return tag


def _validate_pool_question(question_text: str) -> tuple[str, str]:
    if not isinstance(question_text, str) or not question_text.strip():
        raise ValueError("question_text must be a non-empty string.")
    clean_q = question_text.strip()
    norm_q = normalize_question_text(clean_q)
    if not norm_q:
        raise ValueError("question_text must contain non-punctuation characters.")
    return clean_q, norm_q


def _validate_pool_answer(answer_text: str) -> str:
    if not isinstance(answer_text, str) or not answer_text.strip():
        raise ValueError("answer_text must be a non-empty string.")
    clean_ans = answer_text.strip()
    if clean_ans in _SENTINEL_ANSWERS:
        raise ValueError(f"answer_text cannot be sentinel value '{clean_ans}'.")
    return clean_ans


def list_answer_pool(
    search: Optional[str] = None,
    tag: Optional[str] = None,
    limit: int = 500,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """
    Lists centralized `answer_pool` entries ordered with 'Auto' entries first for review,
    then newest updated_at DESC, id DESC.
    """
    if tag is not None:
        _validate_pool_tag(tag)
    lim = int(limit)
    if lim <= 0:
        return []

    _init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []

    if tag is not None:
        clauses.append("tag = ?")
        params.append(tag)

    if search is not None and str(search).strip():
        term = str(search).strip().lower()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{escaped}%"
        clauses.append(
            "(LOWER(COALESCE(question_text, '')) LIKE ? ESCAPE '\\' "
            "OR LOWER(COALESCE(answer_text, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pat, pat])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
          FROM answer_pool
          {where_sql}
         ORDER BY CASE tag WHEN 'Auto' THEN 0 ELSE 1 END ASC, updated_at DESC, id DESC
         LIMIT ?
    """
    params.append(lim)

    conn = _get_connection(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_pool_answer(
    answer_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict[str, Any]]:
    """Returns a single `answer_pool` row by ID, or None if not found."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (int(answer_id),),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def find_exact_pool_answer(
    question_text: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict[str, Any]]:
    """Finds an exact `answer_pool` entry matching `normalize_question_text(question_text)`."""
    norm_q = normalize_question_text(question_text)
    if not norm_q:
        return None
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE question_normalized = ?
            """,
            (norm_q,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def upsert_pool_answer(
    question_text: str,
    answer_text: str,
    tag: str = "Human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Upserts an `answer_pool` row keyed by `question_normalized`.
    Never downgrades an existing 'Human' row to 'Auto'.
    """
    clean_q, norm_q = _validate_pool_question(question_text)
    clean_ans = _validate_pool_answer(answer_text)
    valid_tag = _validate_pool_tag(tag)
    now = _utc_now_iso()

    def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
        existing = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE question_normalized = ?
            """,
            (norm_q,),
        ).fetchone()
        if existing is not None:
            if valid_tag == "Auto" and existing["tag"] == "Human":
                return dict(existing)
            conn.execute(
                """
                UPDATE answer_pool
                   SET question_text = ?,
                       answer_text = ?,
                       tag = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (clean_q, clean_ans, valid_tag, now, int(existing["id"])),
            )
            row = conn.execute(
                """
                SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
                  FROM answer_pool
                 WHERE id = ?
                """,
                (int(existing["id"]),),
            ).fetchone()
            return dict(row)

        cur = conn.execute(
            """
            INSERT INTO answer_pool (
                question_text, question_normalized, answer_text, tag, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (clean_q, norm_q, clean_ans, valid_tag, now, now),
        )
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (int(cur.lastrowid),),
        ).fetchone()
        return dict(row)

    return _run_write_transaction(db_path, _tx)


def update_pool_answer(
    answer_id: int,
    answer_text: str,
    question_text: Optional[str] = None,
    tag: str = "Human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Updates an `answer_pool` row by ID. Default tag='Human' promotes 'Auto' rows to 'Human'.
    Raises KeyError if answer_id does not exist, or ValueError on invalid input/collision.
    """
    clean_ans = _validate_pool_answer(answer_text)
    valid_tag = _validate_pool_tag(tag)
    parsed_q: Optional[tuple[str, str]] = None
    if question_text is not None:
        parsed_q = _validate_pool_question(question_text)
    now = _utc_now_iso()
    target_id = int(answer_id)

    def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
        existing = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (target_id,),
        ).fetchone()
        if existing is None:
            raise KeyError(f"Answer pool entry {answer_id} does not exist.")

        if parsed_q is not None:
            new_q, new_norm = parsed_q
            collision = conn.execute(
                "SELECT id FROM answer_pool WHERE question_normalized = ? AND id != ?",
                (new_norm, target_id),
            ).fetchone()
            if collision is not None:
                raise ValueError(
                    f"Question '{new_q}' collides with existing answer pool entry #{collision['id']}."
                )
        else:
            new_q = str(existing["question_text"])
            new_norm = str(existing["question_normalized"])

        conn.execute(
            """
            UPDATE answer_pool
               SET question_text = ?,
                   question_normalized = ?,
                   answer_text = ?,
                   tag = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (new_q, new_norm, clean_ans, valid_tag, now, target_id),
        )
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (target_id,),
        ).fetchone()
        return dict(row)

    return _run_write_transaction(db_path, _tx)


def delete_pool_answer(
    answer_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Deletes an `answer_pool` row by ID. Returns True if deleted, else False."""
    target_id = int(answer_id)

    def _tx(conn: sqlite3.Connection) -> bool:
        cur = conn.execute("DELETE FROM answer_pool WHERE id = ?", (target_id,))
        return cur.rowcount > 0

    return _run_write_transaction(db_path, _tx)


def clear_answer_pool(db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Deletes all rows from `answer_pool` and returns the deleted row count."""
    def _tx(conn: sqlite3.Connection) -> int:
        deleted = int(conn.execute("SELECT COUNT(*) FROM answer_pool").fetchone()[0])
        conn.execute("DELETE FROM answer_pool")
        return deleted

    return _run_write_transaction(db_path, _tx)


def get_answer_pool_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """Returns `{"total": int, "human": int, "auto": int}` counts for `answer_pool`."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN tag = 'Human' THEN 1 ELSE 0 END), 0) AS human,
                   COALESCE(SUM(CASE WHEN tag = 'Auto' THEN 1 ELSE 0 END), 0) AS auto
              FROM answer_pool
            """
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "human": int(row["human"] or 0),
            "auto": int(row["auto"] or 0),
        }
    finally:
        conn.close()


