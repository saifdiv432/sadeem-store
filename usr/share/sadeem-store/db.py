# -*- coding: utf-8 -*-
"""Lightweight SQLite + FTS5 local cache with Arabic/multilingual normalization."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from typing import Any, Optional

DEFAULT_DB_PATH = os.path.expanduser("~/.cache/sadeem-store/store.db")

_AR_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_AR_ALEF_RE = re.compile(r"[أإآٱ]")

# Non-column catalog fields preserved inside metadata_json and promoted back on read
EXTRA_METADATA_KEYS = (
    "release_source",
    "release_page_url",
    "download_url_regex",
    "asset_regex",
    "fallback_url",
    "expected_sha256",
    "binary_name",
    "extra_binaries",
    "system_binary",
    "desktop_id",
    "desktop_categories",
    "startup_wm_class",
    "ensure_user_dirs",
    "post_install_flatpak_remote",
    "embedded_icon",
    "fallback_icon",
    "component_type",
    "runnable",
    "settings_cmd",
    "exec",
    "check_paths",
    "icon_url",
)


def normalize_search_text(text: str) -> str:
    """
    Normalize Arabic & Latin text for forgiving FTS5 indexing and search:
    - Strip Arabic diacritics/tatweel and standalone hamza
    - Normalize أ/إ/آ/ٱ -> ا, ة -> ه, ى -> ي, ؤ -> و, ئ -> ي
    - Lowercase Latin characters
    """
    if not text or not isinstance(text, str):
        return ""
    s = _AR_DIACRITICS_RE.sub("", text)
    s = _AR_ALEF_RE.sub("ا", s)
    s = s.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي").replace("ء", "")
    return s.lower().strip()


def _safe_fts_query(raw: str) -> str:
    """Convert normalized user search text into a safe FTS5 prefix query."""
    norm = normalize_search_text(raw)
    tokens = re.findall(r"[\w\u0600-\u06FF]+", norm)
    if not tokens:
        return ""
    parts: list[str] = []
    for tok in tokens[:8]:
        if len(tok) >= 4 and tok.startswith("ال") and re.search(r"[\u0600-\u06FF]", tok):
            parts.append(f'("{tok}"* OR "{tok[2:]}"*)')
        else:
            parts.append(f'"{tok}"*')
    return " AND ".join(parts)


def _build_search_blob(app: dict[str, Any]) -> str:
    parts: list[str] = [
        str(app.get("id") or ""),
        str(app.get("name") or ""),
        str(app.get("name_ar") or ""),
        str(app.get("summary") or ""),
        str(app.get("summary_ar") or ""),
        str(app.get("description") or ""),
        str(app.get("description_ar") or ""),
        str(app.get("developer") or ""),
        str(app.get("category") or ""),
    ]
    for list_key in ("categories", "keywords", "search_terms"):
        vals = app.get(list_key)
        if isinstance(vals, list):
            parts.extend(str(v) for v in vals if v)
    raw_blob = " ".join(p for p in parts if p)
    norm_blob = normalize_search_text(raw_blob)
    # Index stem without leading Arabic definite article 'ال' so 'متصفح' matches 'المتصفح'
    ar_stems: list[str] = []
    for tok in re.findall(r"[\u0600-\u06FF]+", norm_blob):
        if len(tok) >= 4 and tok.startswith("ال"):
            stem = tok[2:]
            if stem not in ar_stems:
                ar_stems.append(stem)
    stem_part = f" {' '.join(ar_stems)}" if ar_stems else ""
    # Include both raw lower and normalized forms so exact + normalized matches hit
    return f"{raw_blob.lower()} {norm_blob}{stem_part}".strip()


class StoreDB:
    """Thread-safe SQLite + FTS5 store catalog and ETag cache."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = os.path.abspath(os.path.expanduser(db_path))
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = self._open_with_recovery()

    def _remove_corrupt_db_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            target = f"{self.db_path}{suffix}"
            try:
                if os.path.exists(target):
                    os.unlink(target)
            except OSError:
                pass

    def _open_with_recovery(self) -> sqlite3.Connection:
        for attempt in range(2):
            conn: Optional[sqlite3.Connection] = None
            try:
                conn = sqlite3.connect(self.db_path, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                self._conn = conn
                self._init_schema()
                return conn
            except sqlite3.DatabaseError:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                if attempt == 0:
                    self._remove_corrupt_db_files()
                    continue
                raise
        raise RuntimeError("Failed to initialize SQLite StoreDB")

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS apps (
                id TEXT PRIMARY KEY,
                backend TEXT NOT NULL,
                name TEXT NOT NULL,
                name_ar TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                summary_ar TEXT DEFAULT '',
                description TEXT DEFAULT '',
                description_ar TEXT DEFAULT '',
                developer TEXT DEFAULT '',
                license TEXT DEFAULT '',
                version TEXT DEFAULT '',
                category TEXT DEFAULT 'Utility',
                categories_json TEXT DEFAULT '[]',
                icon TEXT DEFAULT '',
                icon_url TEXT DEFAULT '',
                source_label TEXT DEFAULT '',
                homepage TEXT DEFAULT '',
                repo TEXT DEFAULT '',
                repo_url TEXT DEFAULT '',
                verified INTEGER DEFAULT 0,
                featured INTEGER DEFAULT 0,
                sadeem_pick INTEGER DEFAULT 0,
                popular INTEGER DEFAULT 0,
                popularity_rank INTEGER DEFAULT 0,
                install_size INTEGER DEFAULT 0,
                download_size INTEGER DEFAULT 0,
                sandbox_level TEXT DEFAULT 'sandboxed',
                permissions_json TEXT DEFAULT '[]',
                screenshots_json TEXT DEFAULT '[]',
                releases_json TEXT DEFAULT '[]',
                metadata_json TEXT DEFAULT '{}',
                search_blob TEXT DEFAULT '',
                updated_at REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS etags (
                cache_key TEXT PRIMARY KEY,
                etag TEXT DEFAULT '',
                payload_json TEXT DEFAULT '',
                updated_at REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT DEFAULT ''
            );
            """
        )

        # Migrate older databases smoothly
        cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(apps)").fetchall()}
        if "popularity_rank" not in cols:
            self._conn.execute("ALTER TABLE apps ADD COLUMN popularity_rank INTEGER DEFAULT 0")
        if "search_blob" not in cols:
            self._conn.execute("ALTER TABLE apps ADD COLUMN search_blob TEXT DEFAULT ''")

        fts_cols = []
        try:
            fts_cols = [row["name"] for row in self._conn.execute("PRAGMA table_info(apps_fts)").fetchall()]
        except Exception:
            fts_cols = []

        if "search_blob" not in fts_cols:
            self._conn.execute("DROP TABLE IF EXISTS apps_fts")
            self._conn.execute(
                """
                CREATE VIRTUAL TABLE apps_fts USING fts5(
                    id UNINDEXED,
                    name,
                    name_ar,
                    summary,
                    summary_ar,
                    description,
                    description_ar,
                    category,
                    developer,
                    backend,
                    search_blob,
                    tokenize='unicode61'
                )
                """
            )
            # Backfill existing rows into rebuilt FTS5 table
            existing = self._conn.execute("SELECT * FROM apps").fetchall()
            for row in existing:
                d = self._row_to_dict(row)
                blob = d.get("search_blob") or _build_search_blob(d)
                self._conn.execute("UPDATE apps SET search_blob = ? WHERE id = ?", (blob, d["id"]))
                self._conn.execute(
                    """
                    INSERT INTO apps_fts (
                        id, name, name_ar, summary, summary_ar,
                        description, description_ar, category, developer, backend, search_blob
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        d["id"], d["name"], d["name_ar"], d["summary"], d["summary_ar"],
                        d["description"], d["description_ar"], d["category"], d["developer"],
                        d["backend"], blob,
                    ),
                )

        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            try:
                self._conn.close()
            except Exception:
                pass

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for jcol, target, default in (
            ("categories_json", "categories", []),
            ("permissions_json", "permissions", []),
            ("screenshots_json", "screenshots", []),
            ("releases_json", "releases", []),
            ("metadata_json", "metadata", {}),
        ):
            raw = d.pop(jcol, None)
            try:
                d[target] = json.loads(raw) if raw else default
            except Exception:
                d[target] = default
        for bcol in ("verified", "featured", "sadeem_pick", "popular"):
            d[bcol] = bool(d.get(bcol, 0))
        d["popularity_rank"] = int(d.get("popularity_rank") or 0)
        meta = d.get("metadata")
        if isinstance(meta, dict):
            for extra_k in EXTRA_METADATA_KEYS:
                if extra_k in meta and meta[extra_k] not in (None, ""):
                    if extra_k not in d or d.get(extra_k) in (None, ""):
                        d[extra_k] = meta[extra_k]
        return d

    def upsert_apps(self, apps: list[dict[str, Any]]) -> int:
        """Insert or update apps and synchronize the normalized FTS5 index atomically."""
        if not apps:
            return 0
        now = time.time()
        with self._lock:
            if self._closed:
                return 0
            cur = self._conn.cursor()
            for app in apps:
                app_id = str(app["id"])
                backend = str(app.get("backend", "flatpak"))
                name = str(app.get("name") or app_id)
                name_ar = str(app.get("name_ar") or "")
                summary = str(app.get("summary") or "")
                summary_ar = str(app.get("summary_ar") or "")
                description = str(app.get("description") or "")
                description_ar = str(app.get("description_ar") or "")
                developer = str(app.get("developer") or "")
                license_str = str(app.get("license") or "")
                version = str(app.get("version") or "")
                category = str(app.get("category") or "Utility")
                categories_json = json.dumps(app.get("categories") or [category], ensure_ascii=False)
                icon = str(app.get("icon") or "")
                icon_url = str(app.get("icon_url") or "")
                source_label = str(app.get("source_label") or "")
                homepage = str(app.get("homepage") or "")
                repo = str(app.get("repo") or "")
                repo_url = str(app.get("repo_url") or "")
                verified = 1 if app.get("verified") else 0
                featured = 1 if app.get("featured") else 0
                sadeem_pick = 1 if app.get("sadeem_pick") else 0
                popular = 1 if app.get("popular") else 0
                popularity_rank = int(app.get("popularity_rank") or 0)
                install_size = int(app.get("install_size") or 0)
                download_size = int(app.get("download_size") or 0)
                sandbox_level = str(app.get("sandbox_level") or "sandboxed")
                permissions_json = json.dumps(app.get("permissions") or [], ensure_ascii=False)
                screenshots_json = json.dumps(app.get("screenshots") or [], ensure_ascii=False)
                releases_json = json.dumps(app.get("releases") or [], ensure_ascii=False)
                merged_meta: dict[str, Any] = dict(app.get("metadata") or {}) if isinstance(app.get("metadata"), dict) else {}
                for extra_k in EXTRA_METADATA_KEYS:
                    if extra_k in app and app[extra_k] not in (None, ""):
                        merged_meta[extra_k] = app[extra_k]
                updated_at = float(app.get("updated_at") or now)

                # Merge existing search terms/fields if row already exists so catalog Arabic names
                # and descriptions are never lost in apps or apps_fts
                prev = cur.execute(
                    """
                    SELECT name_ar, summary, summary_ar, description, description_ar,
                           developer, search_blob, icon, metadata_json
                    FROM apps WHERE id = ?
                    """,
                    (app_id,),
                ).fetchone()
                if prev:
                    try:
                        prev_meta = json.loads(prev["metadata_json"] or "{}")
                        if isinstance(prev_meta, dict):
                            combined = dict(prev_meta)
                            combined.update(merged_meta)
                            merged_meta = combined
                    except Exception:
                        pass
                metadata_json = json.dumps(merged_meta, ensure_ascii=False)
                if prev:
                    if not name_ar and prev["name_ar"]:
                        name_ar = str(prev["name_ar"])
                    if not summary and prev["summary"]:
                        summary = str(prev["summary"])
                    if not summary_ar and prev["summary_ar"]:
                        summary_ar = str(prev["summary_ar"])
                    if not description and prev["description"]:
                        description = str(prev["description"])
                    if not description_ar and prev["description_ar"]:
                        description_ar = str(prev["description_ar"])
                    if not developer and prev["developer"]:
                        developer = str(prev["developer"])
                    # Preserve an existing local file path icon if incoming icon is just an app ID
                    prev_icon = str(prev["icon"] or "")
                    if prev_icon.startswith("/") and os.path.isfile(prev_icon) and not icon.startswith("/"):
                        icon = prev_icon

                search_blob = _build_search_blob(
                    {
                        **app,
                        "name": name,
                        "name_ar": name_ar,
                        "summary": summary,
                        "summary_ar": summary_ar,
                        "description": description,
                        "description_ar": description_ar,
                        "developer": developer,
                    }
                )
                if prev and prev["search_blob"]:
                    prev_tokens = str(prev["search_blob"]).split()
                    new_token_set = set(search_blob.split())
                    extra: list[str] = []
                    seen_extra: set[str] = set()
                    for tok in prev_tokens:
                        if tok not in new_token_set and tok not in seen_extra:
                            seen_extra.add(tok)
                            extra.append(tok)
                            if len(extra) >= 120:
                                break
                    if extra:
                        search_blob = f"{search_blob} {' '.join(extra)}".strip()

                cur.execute(
                    """
                    INSERT INTO apps (
                        id, backend, name, name_ar, summary, summary_ar,
                        description, description_ar, developer, license, version,
                        category, categories_json, icon, icon_url, source_label,
                        homepage, repo, repo_url, verified, featured, sadeem_pick,
                        popular, popularity_rank, install_size, download_size, sandbox_level,
                        permissions_json, screenshots_json, releases_json,
                        metadata_json, search_blob, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        backend=excluded.backend,
                        name=excluded.name,
                        name_ar=CASE WHEN excluded.name_ar != '' THEN excluded.name_ar ELSE apps.name_ar END,
                        summary=CASE WHEN excluded.summary != '' THEN excluded.summary ELSE apps.summary END,
                        summary_ar=CASE WHEN excluded.summary_ar != '' THEN excluded.summary_ar ELSE apps.summary_ar END,
                        description=CASE WHEN excluded.description != '' THEN excluded.description ELSE apps.description END,
                        description_ar=CASE WHEN excluded.description_ar != '' THEN excluded.description_ar ELSE apps.description_ar END,
                        developer=CASE WHEN excluded.developer != '' THEN excluded.developer ELSE apps.developer END,
                        license=CASE WHEN excluded.license != '' THEN excluded.license ELSE apps.license END,
                        version=CASE WHEN excluded.version != '' THEN excluded.version ELSE apps.version END,
                        category=excluded.category,
                        categories_json=excluded.categories_json,
                        icon=CASE WHEN excluded.icon != '' THEN excluded.icon ELSE apps.icon END,
                        icon_url=CASE WHEN excluded.icon_url != '' THEN excluded.icon_url ELSE apps.icon_url END,
                        source_label=CASE WHEN excluded.source_label != '' THEN excluded.source_label ELSE apps.source_label END,
                        homepage=CASE WHEN excluded.homepage != '' THEN excluded.homepage ELSE apps.homepage END,
                        repo=CASE WHEN excluded.repo != '' THEN excluded.repo ELSE apps.repo END,
                        repo_url=CASE WHEN excluded.repo_url != '' THEN excluded.repo_url ELSE apps.repo_url END,
                        verified=MAX(apps.verified, excluded.verified),
                        featured=MAX(apps.featured, excluded.featured),
                        sadeem_pick=MAX(apps.sadeem_pick, excluded.sadeem_pick),
                        popular=MAX(apps.popular, excluded.popular),
                        popularity_rank=CASE WHEN excluded.popularity_rank > 0 THEN MAX(apps.popularity_rank, excluded.popularity_rank) ELSE apps.popularity_rank END,
                        install_size=CASE WHEN excluded.install_size > 0 THEN excluded.install_size ELSE apps.install_size END,
                        download_size=CASE WHEN excluded.download_size > 0 THEN excluded.download_size ELSE apps.download_size END,
                        sandbox_level=excluded.sandbox_level,
                        permissions_json=CASE WHEN excluded.permissions_json != '[]' THEN excluded.permissions_json ELSE apps.permissions_json END,
                        screenshots_json=CASE WHEN excluded.screenshots_json != '[]' THEN excluded.screenshots_json ELSE apps.screenshots_json END,
                        releases_json=CASE WHEN excluded.releases_json != '[]' THEN excluded.releases_json ELSE apps.releases_json END,
                        metadata_json=CASE WHEN excluded.metadata_json != '{}' THEN excluded.metadata_json ELSE apps.metadata_json END,
                        search_blob=excluded.search_blob,
                        updated_at=excluded.updated_at
                    """,
                    (
                        app_id, backend, name, name_ar, summary, summary_ar,
                        description, description_ar, developer, license_str, version,
                        category, categories_json, icon, icon_url, source_label,
                        homepage, repo, repo_url, verified, featured, sadeem_pick,
                        popular, popularity_rank, install_size, download_size, sandbox_level,
                        permissions_json, screenshots_json, releases_json,
                        metadata_json, search_blob, updated_at,
                    ),
                )
                cur.execute("DELETE FROM apps_fts WHERE id = ?", (app_id,))
                cur.execute(
                    """
                    INSERT INTO apps_fts (
                        id, name, name_ar, summary, summary_ar,
                        description, description_ar, category, developer, backend, search_blob
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        app_id, name, name_ar, summary, summary_ar,
                        description, description_ar, category, developer, backend, search_blob,
                    ),
                )
            self._conn.commit()
            return len(apps)

    def get_app(self, app_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute("SELECT * FROM apps WHERE id = ?", (app_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_apps(
        self,
        *,
        backend: Optional[str] = None,
        category: Optional[str] = None,
        verified_only: bool = False,
        featured_only: bool = False,
        sadeem_pick_only: bool = False,
        popular_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if backend and backend != "all":
            clauses.append("backend = ?")
            params.append(backend)
        if category and category != "All":
            clauses.append("(category = ? OR categories_json LIKE ?)")
            params.extend([category, f'%"{category}"%'])
        if verified_only:
            clauses.append("verified = 1")
        if featured_only:
            clauses.append("featured = 1")
        if sadeem_pick_only:
            clauses.append("sadeem_pick = 1")
        if popular_only:
            clauses.append("popular = 1")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM apps {where} "
            "ORDER BY popularity_rank DESC, popular DESC, verified DESC, featured DESC, sadeem_pick DESC, name ASC "
            "LIMIT ?"
        )
        params.append(limit)
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def search_apps(
        self,
        query: str,
        *,
        backend: Optional[str] = None,
        verified_only: bool = False,
        category: Optional[str] = None,
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        """Full-text FTS5 search ranked by exact/prefix/name match, then popularity & BM25."""
        fts_q = _safe_fts_query(query)
        if not fts_q:
            if (query or "").strip():
                return []
            return self.list_apps(
                backend=backend,
                verified_only=verified_only,
                category=category,
                limit=limit,
            )

        cand_limit = max(limit * 3, 120)
        clauses: list[str] = ["apps_fts MATCH ?"]
        params: list[Any] = [fts_q]
        if backend and backend != "all":
            clauses.append("a.backend = ?")
            params.append(backend)
        if verified_only:
            clauses.append("a.verified = 1")
        if category and category != "All":
            clauses.append("(a.category = ? OR a.categories_json LIKE ?)")
            params.extend([category, f'%"{category}"%'])
        sql = f"""
            SELECT a.* FROM apps a
            JOIN apps_fts f ON a.id = f.id
            WHERE {' AND '.join(clauses)}
            ORDER BY bm25(apps_fts, 10.0, 10.0, 4.0, 4.0, 1.5, 1.5, 2.0, 2.0, 1.0, 6.0),
                     a.popularity_rank DESC, a.verified DESC, a.popular DESC
            LIMIT ?
        """
        params.append(cand_limit)
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(sql, params).fetchall()
            if not rows:
                norm = normalize_search_text(query)
                like_tokens = re.findall(r"[\w\u0600-\u06FF]+", norm)[:6]
                if not like_tokens:
                    return []
                like_clauses: list[str] = ["search_blob LIKE ?" for _ in like_tokens]
                like_params: list[Any] = [f"%{tok}%" for tok in like_tokens]
                if backend and backend != "all":
                    like_clauses.append("backend = ?")
                    like_params.append(backend)
                if verified_only:
                    like_clauses.append("verified = 1")
                if category and category != "All":
                    like_clauses.append("(category = ? OR categories_json LIKE ?)")
                    like_params.extend([category, f'%"{category}"%'])
                like_params.append(cand_limit)
                rows = self._conn.execute(
                    f"SELECT * FROM apps WHERE {' AND '.join(like_clauses)} "
                    "ORDER BY popularity_rank DESC, verified DESC, name ASC LIMIT ?",
                    like_params,
                ).fetchall()

            results = [self._row_to_dict(r) for r in rows]

        norm_q = normalize_search_text(query)

        def _rank_key(indexed_app: tuple[int, dict[str, Any]]) -> tuple[int, int, int, int, int]:
            bm25_pos, app = indexed_app
            n_name = normalize_search_text(str(app.get("name") or ""))
            n_name_ar = normalize_search_text(str(app.get("name_ar") or ""))
            n_id = normalize_search_text(str(app.get("id") or ""))
            id_tail = n_id.rsplit(".", 1)[-1] if "." in n_id else n_id

            if norm_q in (n_name, n_name_ar, n_id, id_tail):
                match_tier = 0
            elif any(cand.startswith(norm_q) for cand in (n_name, n_name_ar, n_id, id_tail) if cand):
                match_tier = 1
            elif any(norm_q in cand for cand in (n_name, n_name_ar, n_id) if cand):
                match_tier = 2
            else:
                match_tier = 3

            return (
                match_tier,
                -int(app.get("popularity_rank") or 0),
                0 if app.get("verified") else 1,
                0 if app.get("popular") else 1,
                bm25_pos,
            )

        ranked = [app for _pos, app in sorted(enumerate(results), key=_rank_key)]
        return ranked[:limit]

    def count_apps(self) -> int:
        with self._lock:
            if self._closed:
                return 0
            row = self._conn.execute("SELECT COUNT(*) AS c FROM apps").fetchone()
            return int(row["c"]) if row else 0

    def get_etag(self, cache_key: str) -> tuple[str, Any, float]:
        with self._lock:
            if self._closed:
                return "", None, 0.0
            row = self._conn.execute(
                "SELECT etag, payload_json, updated_at FROM etags WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return "", None, 0.0
            payload = None
            if row["payload_json"]:
                try:
                    payload = json.loads(row["payload_json"])
                except Exception:
                    payload = None
            return row["etag"] or "", payload, float(row["updated_at"] or 0.0)

    def set_etag(self, cache_key: str, etag: str, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
        with self._lock:
            if self._closed:
                return
            self._conn.execute(
                """
                INSERT INTO etags (cache_key, etag, payload_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    etag=excluded.etag,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (cache_key, etag or "", raw, time.time()),
            )
            self._conn.commit()

    def get_kv(self, key: str, default: str = "") -> str:
        with self._lock:
            if self._closed:
                return default
            row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            if self._closed:
                return
            self._conn.execute(
                """
                INSERT INTO kv (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, str(value)),
            )
            self._conn.commit()
