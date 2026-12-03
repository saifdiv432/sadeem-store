# -*- coding: utf-8 -*-
"""Lightweight SQLite + FTS5 local cache for Sadeem Store (zero background daemon)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from typing import Any, Optional

DEFAULT_DB_PATH = os.path.expanduser("~/.cache/sadeem-store/store.db")


def _safe_fts_query(raw: str) -> str:
    """Convert user search text into a safe FTS5 prefix query."""
    tokens = re.findall(r"[\w\u0600-\u06FF]+", raw or "")
    if not tokens:
        return ""
    return " ".join(f'"{tok}"*' for tok in tokens[:8])


class StoreDB:
    """Thread-safe SQLite + FTS5 store catalog and ETag cache."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = os.path.abspath(os.path.expanduser(db_path))
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._init_schema()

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
                updated_at REAL DEFAULT 0
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS apps_fts USING fts5(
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
                tokenize='unicode61'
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
        # Migrate existing Stage 1 databases smoothly
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(apps)").fetchall()
        }
        if "popularity_rank" not in cols:
            self._conn.execute("ALTER TABLE apps ADD COLUMN popularity_rank INTEGER DEFAULT 0")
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
        return d

    def upsert_apps(self, apps: list[dict[str, Any]]) -> int:
        """Insert or update apps and synchronize the FTS5 index atomically."""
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
                metadata_json = json.dumps(app.get("metadata") or {}, ensure_ascii=False)
                updated_at = float(app.get("updated_at") or now)

                cur.execute(
                    """
                    INSERT INTO apps (
                        id, backend, name, name_ar, summary, summary_ar,
                        description, description_ar, developer, license, version,
                        category, categories_json, icon, icon_url, source_label,
                        homepage, repo, repo_url, verified, featured, sadeem_pick,
                        popular, popularity_rank, install_size, download_size, sandbox_level,
                        permissions_json, screenshots_json, releases_json,
                        metadata_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        updated_at=excluded.updated_at
                    """,
                    (
                        app_id, backend, name, name_ar, summary, summary_ar,
                        description, description_ar, developer, license_str, version,
                        category, categories_json, icon, icon_url, source_label,
                        homepage, repo, repo_url, verified, featured, sadeem_pick,
                        popular, popularity_rank, install_size, download_size, sandbox_level,
                        permissions_json, screenshots_json, releases_json,
                        metadata_json, updated_at,
                    ),
                )
                cur.execute("DELETE FROM apps_fts WHERE id = ?", (app_id,))
                cur.execute(
                    """
                    INSERT INTO apps_fts (
                        id, name, name_ar, summary, summary_ar,
                        description, description_ar, category, developer, backend
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        app_id, name, name_ar, summary, summary_ar,
                        description, description_ar, category, developer, backend,
                    ),
                )
            self._conn.commit()
            return len(apps)

    def get_app(self, app_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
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
        """Full-text FTS5 search across English & Arabic app metadata."""
        fts_q = _safe_fts_query(query)
        if not fts_q:
            return self.list_apps(
                backend=backend,
                verified_only=verified_only,
                category=category,
                limit=limit,
            )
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
            ORDER BY bm25(apps_fts, 10.0, 10.0, 4.0, 4.0, 1.5, 1.5, 2.0, 2.0, 1.0),
                     a.popularity_rank DESC, a.verified DESC, a.popular DESC
            LIMIT ?
        """
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def count_apps(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM apps").fetchone()
            return int(row["c"]) if row else 0

    def get_etag(self, cache_key: str) -> tuple[str, Any, float]:
        with self._lock:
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
