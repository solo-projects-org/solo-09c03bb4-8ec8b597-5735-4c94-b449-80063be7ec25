"""Domain logic: review matching, package generation, download gate, withdrawal."""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Dict, List, Tuple

from .database import get_conn, utc_now_iso, write_tx

STATUS_RETAINED = "retained"                       # 新版条目已带译文，照留
STATUS_PREFILLED = "prefilled"                     # 旧审稿译法唯一，预填
STATUS_MISSING = "missing_translation"             # 无有效审稿，缺译
STATUS_CONFLICT = "conflicting_translation"        # 多种译法，有分歧


# ---------------------------------------------------------------- entries

def upsert_entries(entries: List[Dict[str, Any]]) -> int:
    now = utc_now_iso()
    with write_tx() as conn:
        for e in entries:
            conn.execute(
                """
                INSERT INTO entries(entry_no, manual_no, chapter, source_text, translation, updated_at)
                VALUES(:entry_no, :manual_no, :chapter, :source_text, :translation, :now)
                ON CONFLICT(entry_no) DO UPDATE SET
                    manual_no=excluded.manual_no,
                    chapter=excluded.chapter,
                    source_text=excluded.source_text,
                    translation=excluded.translation,
                    updated_at=excluded.updated_at
                """,
                {**e, "now": now},
            )
    return len(entries)


def list_entries() -> List[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT entry_no, manual_no, chapter, source_text, translation "
            "FROM entries ORDER BY entry_no"
        ).fetchall()


# ------------------------------------------------------------ manuscripts

def ingest_manuscript(payload: Dict[str, Any]) -> Dict[str, Any]:
    now = utc_now_iso()
    skipped_blanks = 0
    with write_tx() as conn:
        exists = conn.execute(
            "SELECT 1 FROM manuscripts WHERE manuscript_no=?", (payload["manuscript_no"],)
        ).fetchone()
        if exists:
            raise ValueError(f"manuscript_no 已存在: {payload['manuscript_no']}")
        cur = conn.execute(
            "INSERT INTO manuscripts(manuscript_no, received_at, withdrawn, note) VALUES(?,?,0,?)",
            (payload["manuscript_no"], now, payload.get("note", "")),
        )
        manuscript_id = cur.lastrowid
        seen: set[tuple] = set()
        for item in payload["items"]:
            if not item["translation"].strip():
                skipped_blanks += 1  # 空译文无法作为有效审稿
                continue
            key = (item["manual_no"], item["chapter"], item["source_text"])
            if key in seen:
                raise ValueError(
                    f"审稿 {payload['manuscript_no']} 内存在重复条目: {key}"
                )
            seen.add(key)
            conn.execute(
                """
                INSERT INTO review_items(manuscript_id, manual_no, chapter, source_text, translation)
                VALUES(?,?,?,?,?)
                """,
                (manuscript_id, item["manual_no"], item["chapter"],
                 item["source_text"], item["translation"].strip()),
            )
        item_count = conn.execute(
            "SELECT COUNT(*) c FROM review_items WHERE manuscript_id=?", (manuscript_id,)
        ).fetchone()["c"]
    return {
        "manuscript_no": payload["manuscript_no"],
        "received_at": now,
        "item_count": item_count,
        "skipped_blank_items": skipped_blanks,
    }


def list_manuscripts() -> List[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT m.manuscript_no, m.received_at, m.withdrawn, m.withdrawn_at, m.note,
                   (SELECT COUNT(*) FROM review_items ri WHERE ri.manuscript_id=m.id) AS item_count
            FROM manuscripts m ORDER BY m.received_at
            """
        ).fetchall()


def _set_withdrawn(conn: sqlite3.Connection, manuscript_no: str, withdrawn: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, manuscript_no, withdrawn FROM manuscripts WHERE manuscript_no=?",
        (manuscript_no,),
    ).fetchone()
    if row is None:
        raise KeyError(manuscript_no)
    conn.execute(
        "UPDATE manuscripts SET withdrawn=?, withdrawn_at=? WHERE id=?",
        (withdrawn, utc_now_iso() if withdrawn else None, row["id"]),
    )
    return row


def withdraw_manuscript(manuscript_no: str) -> Dict[str, Any]:
    with write_tx() as conn:
        row = _set_withdrawn(conn, manuscript_no, 1)
        withdrawn_at = utc_now_iso()
        impact = _withdrawal_impact(conn, manuscript_no)
    return {
        "manuscript_no": manuscript_no,
        "withdrawn": True,
        "withdrawn_at": withdrawn_at,
        **impact,
    }


def reinstate_manuscript(manuscript_no: str) -> Dict[str, Any]:
    with write_tx() as conn:
        _set_withdrawn(conn, manuscript_no, 0)
    return {"manuscript_no": manuscript_no, "withdrawn": False, "withdrawn_at": None}


def _withdrawal_impact(conn: sqlite3.Connection, manuscript_no: str) -> Dict[str, List[str]]:
    """For every generated package, check prefilled items backed by this manuscript."""
    affected: List[str] = []
    still_confirmed: List[str] = []
    now_unconfirmable: List[str] = []
    packages = conn.execute("SELECT package_no, snapshot_json FROM packages").fetchall()
    for pkg in packages:
        snapshot = json.loads(pkg["snapshot_json"])
        for item in snapshot["items"]:
            if item["status"] != STATUS_PREFILLED:
                continue
            evidence_nos = {ev["manuscript_no"] for ev in (item.get("evidence") or [])}
            if manuscript_no not in evidence_nos:
                continue
            affected.append(item["entry_no"])
            rows = _active_review_rows(
                conn, item["manual_no"], item["chapter"], item["source_text"]
            )
            ok, _ = _is_unique_match(rows, item["translation"])
            (still_confirmed if ok else now_unconfirmable).append(item["entry_no"])
    return {
        "affected_package_prefills": sorted(set(affected)),
        "still_confirmed": sorted(set(still_confirmed)),
        "now_unconfirmable": sorted(set(now_unconfirmable)),
    }


# --------------------------------------------------------- review matching

def _active_review_rows(
    conn: sqlite3.Connection, manual_no: str, chapter: str, source_text: str
) -> List[sqlite3.Row]:
    """Effective reviews: manuscript not withdrawn, keyed exactly on
    manual_no + chapter + source_text, with a non-blank translation."""
    return conn.execute(
        """
        SELECT ri.translation, m.manuscript_no
        FROM review_items ri
        JOIN manuscripts m ON m.id = ri.manuscript_id
        WHERE m.withdrawn = 0
          AND ri.manual_no = ?
          AND ri.chapter = ?
          AND ri.source_text = ?
          AND trim(ri.translation) <> ''
        ORDER BY m.manuscript_no
        """,
        (manual_no, chapter, source_text),
    ).fetchall()


def _is_unique_match(rows: List[sqlite3.Row], expected: str | None = None) -> Tuple[bool, str | None]:
    distinct = sorted({r["translation"] for r in rows})
    if len(distinct) != 1:
        return False, (distinct[0] if distinct else None)
    if expected is not None and distinct[0] != expected:
        return False, distinct[0]
    return True, distinct[0]


def _classify_blank_entry(
    conn: sqlite3.Connection, entry: sqlite3.Row
) -> Dict[str, Any]:
    rows = _active_review_rows(conn, entry["manual_no"], entry["chapter"], entry["source_text"])
    distinct = sorted({r["translation"] for r in rows})
    base = {
        "entry_no": entry["entry_no"],
        "manual_no": entry["manual_no"],
        "chapter": entry["chapter"],
        "source_text": entry["source_text"],
    }
    if not distinct:
        return {**base, "status": STATUS_MISSING, "translation": "",
                "candidate_count": 0, "distinct_translations": [], "evidence": []}
    if len(distinct) > 1:
        return {
            **base, "status": STATUS_CONFLICT, "translation": "",
            "candidate_count": len(rows),
            "distinct_translations": distinct,
            "evidence": [
                {"manuscript_no": r["manuscript_no"], "translation": r["translation"]}
                for r in rows
            ],
        }
    # exactly one distinct translation -> prefill
    return {
        **base, "status": STATUS_PREFILLED, "translation": distinct[0],
        "candidate_count": len(rows),
        "distinct_translations": distinct,
        "evidence": [
            {"manuscript_no": r["manuscript_no"], "translation": r["translation"]}
            for r in rows
        ],
    }


# -------------------------------------------------------------- packages

def generate_package() -> Dict[str, Any]:
    package_no = "PKG-" + uuid.uuid4().hex[:12].upper()
    created_at = utc_now_iso()
    with write_tx() as conn:
        entries = conn.execute(
            "SELECT entry_no, manual_no, chapter, source_text, translation "
            "FROM entries ORDER BY entry_no"
        ).fetchall()
        items: List[Dict[str, Any]] = []
        for entry in entries:
            if entry["translation"].strip():
                items.append({
                    "entry_no": entry["entry_no"],
                    "manual_no": entry["manual_no"],
                    "chapter": entry["chapter"],
                    "source_text": entry["source_text"],
                    "status": STATUS_RETAINED,
                    "translation": entry["translation"],
                    "candidate_count": None,
                    "distinct_translations": None,
                    "evidence": None,
                })
            else:
                items.append(_classify_blank_entry(conn, entry))

        counts = {s: sum(1 for i in items if i["status"] == s) for s in
                  (STATUS_RETAINED, STATUS_PREFILLED, STATUS_MISSING, STATUS_CONFLICT)}
        snapshot = {"package_no": package_no, "created_at": created_at, "items": items}
        conn.execute(
            """
            INSERT INTO packages(package_no, created_at, entry_count, prefilled_count,
                                 missing_count, conflict_count, retained_count, snapshot_json)
            VALUES(?,?,?,?,?,?,?,?)
            """,
            (package_no, created_at, len(items), counts[STATUS_PREFILLED],
             counts[STATUS_MISSING], counts[STATUS_CONFLICT], counts[STATUS_RETAINED],
             json.dumps(snapshot, ensure_ascii=False)),
        )
    return {"package_no": package_no, "created_at": created_at, "counts": counts,
            "entry_count": len(items)}


def list_packages() -> List[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT package_no, created_at, entry_count, retained_count, prefilled_count, "
            "missing_count, conflict_count FROM packages ORDER BY created_at"
        ).fetchall()


def _load_snapshot(conn: sqlite3.Connection, package_no: str) -> Dict[str, Any] | None:
    row = conn.execute(
        "SELECT snapshot_json FROM packages WHERE package_no=?", (package_no,)
    ).fetchone()
    return json.loads(row["snapshot_json"]) if row else None


def get_package_detail(package_no: str) -> Dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM packages WHERE package_no=?", (package_no,)
        ).fetchone()
        if row is None:
            return None
        snapshot = json.loads(row["snapshot_json"])
    return {
        "package_no": row["package_no"],
        "created_at": row["created_at"],
        "entry_count": row["entry_count"],
        "retained_count": row["retained_count"],
        "prefilled_count": row["prefilled_count"],
        "missing_count": row["missing_count"],
        "conflict_count": row["conflict_count"],
        "items": snapshot["items"],
    }


def verify_for_download(package_no: str) -> Dict[str, Any]:
    """Re-check every prefilled item against the *current* effective reviews.

    The package snapshot itself is immutable; only the go/no-go decision is
    recomputed. Any item whose translation can no longer be uniquely
    determined, or no longer matches the snapshot, blocks the whole package.
    """
    with get_conn() as conn:
        snapshot = _load_snapshot(conn, package_no)
        if snapshot is None:
            raise KeyError(package_no)
        blocked: List[Dict[str, Any]] = []
        for item in snapshot["items"]:
            if item["status"] != STATUS_PREFILLED:
                continue
            rows = _active_review_rows(
                conn, item["manual_no"], item["chapter"], item["source_text"]
            )
            distinct = sorted({r["translation"] for r in rows})
            reason: str | None = None
            if len(distinct) == 0:
                # 支持该预填项的审稿被全部撤回，已无有效译文
                reason = "not_unique"
            elif item["translation"] not in distinct:
                # 现行唯一译文与包内不符（或原译文已整体被替换）
                reason = "mismatch"
            elif len(distinct) > 1:
                # 包内译文仍是候选之一，但出现了其他分歧译法
                reason = "not_unique"
            if reason:
                blocked.append({
                    "entry_no": item["entry_no"],
                    "reason": reason,
                    "package_translation": item["translation"],
                    "current_translations": distinct,
                    "supporting_manuscripts": sorted({r["manuscript_no"] for r in rows}),
                })
        checked_at = utc_now_iso()
        if blocked:
            return {"package_no": package_no, "downloadable": False,
                    "generated_at": checked_at, "blocked_items": blocked}
        row = conn.execute(
            "SELECT * FROM packages WHERE package_no=?", (package_no,)
        ).fetchone()
        return {"package_no": package_no, "downloadable": True,
                "generated_at": checked_at,
                "package": {
                    "package_no": row["package_no"],
                    "created_at": row["created_at"],
                    "entry_count": row["entry_count"],
                    "retained_count": row["retained_count"],
                    "prefilled_count": row["prefilled_count"],
                    "missing_count": row["missing_count"],
                    "conflict_count": row["conflict_count"],
                    "items": snapshot["items"],
                }}
