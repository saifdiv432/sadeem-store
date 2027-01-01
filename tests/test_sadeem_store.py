#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive unit tests for sadeem-store (headless-safe)."""

from __future__ import annotations

import functools
import hashlib
import http.server
import io
import json
import os
import py_compile
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import unittest.mock
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SHARE_DIR = os.path.join(REPO_ROOT, "usr", "share", "sadeem-store")
if SHARE_DIR not in sys.path:
    sys.path.insert(0, SHARE_DIR)

from app import load_catalog, seed_catalog_into_db
from backends.distrobox_backend import DistroboxBackend
from backends.drivers_backend import DriversBackend, parse_lspci_mm_line, validate_rpm_package_names
from backends.flatpak_backend import (
    FlatpakBackend,
    parse_flatpak_permissions,
    parse_flatpak_progress_line,
    parse_size_to_bytes,
    resolve_local_appstream_icon,
)
from backends.github_backend import GitHubBackend
from backends.queue_manager import QueueManager, QueueTask, TaskContext
from backends.system_backend import (
    OstreeProgressTracker,
    SystemBackend,
    classify_ostree_transaction,
)
from db import StoreDB, normalize_search_text
from i18n import (
    SUPPORTED_LANGS,
    TRANSLATIONS,
    detect_system_lang,
    get_lang,
    is_rtl,
    localize_field,
    set_lang,
    t,
)
from utils import (
    ArchiveSecurityError,
    DownloadIntegrityError,
    atomic_write_text,
    download_file_verified,
    is_transient_network_error,
    run_command_with_network_retry,
    safe_extract_tar,
    safe_extract_zip,
)


class _DummyTaskContext:
    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.logs: list[str] = []
        self.progress: float = 0.0
        self.status: str = "running"

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def set_status(self, status: str, message: str = "") -> None:
        self.status = status

    def set_progress(self, fraction=None, **_kwargs) -> None:
        if fraction is not None:
            self.progress = float(fraction)

    def log(self, line: str) -> None:
        self.logs.append(line)


class TestCatalogAndI18n(unittest.TestCase):
    def test_catalog_contains_sadeem_and_external_apps(self):
        cat = load_catalog()
        sadeem_ids = {a["id"] for a in cat["sadeem_apps"]}
        expected_sadeem = {
            "sadeem-bar",
            "sadeem-menu",
            "sadeem-system",
            "sadeem-capture",
            "sadeem-ai-manager",
            "sadeem-gallery",
            "sadeem-video",
            "sadeem-video-editor",
            "rumman",
        }
        self.assertTrue(expected_sadeem.issubset(sadeem_ids))
        for app in cat["sadeem_apps"]:
            self.assertEqual(app["backend"], "system")
            self.assertTrue(app["repo_url"].startswith("https://github.com/saifdiv432/"))

        ext_by_id = {a["id"]: a for a in cat["third_party_apps"]}
        self.assertIn("misterDM", ext_by_id)
        self.assertIn("zapfast", ext_by_id)
        self.assertEqual(ext_by_id["misterDM"]["repo"], "anefzaoui/misterdownloadmanager")
        self.assertEqual(ext_by_id["zapfast"]["repo"], "crmne/zapfast")
        self.assertEqual(ext_by_id["misterDM"]["backend"], "github")
        self.assertEqual(ext_by_id["zapfast"]["backend"], "github")

    def test_i18n_all_18_languages_parity(self):
        import re

        expected_18 = (
            "en", "ar", "fr", "es", "de", "tr", "ru", "pt", "it", "zh",
            "hi", "ur", "ms", "id", "fa", "ps", "uz", "tk",
        )
        self.assertEqual(tuple(SUPPORTED_LANGS), expected_18)
        en_map = TRANSLATIONS["en"]
        en_keys = set(en_map.keys())
        ph_re = re.compile(r"\{[a-zA-Z0-9_]+\}")

        for lang in expected_18:
            self.assertIn(lang, TRANSLATIONS)
            self.assertEqual(set(TRANSLATIONS[lang].keys()), en_keys, f"Key mismatch in {lang}")
            for k, v in TRANSLATIONS[lang].items():
                self.assertTrue(isinstance(v, str) and bool(v.strip()), f"{lang}.{k} empty")
                en_phs = set(ph_re.findall(en_map[k]))
                lang_phs = set(ph_re.findall(v))
                self.assertEqual(lang_phs, en_phs, f"Placeholder mismatch in {lang}.{k}: {lang_phs} != {en_phs}")

        # Verify prs / fa_AF -> fa mapping and unknown locale -> en fallback
        try:
            for variant in ("prs", "prs_AF.UTF-8", "fa_AF", "fa-AF", "fa_AF.UTF-8"):
                self.assertEqual(set_lang(variant), "fa", f"Expected {variant} -> fa")
                self.assertEqual(get_lang(), "fa")
                self.assertTrue(is_rtl())
                with unittest.mock.patch.dict(os.environ, {"SADEEM_STORE_LANG": variant}):
                    self.assertEqual(detect_system_lang(), "fa")

            self.assertEqual(set_lang("xx_UNKNOWN"), "en")
            self.assertEqual(get_lang(), "en")
            self.assertFalse(is_rtl())

            # Verify RTL detection for ar, ur, fa, ps, he, prs and LTR for others
            for rtl_lang in ("ar", "ur", "fa", "ps"):
                set_lang(rtl_lang)
                self.assertTrue(is_rtl(), f"Expected is_rtl() True for {rtl_lang}")
            for rtl_code in ("ar", "ur", "fa", "ps", "he", "prs", "fa_AF"):
                self.assertTrue(is_rtl(rtl_code), f"Expected is_rtl({rtl_code!r}) True")
            for ltr_lang in ("en", "fr", "es", "de", "tr", "ru", "pt", "it", "zh", "hi", "ms", "id", "uz", "tk"):
                set_lang(ltr_lang)
                self.assertFalse(is_rtl(), f"Expected is_rtl() False for {ltr_lang}")

            # Spot-check titles across languages
            set_lang("ar")
            self.assertEqual(t("app_title"), "متجر سديم")
            set_lang("fr")
            self.assertEqual(t("app_title"), "Boutique Sadeem")
            set_lang("hi")
            self.assertEqual(t("app_title"), "सदीम स्टोर")
            set_lang("ur")
            self.assertEqual(t("app_title"), "سدیم اسٹور")
            set_lang("fa")
            self.assertEqual(t("app_title"), "فروشگاه سدیم")
            set_lang("ps")
            self.assertEqual(t("app_title"), "د سدیم پلورنځی")
            set_lang("uz")
            self.assertEqual(t("app_title"), "Sadeem doʻkoni")
            set_lang("tk")
            self.assertEqual(t("app_title"), "Sadeem dükany")

            # Non-Arabic RTL languages must NEVER receive Arabic `_ar` text for unmapped apps
            unmapped_app = {
                "id": "org.example.UnmappedApp",
                "name": "Example App",
                "name_ar": "تطبيق تجريبي",
                "summary": "English summary",
                "summary_ar": "ملخص عربي",
            }
            for rtl_non_ar in ("ur", "fa", "ps"):
                set_lang(rtl_non_ar)
                self.assertEqual(localize_field(unmapped_app, "name"), "Example App")
                self.assertEqual(localize_field(unmapped_app, "summary"), "English summary")
            set_lang("ar")
            self.assertEqual(localize_field(unmapped_app, "name"), "تطبيق تجريبي")
            self.assertEqual(localize_field(unmapped_app, "summary"), "ملخص عربي")

            # Verify full 18-language catalog coverage across all catalog apps
            cat = load_catalog()
            all_cat_apps = (
                list(cat["sadeem_apps"])
                + list(cat["distrobox_apps"])
                + list(cat["third_party_apps"])
                + list(cat["flathub_picks"])
            )
            for lang in expected_18:
                set_lang(lang)
                for app in all_cat_apps:
                    loc_sum = localize_field(app, "summary")
                    self.assertTrue(bool(loc_sum.strip()), f"Empty summary for {lang}.{app['id']}")
                    if lang != "ar" and app.get("summary_ar") and app.get("summary") != app.get("summary_ar"):
                        self.assertNotEqual(
                            loc_sum,
                            app["summary_ar"],
                            f"Arabic summary leaked into {lang} for {app['id']}",
                        )
                    if app.get("description"):
                        loc_desc = localize_field(app, "description")
                        self.assertTrue(bool(loc_desc.strip()), f"Empty description for {lang}.{app['id']}")
                        if lang != "ar" and app.get("description_ar"):
                            self.assertNotEqual(
                                loc_desc,
                                app["description_ar"],
                                f"Arabic description leaked into {lang} for {app['id']}",
                            )

            # Verify desktop file has all 17 non-en locale keys
            desktop_path = os.path.join(REPO_ROOT, "usr", "share", "applications", "org.sadeem.Store.desktop")
            with open(desktop_path, "r", encoding="utf-8") as df:
                desktop_txt = df.read()
            for dk in (
                "ar", "fr", "es", "de", "tr", "ru", "pt", "it", "zh_CN",
                "hi", "ur", "ms", "id", "fa", "ps", "uz", "tk",
            ):
                self.assertIn(f"Name[{dk}]=", desktop_txt)
                self.assertIn(f"GenericName[{dk}]=", desktop_txt)
                self.assertIn(f"Comment[{dk}]=", desktop_txt)
        finally:
            set_lang("en")
            self.assertEqual(t("app_title"), "Sadeem Store")

    def test_embedded_and_appstream_icons_for_catalog(self):
        cat = load_catalog()
        icons_dir = os.path.join(SHARE_DIR, "icons")
        third_party = {a["id"]: a for a in cat["third_party_apps"]}
        distrobox = {a["id"]: a for a in cat["distrobox_apps"]}
        for aid, container in (
            ("misterDM", third_party),
            ("zapfast", third_party),
            ("davinci-resolve", distrobox),
            ("vscode-sadeem-box", distrobox),
            ("google-chrome-sadeem-box", distrobox),
        ):
            app = container[aid]
            iurl = str(app.get("icon_url") or "")
            self.assertTrue(
                iurl.startswith("https://"),
                f"Expected official https icon_url for {aid}, got: {iurl!r}",
            )
            emb = app.get("embedded_icon")
            self.assertTrue(emb and os.path.isfile(os.path.join(icons_dir, emb)), f"Missing embedded icon for {aid}: {emb}")

        for key in ("third_party_apps", "distrobox_apps"):
            for app in cat[key]:
                emb = app.get("embedded_icon")
                if emb:
                    self.assertTrue(
                        os.path.isfile(os.path.join(icons_dir, emb)),
                        f"Missing embedded icon: {emb}",
                    )
        # When local AppStream cache exists on system, verify featured Flatpaks resolve to real PNGs
        if os.path.isdir("/var/lib/flatpak/appstream/flathub/x86_64/active/icons/128x128"):
            with tempfile.TemporaryDirectory() as tmp:
                db = StoreDB(os.path.join(tmp, "icons.db"))
                try:
                    seed_catalog_into_db(db, cat)
                    for fp_id in (
                        "org.blender.Blender",
                        "com.obsproject.Studio",
                        "org.localsend.localsend_app",
                        "md.obsidian.Obsidian",
                        "org.kde.krita",
                    ):
                        resolved = resolve_local_appstream_icon(fp_id)
                        self.assertTrue(os.path.isfile(resolved), f"Missing AppStream icon for {fp_id}")
                        doc = db.get_app(fp_id)
                        self.assertTrue(doc and os.path.isfile(doc["icon"]), f"DB icon missing for {fp_id}")
                finally:
                    db.close()

    def test_gnome_extensions_have_settings_cmd(self):
        cat = load_catalog()
        by_id = {a["id"]: a for a in cat["sadeem_apps"]}
        for ext_id, tab in (("sadeem-bar", "--tab=bar"), ("sadeem-menu", "--tab=menu")):
            self.assertEqual(by_id[ext_id].get("component_type"), "extension")
            self.assertFalse(by_id[ext_id].get("runnable"))
            self.assertIn(tab, by_id[ext_id].get("settings_cmd", []))


class TestSQLiteFTS5(unittest.TestCase):
    def test_fts5_search_and_etag(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "store.db"))
            try:
                cat = load_catalog()
                seed_catalog_into_db(db, cat)
                self.assertGreaterEqual(db.count_apps(), 20)

                res_en = db.search_apps("WhatsApp")
                self.assertTrue(any(r["id"] == "zapfast" for r in res_en))

                res_ar = db.search_apps("واتساب")
                self.assertTrue(any(r["id"] == "zapfast" for r in res_ar))

                res_mdm = db.search_apps("Mister", backend="github", verified_only=True)
                self.assertTrue(any(r["id"] == "misterDM" for r in res_mdm))

                res_rumman = db.search_apps("رمان")
                self.assertTrue(any(r["id"] == "rumman" for r in res_rumman))

                # Arabic normalization & exact Arabic name search ("مدير الامتدادات", "مدير الإمتدادات", "الامتدادات", "فيرفكس")
                self.assertEqual(normalize_search_text("الإمتدادات السريعة"), "الامتدادات السريعه")
                for ar_q in ("مدير الامتدادات", "مدير الإمتدادات", "الامتدادات"):
                    hits = db.search_apps(ar_q)
                    self.assertTrue(
                        any(r["id"] == "com.mattjakeman.ExtensionManager" for r in hits),
                        f"Expected ExtensionManager for Arabic query {ar_q!r}",
                    )
                self.assertTrue(any(r["id"] == "org.mozilla.firefox" for r in db.search_apps("فيرفكس")))

                db.set_etag("gh:test", '"abc123"', {"tag_name": "v1.0.0"})
                etag, payload, ts = db.get_etag("gh:test")
                self.assertEqual(etag, '"abc123"')
                self.assertEqual(payload["tag_name"], "v1.0.0")
                self.assertGreater(ts, 0)
            finally:
                db.close()

    def test_popularity_rank_sorting_beats_alphabetical(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "pop.db"))
            try:
                db.upsert_apps(
                    [
                        {
                            "id": "com.alpha.FourKTube",
                            "backend": "flatpak",
                            "name": "4KTUBE",
                            "category": "AudioVideo",
                            "popularity_rank": 0,
                        },
                        {
                            "id": "com.adobe.Flash",
                            "backend": "flatpak",
                            "name": "Adobe Flash Player",
                            "category": "AudioVideo",
                            "popularity_rank": 0,
                        },
                        {
                            "id": "com.obsproject.Studio",
                            "backend": "flatpak",
                            "name": "OBS Studio",
                            "category": "AudioVideo",
                            "verified": True,
                            "popular": True,
                            "popularity_rank": 9900,
                        },
                        {
                            "id": "org.videolan.VLC",
                            "backend": "flatpak",
                            "name": "VLC",
                            "category": "AudioVideo",
                            "verified": True,
                            "popular": True,
                            "popularity_rank": 9400,
                        },
                    ]
                )
                rows = db.list_apps(category="AudioVideo", limit=10)
                ids = [r["id"] for r in rows]
                self.assertEqual(ids[:2], ["com.obsproject.Studio", "org.videolan.VLC"])

                # Sub-category popularity check across seeded catalog (Graphics, Office, Development)
                seed_catalog_into_db(db, load_catalog())
                db.upsert_apps(
                    [
                        {"id": "com.obscure.SixFiveZeroTwo", "backend": "flatpak", "name": "65C02 SIM", "category": "Development", "popularity_rank": 0},
                        {"id": "org.aaa.AlphaPaint", "backend": "flatpak", "name": "AAA Paint", "category": "Graphics", "popularity_rank": 0},
                    ]
                )
                gfx_ids = [r["id"] for r in db.list_apps(category="Graphics", limit=5)]
                dev_ids = [r["id"] for r in db.list_apps(category="Development", limit=5)]
                self.assertIn("org.blender.Blender", gfx_ids[:3])
                self.assertIn("org.gimp.GIMP", gfx_ids[:3])
                self.assertIn("com.visualstudio.code", dev_ids[:3])
            finally:
                db.close()

    def test_search_priority_exact_name_beats_summary_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "rank.db"))
            try:
                db.upsert_apps(
                    [
                        {
                            "id": "io.github.Datcord",
                            "backend": "flatpak",
                            "name": "Datcord",
                            "summary": "Better than Firefox web Discord client",
                            "description": "Firefox Firefox Firefox mentioned repeatedly",
                            "popularity_rank": 10000,
                            "verified": True,
                        },
                        {
                            "id": "org.mozilla.firefox",
                            "backend": "flatpak",
                            "name": "Firefox",
                            "name_ar": "فيرفوكس",
                            "summary": "Fast web browser",
                            "popularity_rank": 9520,
                            "verified": True,
                        },
                    ]
                )
                results = db.search_apps("firefox")
                self.assertGreaterEqual(len(results), 2)
                self.assertEqual(results[0]["id"], "org.mozilla.firefox")
            finally:
                db.close()

    def test_corrupt_sqlite_db_self_heals(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "corrupt.db")
            with open(db_path, "wb") as f:
                f.write(b"NOT_A_VALID_SQLITE_DATABASE_HEADER_0000000000000000")
            db = StoreDB(db_path)
            try:
                db.upsert_apps([{"id": "org.test.App", "backend": "flatpak", "name": "Test App"}])
                self.assertEqual(db.count_apps(), 1)
                self.assertEqual(db.get_app("org.test.App")["name"], "Test App")
            finally:
                db.close()


class TestPhase2DriversAndDistrobox(unittest.TestCase):
    def test_lspci_mm_clean_parsing_no_quotes_or_flags(self):
        line = '00:02.0 "VGA compatible controller" "Intel Corporation" "Iris Plus Graphics G7" -r07 -p00 "Acer Incorporated [ALI]" "Device 1429"'
        parsed = parse_lspci_mm_line(line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["slot"], "00:02.0")
        self.assertEqual(parsed["class_name"], "VGA compatible controller")
        self.assertEqual(parsed["vendor"], "Intel Corporation")
        self.assertEqual(parsed["device"], "Iris Plus Graphics G7")
        self.assertEqual(parsed["name"], "Intel Corporation Iris Plus Graphics G7")
        self.assertNotIn('"', parsed["name"])
        self.assertNotIn("-r07", parsed["name"])
        self.assertNotIn("-p00", parsed["name"])

    def test_drivers_backend_sanitization_and_mok_stdin(self):
        self.assertEqual(
            validate_rpm_package_names(["akmod-nvidia", "xorg-x11-drv-nvidia-cuda"]),
            ["akmod-nvidia", "xorg-x11-drv-nvidia-cuda"],
        )
        for bad in (["-rf"], ["--force"], ["pkg;rm -rf /"], ["pkg$(id)"], [""]):
            with self.assertRaises(ValueError):
                validate_rpm_package_names(bad)

        captured_calls = []

        class _FakeProc:
            returncode = 0

            def communicate(self, input=None, timeout=None):
                captured_calls.append(("stdin", input))
                return ("ok", None)

        def _fake_popen(argv, **kwargs):
            captured_calls.append(("argv", list(argv)))
            return _FakeProc()

        # Password with leading/trailing spaces must NOT be stripped and never appear in argv
        secret_pw = "  sadeem-mok-pw  "
        db_drv = DriversBackend(
            cmd_runner=lambda argv, _t: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""),
            streaming_runner=lambda argv, **_kw: (0, "ok"),
        )
        ctx = _DummyTaskContext()
        with unittest.mock.patch("backends.drivers_backend.os.path.exists", return_value=True):
            res = db_drv.enroll_mok_key(secret_pw, ctx, popen_fn=_fake_popen)
        self.assertTrue(res["ok"])
        argv_call = next(v for k, v in captured_calls if k == "argv")
        stdin_call = next(v for k, v in captured_calls if k == "stdin")
        self.assertNotIn(secret_pw, " ".join(argv_call))
        self.assertEqual(stdin_call, f"{secret_pw}\n{secret_pw}\n")

        # Verify install_drivers does NOT hide errors (no || true)
        failing_drv = DriversBackend(
            streaming_runner=lambda argv, **_kw: (1, "rpm-ostree error: network down"),
        )
        with self.assertRaises(RuntimeError):
            failing_drv.install_drivers(["akmod-nvidia"], ctx)

    def test_distrobox_backend_and_davinci_recipe(self):
        cat = load_catalog()
        dbox_by_id = {a["id"]: a for a in cat.get("distrobox_apps", [])}
        self.assertIn("davinci-resolve", dbox_by_id)
        dav = dbox_by_id["davinci-resolve"]
        self.assertEqual(dav["backend"], "distrobox")
        self.assertTrue(dav["metadata"]["guided_installer"])

        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "store.db"))
            cmds = []

            def _stream(argv, **_kw):
                cmds.append(list(argv))
                return 0, "ok"

            dbox = DistroboxBackend(
                db,
                base_dir=os.path.join(tmp, "sadeem-store"),
                cmd_runner=lambda argv, _t: subprocess.CompletedProcess(argv, 1, stdout="", stderr=""),
                streaming_runner=_stream,
            )

            zip_path = os.path.join(tmp, "DaVinci_Resolve_19_Linux.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("DaVinci_Resolve_19_Linux.run", "#!/bin/sh\necho installed\n")

            ctx = _DummyTaskContext()
            res = dbox.install_davinci_resolve(dav, zip_path, ctx)
            self.assertTrue(res["ok"])
            self.assertTrue(dbox.is_installed("davinci-resolve"))
            self.assertTrue(any("distrobox" in c and "create" in c for c in cmds))
            self.assertTrue(any("distrobox-export" in c for c in cmds))

            # Uninstall cleans state cleanly
            dbox.uninstall("davinci-resolve", delete_data=False, task_ctx=ctx)
            self.assertFalse(dbox.is_installed("davinci-resolve"))
            db.close()


class TestArchiveSecurityAndGitHubBackend(unittest.TestCase):
    def test_tar_slip_and_zip_slip_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = os.path.join(tmp, "outside.txt")
            tar_path = os.path.join(tmp, "evil.tar.gz")
            with tarfile.open(tar_path, "w:gz") as tf:
                info = tarfile.TarInfo("../../outside.txt")
                data = b"pwned"
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))

            dest = os.path.join(tmp, "extract_tar")
            with self.assertRaises(ArchiveSecurityError):
                safe_extract_tar(tar_path, dest)
            self.assertFalse(os.path.exists(outside))

            # Tar symlink escape
            sym_tar = os.path.join(tmp, "sym_evil.tar.gz")
            with tarfile.open(sym_tar, "w:gz") as tf:
                info = tarfile.TarInfo("escape_link")
                info.type = tarfile.SYMTYPE
                info.linkname = "../../outside_target"
                tf.addfile(info)
            with self.assertRaises(ArchiveSecurityError):
                safe_extract_tar(sym_tar, dest)

            # Zip Slip
            zip_path = os.path.join(tmp, "evil.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("../zip_escape.txt", "pwned")
            with self.assertRaises(ArchiveSecurityError):
                safe_extract_zip(zip_path, os.path.join(tmp, "extract_zip"))

    def test_download_rejects_truncated_and_bad_sha256(self):
        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/truncated":
                    self.send_response(200)
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b"12345")
                elif self.path == "/good":
                    payload = b"hello-sadeem-store"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

        with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
            port = httpd.server_address[1]
            t_srv = threading.Thread(target=httpd.serve_forever, daemon=True)
            t_srv.start()
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(DownloadIntegrityError):
                        download_file_verified(
                            f"http://127.0.0.1:{port}/truncated",
                            os.path.join(tmp, "trunc.bin"),
                            max_retries=0,
                        )

                    with self.assertRaises(DownloadIntegrityError):
                        download_file_verified(
                            f"http://127.0.0.1:{port}/good",
                            os.path.join(tmp, "badsha.bin"),
                            expected_sha256="0" * 64,
                            max_retries=0,
                        )

                    good_sha = hashlib.sha256(b"hello-sadeem-store").hexdigest()
                    res = download_file_verified(
                        f"http://127.0.0.1:{port}/good",
                        os.path.join(tmp, "ok.bin"),
                        expected_sha256=good_sha,
                        max_retries=0,
                    )
                    self.assertEqual(res["sha256"], good_sha)
            finally:
                httpd.shutdown()

    def test_github_backend_install_desktop_and_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Build a clean tar.gz package containing a binary
            serve_dir = os.path.join(tmp, "serve")
            os.makedirs(serve_dir)
            archive_path = os.path.join(serve_dir, "zapfast-v0.21.3-x86_64-unknown-linux-gnu.tar.gz")
            with tarfile.open(archive_path, "w:gz") as tf:
                bin_bytes = b"#!/bin/sh\necho zapfast\n"
                ti = tarfile.TarInfo("zapfast-0.21.3/zapfast")
                ti.size = len(bin_bytes)
                ti.mode = 0o755
                tf.addfile(ti, io.BytesIO(bin_bytes))

            with open(archive_path, "rb") as rf:
                archive_sha = hashlib.sha256(rf.read()).hexdigest()
            archive_size = os.path.getsize(archive_path)

            handler = functools.partial(
                http.server.SimpleHTTPRequestHandler, directory=serve_dir
            )
            handler.log_message = lambda *_a: None  # type: ignore[attr-defined]
            with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
                port = httpd.server_address[1]
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                try:
                    db = StoreDB(os.path.join(tmp, "store.db"))
                    gh = GitHubBackend(
                        db,
                        base_dir=os.path.join(tmp, "sadeem-store"),
                        desktop_dir=os.path.join(tmp, "applications"),
                        icons_dir=os.path.join(tmp, "icons"),
                    )
                    cat = load_catalog()
                    zap = next(a for a in cat["third_party_apps"] if a["id"] == "zapfast")
                    ctx = _DummyTaskContext()
                    res = gh.install_or_update(
                        zap,
                        ctx,
                        override_release={
                            "version": "0.21.3",
                            "url": f"http://127.0.0.1:{port}/{os.path.basename(archive_path)}",
                            "asset_name": os.path.basename(archive_path),
                            "size": archive_size,
                            "sha256": archive_sha,
                        },
                    )
                    self.assertTrue(res["ok"])
                    installed = gh.list_installed()
                    self.assertIn("zapfast", installed)
                    desktop_file = installed["zapfast"]["desktop_file"]
                    self.assertTrue(os.path.isfile(desktop_file))
                    self.assertTrue(os.access(installed["zapfast"]["exec_path"], os.X_OK))

                    gh.uninstall("zapfast", delete_data=False, task_ctx=ctx)
                    self.assertEqual(gh.list_installed(), {})
                    self.assertFalse(os.path.exists(desktop_file))
                    db.close()
                finally:
                    httpd.shutdown()


class TestFlatpakBackendParsing(unittest.TestCase):
    def test_progress_and_size_parsing(self):
        frac, spd = parse_flatpak_progress_line("Receiving objects: 42% (12/28) 4.5 MB/s")
        self.assertAlmostEqual(frac, 0.42)
        self.assertAlmostEqual(spd, 4.5)

        frac2, spd2 = parse_flatpak_progress_line("Downloading 75% 512 kB/s")
        self.assertAlmostEqual(frac2, 0.75)
        self.assertAlmostEqual(spd2, 0.5)

        self.assertGreater(parse_size_to_bytes("145.2 MB"), 140_000_000)

    def test_permissions_parsing(self):
        strict_level, strict_perms = parse_flatpak_permissions(
            "[Context]\nshared=network;\nsockets=wayland;\ndevices=dri;\n"
        )
        self.assertEqual(strict_level, "strict")
        keys = {p["key"] for p in strict_perms}
        self.assertIn("perm_network", keys)
        self.assertIn("perm_wayland", keys)
        self.assertIn("perm_gpu", keys)

        broad_level, broad_perms = parse_flatpak_permissions(
            "[Context]\nfilesystems=host;home;\nsockets=x11;\n"
        )
        self.assertEqual(broad_level, "partial")
        bkeys = {p["key"] for p in broad_perms}
        self.assertIn("perm_host", bkeys)
        self.assertIn("perm_home", bkeys)
        self.assertIn("perm_x11", bkeys)


class TestSystemBackendAndRetry(unittest.TestCase):
    def test_pending_reboot_and_conflict_guard(self):
        staged_json = json.dumps(
            {
                "transaction": None,
                "deployments": [
                    {"booted": False, "staged": True, "version": "45.2"},
                    {"booted": True, "staged": False, "version": "45.1"},
                ],
            }
        )

        def _staged_runner(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=staged_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb = SystemBackend(cmd_runner=_staged_runner)
        self.assertTrue(sb.has_pending_reboot())
        self.assertEqual(sb.check_conflict_guard(), "pending_reboot")

        busy_json = json.dumps({"transaction": "upgrade", "deployments": [{"booted": True}]})

        def _busy_runner(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=busy_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_busy = SystemBackend(cmd_runner=_busy_runner)
        self.assertTrue(sb_busy.is_rpm_ostree_busy())
        self.assertEqual(sb_busy.check_conflict_guard(), "busy")
        with self.assertRaises(RuntimeError):
            sb_busy.run_system_upgrade(_DummyTaskContext())

        seen_cmds: list[list[str]] = []

        def _clean_runner(argv, _timeout):
            seen_cmds.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_clean = SystemBackend(cmd_runner=_clean_runner)
        self.assertTrue(sb_clean.cancel_upgrade())
        self.assertTrue(sb_clean.cleanup_cache())
        self.assertEqual(seen_cmds[0], ["rpm-ostree", "cancel"])
        self.assertEqual(seen_cmds[1], ["rpm-ostree", "cleanup", "-m"])
        for cmd in seen_cmds:
            self.assertNotIn("pkexec", cmd)

    def test_v102_conflict_guard_ignores_sadeem_system_and_handles_readonly_tx(self):
        # 1. Even if sadeem-system is running, conflict guard relies purely on rpm-ostree status --json
        idle_json = json.dumps({"transaction": None, "deployments": [{"booted": True, "version": "45.1"}]})
        cmds_seen: list[list[str]] = []

        def _runner(argv, _timeout):
            cmds_seen.append(argv)
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=idle_json, stderr="")
            if argv == ["rpm-ostree", "upgrade", "--check"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout="AvailableUpdate:\n  Version: 45.20261204.0\n  Digest: sha256:abcd\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb = SystemBackend(cmd_runner=_runner, sleep_fn=lambda _s: None)
        self.assertEqual(sb.check_conflict_guard(), "ready")
        chk = sb.check_updates()
        self.assertTrue(chk["ostree_available"])
        self.assertEqual(chk["ostree_target_version"], "45.20261204.0")
        # Never invokes ps -eo or systemctl to block on sadeem-system process
        self.assertFalse(any(cmd and cmd[0] == "ps" for cmd in cmds_seen))

        # 2. Read-only transaction (`upgrade --check` / `refresh-md`) auto-cancels/waits before upgrade
        state = {"tx": ["Upgrade", "--check"]}
        upgrade_called = {"ok": False}

        def _ro_cmd(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=json.dumps({"transaction": state["tx"], "deployments": [{"booted": True}]}),
                    stderr="",
                )
            if argv == ["rpm-ostree", "cancel"]:
                state["tx"] = None
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        def _pty_ok(_argv, on_line, _cancel):
            upgrade_called["ok"] = True
            for seg, is_cr in (
                ("Pulling manifest: ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45", False),
                ("layers needed: 2", False),
                ("[1/2] Fetching ostree chunk aaaa (60 MB)", True),
                ("50%", True),
                ("[1/2] Fetching ostree chunk aaaa done", False),
                ("[2/2] Fetching ostree chunk bbbb (40 MB)", True),
                ("[2/2] Fetching ostree chunk bbbb done", False),
                ("Resolving dependencies...done", False),
                ("Checking out packages...done", False),
                ("Running pre scripts...done", False),
                ("Staging deployment...done", False),
                ("Changes queued for next boot.", False),
            ):
                on_line(seg, is_cr)
            return 0, "Changes queued for next boot."

        sb_ro = SystemBackend(cmd_runner=_ro_cmd, pty_runner=_pty_ok, sleep_fn=lambda _s: None)
        self.assertEqual(classify_ostree_transaction(["Upgrade", "--check"]), "readonly")
        self.assertEqual(classify_ostree_transaction(["RefreshMd"]), "readonly")
        self.assertEqual(classify_ostree_transaction(["Upgrade"]), "active")
        ctx = _DummyTaskContext()
        res = sb_ro.run_system_upgrade(ctx)
        self.assertTrue(upgrade_called["ok"])
        self.assertTrue(res["reboot_required"])
        self.assertEqual(ctx.progress, 1.0)

        # 3. Real active transaction raises localized error without raw English 'System update blocked'
        set_lang("ar")
        try:
            busy_cmd = lambda argv, _t: subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"transaction": ["Upgrade"], "deployments": [{"booted": True}]}), stderr=""
            )
            sb_busy = SystemBackend(cmd_runner=busy_cmd, sleep_fn=lambda _s: None)
            with self.assertRaises(RuntimeError) as exc_cm:
                sb_busy.run_system_upgrade(_DummyTaskContext())
            self.assertNotIn("System update blocked", str(exc_cm.exception))
            self.assertNotIn("sadeem-system", str(exc_cm.exception))
        finally:
            set_lang("en")

    def test_v102_ostree_progress_tracker_monotonic_and_pty_cr_lf(self):
        from utils import run_pty_streaming_command

        set_lang("ar")
        try:
            # Verify no legacy "فيرموير" remains in Arabic translations
            for k, v in TRANSLATIONS["ar"].items():
                self.assertNotIn("فيرموير", str(v), f"Arabic key {k} still uses فيرموير")

            tracker = OstreeProgressTracker()
            feed = [
                "Pulling manifest: ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                "ostree chunks needed: 3",
                "[1/3] Fetching ostree chunk abc123 (100 MB)",
                "Receiving objects: 50% (50.0 MB / 100.0 MB) 10.0 MB/s",
                "[1/3] Fetching ostree chunk abc123 done",
                "[2/3] Fetching ostree chunk def456 (80 MB)",
                "[2/3] Fetching ostree chunk def456 done",
                "[3/3] Fetching ostree chunk ghi789 (20 MB)",
                "[3/3] Fetching ostree chunk ghi789 done",
                "Resolving dependencies...",
                "Resolving dependencies...done",
                "Checking out packages...",
                "Checking out packages...done",
                "Running pre scripts...",
                "Running pre scripts...done",
                "Staging deployment...",
                "Staging deployment...done",
                'Run "systemctl reboot" to start a reboot',
            ]
            fractions: list[float] = []
            saw_layer_label = False
            for line in feed:
                upd = tracker.feed_line(line)
                if upd is not None:
                    fractions.append(upd["fraction"])
                    if "الطبقة" in upd["message"] and "3" in upd["message"]:
                        saw_layer_label = True

            self.assertTrue(saw_layer_label)
            self.assertEqual(fractions, sorted(fractions))
            self.assertGreater(fractions[4], 0.15)
            self.assertLess(fractions[-2], 1.0)
            self.assertEqual(fractions[-1], 1.0)

            # Real pseudo-TTY streaming test with \r and \n mixed output
            seen: list[tuple[str, bool]] = []
            rc, _out = run_pty_streaming_command(
                [
                    sys.executable,
                    "-c",
                    'import sys, time; sys.stdout.write("Receiving objects: 25%\\rReceiving objects: 75%\\rResolving dependencies...done\\n"); sys.stdout.flush()',
                ],
                on_line=lambda ln, cr: seen.append((ln, cr)),
            )
            self.assertEqual(rc, 0)
            joined = [s for s, _c in seen]
            self.assertTrue(any("25%" in s for s in joined), seen)
            self.assertTrue(any("75%" in s for s in joined), seen)
            self.assertTrue(any("Resolving dependencies...done" in s for s in joined), seen)
        finally:
            set_lang("en")

    def test_v102_network_retry_and_atomic_write(self):
        self.assertTrue(is_transient_network_error("error: GetBlob TLS handshake timeout"))
        self.assertFalse(is_transient_network_error("error: package conflict"))

        attempts = {"n": 0}

        def _flaky(_attempt):
            attempts["n"] += 1
            if attempts["n"] < 2:
                return 1, "Connection timed out"
            return 0, "ok"

        rc, out = run_command_with_network_retry(
            _flaky,
            lambda: False,
            wait_fn=lambda _d: True,
            backoff_schedule=(0.0, 0.0),
        )
        self.assertEqual((rc, out), (0, "ok"))

        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "atomic.txt")
            atomic_write_text(p, "sadeem-atomic")
            with open(p, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "sadeem-atomic")


class TestQueueAndPackaging(unittest.TestCase):
    def test_queue_executes_and_deduplicates_active_app_id(self):
        qm = QueueManager()
        gate = threading.Event()
        done_evt = threading.Event()
        res_holder = {}

        def _slow_runner(ctx: TaskContext):
            gate.wait(timeout=3.0)
            ctx.set_progress(0.5)
            return {"ok": True}

        def _done(t_obj: QueueTask) -> None:
            res_holder["status"] = t_obj.status
            done_evt.set()

        t1 = qm.enqueue(
            app_id="test.dup.app",
            title="Test Task 1",
            action="install",
            backend="flatpak",
            runner=_slow_runner,
            on_done=_done,
        )
        t2 = qm.enqueue(
            app_id="test.dup.app",
            title="Test Task 2",
            action="install",
            backend="flatpak",
            runner=_slow_runner,
        )
        self.assertEqual(t1.task_id, t2.task_id)
        self.assertEqual(qm.active_count(), 1)
        gate.set()
        self.assertTrue(done_evt.wait(timeout=5.0))
        self.assertEqual(res_holder.get("status"), "done")
        qm.shutdown()

    def test_game_category_mapping_and_official_icon(self):
        from backends.flatpak_backend import CATEGORY_MAP
        self.assertEqual(CATEGORY_MAP["Game"], "Game")
        self.assertEqual(CATEGORY_MAP["Games"], "Game")

        icon_path = os.path.join(
            REPO_ROOT, "usr", "share", "icons", "hicolor", "scalable", "apps", "org.sadeem.Store.svg"
        )
        self.assertTrue(os.path.isfile(icon_path))
        with open(
            os.path.join(REPO_ROOT, "usr", "share", "applications", "org.sadeem.Store.desktop"),
            "r",
            encoding="utf-8",
        ) as df:
            self.assertIn("Icon=org.sadeem.Store", df.read())

    def test_py_compile_all_sources(self):
        targets = [os.path.join(REPO_ROOT, "usr", "bin", "sadeem-store")]
        for root, _dirs, files in os.walk(SHARE_DIR):
            for fn in files:
                if fn.endswith(".py"):
                    targets.append(os.path.join(root, fn))
        with tempfile.TemporaryDirectory() as tmp:
            for idx, path in enumerate(targets):
                py_compile.compile(
                    path,
                    cfile=os.path.join(tmp, f"mod_{idx}.pyc"),
                    doraise=True,
                )

    def test_icon_url_priority_async_download_and_picture_update(self):
        import base64
        from ui.widgets import (
            fetch_image_async,
            get_cached_image_path,
            load_image_async,
            resolve_app_icon_plan,
        )

        # Valid 1x1 transparent PNG payload
        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
        )
        hits = {"icon": 0}

        class _IconHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/official.png":
                    hits["icon"] += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(tiny_png)))
                    self.end_headers()
                    self.wfile.write(tiny_png)
                else:
                    self.send_response(404)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<!DOCTYPE html><html>404</html>")

        with socketserver.TCPServer(("127.0.0.1", 0), _IconHandler) as httpd:
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    cache_dir = os.path.join(tmp, "icons")
                    url = f"http://127.0.0.1:{port}/official.png"
                    app_entry = {
                        "id": "zapfast",
                        "backend": "github",
                        "icon": os.path.join(SHARE_DIR, "icons", "zapfast.svg"),
                        "embedded_icon": "zapfast.svg",
                        "icon_url": url,
                    }

                    # Before download: local fallback exists, yet should_fetch_remote must be True
                    plan_before = resolve_app_icon_plan(app_entry, cache_dir=cache_dir)
                    self.assertEqual(plan_before["cached_remote"], "")
                    self.assertTrue(os.path.isfile(plan_before["embedded_path"]))
                    self.assertTrue(plan_before["should_fetch_remote"])

                    # Async download updates callback immediately
                    ready_evt = threading.Event()
                    ready_paths: list[str] = []

                    def _sync_dispatch(fn, *args):
                        return fn(*args)

                    fetch_image_async(
                        url,
                        lambda p: (ready_paths.append(p), ready_evt.set()),
                        cache_dir=cache_dir,
                        ui_dispatch=_sync_dispatch,
                    )
                    self.assertTrue(ready_evt.wait(timeout=5.0))
                    expected_cache = get_cached_image_path(url, cache_dir=cache_dir)
                    self.assertEqual(ready_paths, [expected_cache])
                    self.assertTrue(os.path.isfile(expected_cache))
                    self.assertEqual(hits["icon"], 1)

                    # After download: cached remote icon_url beats embedded_icon & explicit local icon
                    plan_after = resolve_app_icon_plan(app_entry, cache_dir=cache_dir)
                    self.assertEqual(plan_after["cached_remote"], expected_cache)
                    self.assertFalse(plan_after["should_fetch_remote"])

                    # Cached hit must also update both Gtk.Image-like and Gtk.Picture-like widgets
                    import gi
                    gi.require_version("Gtk", "4.0")
                    from gi.repository import Gtk

                    class _FakeImage:
                        def __init__(self):
                            self.paintable = None
                            self.pixel_size = 0

                        def set_from_paintable(self, tex):
                            self.paintable = tex

                        def set_pixel_size(self, sz):
                            self.pixel_size = sz

                    class _FakePicture:
                        def __init__(self):
                            self.paintable = None

                        def set_paintable(self, tex):
                            self.paintable = tex

                    f_img = _FakeImage()
                    f_pic = _FakePicture()
                    load_image_async(url, f_img, 48, 48, cache_dir=cache_dir, ui_dispatch=_sync_dispatch)
                    load_image_async(url, f_pic, 64, 64, cache_dir=cache_dir, ui_dispatch=_sync_dispatch)
                    self.assertIsNotNone(f_img.paintable)
                    self.assertEqual(f_img.pixel_size, 48)
                    self.assertIsNotNone(f_pic.paintable)
                    self.assertEqual(hits["icon"], 1)  # served from cache without re-fetching

                    # Reject HTML 404 responses so cache is never poisoned
                    bad_url = f"http://127.0.0.1:{port}/missing.png"
                    fetch_image_async(bad_url, lambda _p: None, cache_dir=cache_dir, ui_dispatch=_sync_dispatch)
                    # Give worker thread a moment to settle
                    threading.Event().wait(0.2)
                    self.assertFalse(os.path.exists(get_cached_image_path(bad_url, cache_dir=cache_dir)))

                    # Spec installs both .svg and .png icons in icons/
                    with open(os.path.join(REPO_ROOT, "sadeem-store.spec"), "r", encoding="utf-8") as sf:
                        spec_txt = sf.read()
                    self.assertIn("*.svg", spec_txt)
                    self.assertIn("*.png", spec_txt)
                    self.assertIn("1.0.4", spec_txt)
                    self.assertIn("Requires:       skopeo", spec_txt)
                    self.assertIn("49-sadeem-updater.rules", spec_txt)
                    self.assertIn("sadeem-store-check.timer", spec_txt)
                    # Silence unused Gtk import warning
                    self.assertIsNotNone(Gtk)
            finally:
                httpd.shutdown()

    def test_v103_background_check_polkit_timer_and_polish(self):
        from backends.system_backend import build_store_notification_command
        from ui.widgets import SADEEM_STORE_CSS

        # Migrated Polkit rule and systemd user timer/service must exist
        polkit_path = os.path.join(REPO_ROOT, "etc/polkit-1/rules.d/49-sadeem-updater.rules")
        svc_path = os.path.join(REPO_ROOT, "usr/lib/systemd/user/sadeem-store-check.service")
        tmr_path = os.path.join(REPO_ROOT, "usr/lib/systemd/user/sadeem-store-check.timer")
        for p in (polkit_path, svc_path, tmr_path):
            self.assertTrue(os.path.isfile(p), f"Missing migrated file: {p}")
        with open(svc_path, "r", encoding="utf-8") as f:
            svc_txt = f.read()
        self.assertIn("/usr/bin/sadeem-store --check-background", svc_txt)

        # Active transaction must skip silently without calling upgrade --check or notifying
        notified: list[tuple[str, str]] = []
        cmds_seen: list[list[str]] = []

        def _active_tx_runner(argv, _timeout):
            cmds_seen.append(argv)
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({"transaction": ["Upgrade"], "deployments": [{"booted": True}]}), stderr=""
                )
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_tx = SystemBackend(cmd_runner=_active_tx_runner, sleep_fn=lambda _s: None)
        res_tx = sb_tx.run_background_update_check(
            flatpak_lister=lambda: [{"id": "org.kde.krita"}],
            notifier=lambda ttl, bdy: notified.append((ttl, bdy)),
        )
        self.assertEqual(res_tx.get("skipped"), "active_transaction")
        self.assertFalse(res_tx.get("notified"))
        self.assertEqual(notified, [])
        self.assertNotIn(["rpm-ostree", "upgrade", "--check"], cmds_seen)

        # Pending reboot must also skip silently
        def _reboot_runner(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=json.dumps({"transaction": None, "deployments": [{"booted": False, "staged": True}]}),
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_rb = SystemBackend(cmd_runner=_reboot_runner, sleep_fn=lambda _s: None)
        res_rb = sb_rb.run_background_update_check(
            flatpak_lister=lambda: [{"id": "org.kde.krita"}],
            notifier=lambda ttl, bdy: notified.append((ttl, bdy)),
        )
        self.assertEqual(res_rb.get("skipped"), "pending_reboot")
        self.assertEqual(notified, [])

        # Honest notification when updates exist: no skopeo/OCI size numbers, org.sadeem.Store identity
        skopeo_seen: list[list[str]] = []

        def _avail_runner(argv, _timeout):
            skopeo_seen.append(argv)
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({"transaction": None, "deployments": [{"booted": True}]}), stderr=""
                )
            if argv == ["rpm-ostree", "upgrade", "--check"]:
                return subprocess.CompletedProcess(argv, 0, stdout="AvailableUpdate:\n  Version: 45.99\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        set_lang("ar")
        try:
            sb_ok = SystemBackend(cmd_runner=_avail_runner, sleep_fn=lambda _s: None)
            res_ok = sb_ok.run_background_update_check(
                flatpak_lister=lambda: [{"id": "app.one"}, {"id": "app.two"}],
                notifier=lambda ttl, bdy: notified.append((ttl, bdy)),
            )
            self.assertTrue(res_ok.get("notified"))
            self.assertEqual(len(notified), 1)
            self.assertNotIn("MB", notified[0][1])
            self.assertNotIn("3170", notified[0][1])
            self.assertFalse(any(cmd and cmd[0] == "skopeo" for cmd in skopeo_seen))

            ncmd = build_store_notification_command(notified[0][0], notified[0][1])
            self.assertIn("org.sadeem.Store", ncmd)
            self.assertIn("string:desktop-entry:org.sadeem.Store", ncmd)
        finally:
            set_lang("en")

        # Active category chip CSS must be neutral grey (no bright burgundy)
        chip_block = SADEEM_STORE_CSS.split(".sadeem-chip-active {", 1)[1].split("}", 1)[0]
        self.assertNotIn("#7a1c33", chip_block.lower())

        # Verify zero circular gradient badge headers left in Drivers, Updates, Installed, SadeemApps pages
        for rel in (
            "usr/share/sadeem-store/ui/drivers_page.py",
            "usr/share/sadeem-store/ui/updates_page.py",
            "usr/share/sadeem-store/ui/installed_page.py",
            "usr/share/sadeem-store/ui/sadeem_apps_page.py",
        ):
            with open(os.path.join(REPO_ROOT, rel), "r", encoding="utf-8") as f:
                self.assertNotIn("build_page_header(", f.read(), f"Gradient badge header left in {rel}")

    def test_gtk_widgets_and_4state_updates_page_when_display_available(self):
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gdk, Gtk

        if not (Gtk.init_check() and Gdk.Display.get_default() is not None):
            self.skipTest("No graphical display available in headless test environment")

        from ui.updates_page import UpdatesPage
        from ui.widgets import build_app_card

        card = build_app_card({"id": "zapfast", "name": "ZapFast", "backend": "github", "verified": True})
        self.assertIsNotNone(card)
        self.assertTrue(card.has_css_class("card"))

        page = UpdatesPage(
            on_check_apps=lambda: None,
            on_update_all_apps=lambda: None,
            on_update_single_app=lambda _u: None,
            on_check_system=lambda: None,
            on_update_system=lambda: None,
            on_cancel_system=lambda: None,
            on_reboot_now=lambda: None,
        )
        # 1. Initial idle state: single Check button, no cancel/progress/reboot
        self.assertEqual(page.get_system_state(), "idle")
        self.assertTrue(page._sys_primary_btn.get_visible())
        self.assertFalse(page._sys_recheck_btn.get_visible())
        self.assertFalse(page._sys_cancel_btn.get_visible())
        self.assertFalse(page._sys_progress_box.get_visible())
        self.assertFalse(page._sys_reboot_btn.get_visible())

        # 2. Available state: primary button becomes Install + small Recheck
        page.set_system_status(
            {"guard": "ready", "has_updates": True, "ostree_target_version": "45.99", "changelog": ["Updated kernel"]}
        )
        self.assertEqual(page.get_system_state(), "available")
        self.assertTrue(page._sys_primary_btn.get_visible())
        self.assertEqual(page._sys_primary_btn.get_label(), t("updates_sys_install_btn"))
        self.assertTrue(page._sys_recheck_btn.get_visible())
        self.assertFalse(page._sys_cancel_btn.get_visible())

        # 3. Running state: inline ProgressBar + stage + log expander + Cancel
        task = QueueTask(
            task_id="sys_update:sadeem-os-image:1",
            app_id="sadeem-os-image",
            title=t("updates_sys_title"),
            action="sys_update",
            backend="system",
            status="running",
            progress=0.45,
            message="Downloading layer 2/4 (80 MB)",
            logs=["Pulling manifest...", "[2/4] Fetching ostree chunk"],
        )
        page.sync_task_progress(task)
        self.assertEqual(page.get_system_state(), "running")
        self.assertTrue(page._sys_progress_box.get_visible())
        self.assertTrue(page._sys_cancel_btn.get_visible())
        self.assertFalse(page._sys_primary_btn.get_visible())
        self.assertAlmostEqual(page._sys_progress_bar.get_fraction(), 0.45, places=2)
        self.assertEqual(page._sys_progress_bar.get_text(), "45%")
        self.assertEqual(page._sys_stage_lbl.get_text(), "Downloading layer 2/4 (80 MB)")

        # 4. Reboot ready state: Reboot Now button shown, check/install/cancel hidden
        page.set_system_status({"guard": "pending_reboot", "has_updates": False})
        self.assertEqual(page.get_system_state(), "reboot_ready")
        self.assertTrue(page._reboot_banner.get_revealed())
        self.assertTrue(page._sys_reboot_btn.get_visible())
        self.assertFalse(page._sys_primary_btn.get_visible())
        self.assertFalse(page._sys_cancel_btn.get_visible())
        self.assertFalse(page._sys_progress_box.get_visible())

        # Verify Apps card transitions too (idle -> available -> running)
        self.assertEqual(page.get_apps_state(), "idle")
        page.set_app_updates([{"id": "org.kde.krita", "name": "Krita", "backend": "flatpak"}])
        self.assertEqual(page.get_apps_state(), "available")
        app_task = QueueTask(
            task_id="update:flatpak-all:1",
            app_id="flatpak-all",
            title=t("updates_apps_title"),
            action="update",
            backend="flatpak",
            status="running",
            progress=0.6,
            message="Updating Krita...",
            logs=["Updating org.kde.krita"],
        )
        page.sync_task_progress(app_task)
        self.assertEqual(page.get_apps_state(), "running")
        self.assertTrue(page._apps_progress_box.get_visible())
        self.assertTrue(page._apps_cancel_btn.get_visible())

        # Verify lazy page loading in SadeemStoreWindow (only Explore built upfront)
        from app import SadeemStoreWindow
        from gi.repository import Adw, Gio
        Adw.init()
        app_inst = Adw.Application(application_id="org.sadeem.Store.LazyTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
        app_inst.register(None)
        win = SadeemStoreWindow(app_inst)
        try:
            self.assertEqual(list(win._built_pages.keys()), ["explore"])
            self.assertNotIn("updates", win._built_pages)
            self.assertNotIn("drivers", win._built_pages)
            win._activate_nav("updates")
            self.assertIn("updates", win._built_pages)
            self.assertNotIn("drivers", win._built_pages)
        finally:
            win._on_close_request()
            win.destroy()

    def test_v104_skopeo_oci_digest_check_and_fallback(self):
        # 1. OCI remote Digest differs from booted digest -> ostree_available=True with Labels/Created metadata
        booted_status = json.dumps(
            {
                "transaction": None,
                "deployments": [
                    {
                        "booted": True,
                        "staged": False,
                        "version": "45.20261203.0",
                        "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                        "container-image-reference-digest": "sha256:old111",
                    }
                ],
            }
        )
        remote_inspect_new = json.dumps(
            {
                "Name": "ghcr.io/saifdiv432/sadeem",
                "Digest": "sha256:new222",
                "Created": "2026-12-04T05:10:00Z",
                "Labels": {
                    "org.opencontainers.image.version": "45.20261204.0",
                    "ostree.linux": "7.3.6-300.fc45.x86_64",
                },
            }
        )
        seen_cmds: list[list[str]] = []

        def _oci_new_runner(argv, _timeout):
            seen_cmds.append(argv)
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=booted_status, stderr="")
            if argv[:3] == ["skopeo", "inspect", "--no-tags"]:
                return subprocess.CompletedProcess(argv, 0, stdout=remote_inspect_new, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_new = SystemBackend(cmd_runner=_oci_new_runner, sleep_fn=lambda _s: None)
        res_new = sb_new.check_updates()
        self.assertTrue(res_new["ostree_available"])
        self.assertTrue(res_new["has_updates"])
        self.assertIn("45.20261204.0", res_new["ostree_target_version"])
        self.assertIn("2026-12-04", res_new["ostree_target_version"])
        self.assertIn(["skopeo", "inspect", "--no-tags", "docker://ghcr.io/saifdiv432/sadeem:45"], seen_cmds)
        self.assertNotIn(["rpm-ostree", "upgrade", "--check"], seen_cmds)

        # 2. Matching booted digest -> ostree_available=False
        remote_inspect_same = json.dumps({"Digest": "sha256:old111", "Created": "2026-12-03T01:00:00Z", "Labels": {}})
        sb_same = SystemBackend(
            cmd_runner=lambda argv, _t: subprocess.CompletedProcess(
                argv,
                0,
                stdout=(booted_status if argv[:2] == ["rpm-ostree", "status"] else remote_inspect_same if argv[0] == "skopeo" else ""),
                stderr="",
            ),
            sleep_fn=lambda _s: None,
        )
        res_same = sb_same.check_updates()
        self.assertFalse(res_same["ostree_available"])

        # 3. Matching staged deployment digest -> _check_ostree_image_update returns available=False
        staged_status = json.loads(booted_status)
        staged_status["deployments"].insert(
            0,
            {
                "booted": False,
                "staged": True,
                "version": "45.20261204.0",
                "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                "container-image-reference-digest": "sha256:new222",
            },
        )
        res_staged = sb_new._check_ostree_image_update(status_data=staged_status)
        self.assertFalse(res_staged["available"])

        # 4. Non-OCI or skopeo missing falls back to rpm-ostree upgrade --check
        non_oci_status = json.dumps({"transaction": None, "deployments": [{"booted": True, "version": "45.1"}]})
        fallback_cmds: list[list[str]] = []

        def _fallback_runner(argv, _timeout):
            fallback_cmds.append(argv)
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=non_oci_status, stderr="")
            if argv == ["rpm-ostree", "upgrade", "--check"]:
                return subprocess.CompletedProcess(argv, 0, stdout="AvailableUpdate:\n  Version: 45.2\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_fb = SystemBackend(cmd_runner=_fallback_runner, sleep_fn=lambda _s: None)
        res_fb = sb_fb.check_updates()
        self.assertTrue(res_fb["ostree_available"])
        self.assertIn(["rpm-ostree", "upgrade", "--check"], fallback_cmds)



    def test_v108_update_log_view_skips_unchanged_cleaned_text(self):
        from ui.updates_page import UpdatesPage

        class DummyBuf:
            def __init__(self):
                self.calls = []
            def set_text(self, text):
                self.calls.append(text)
            def get_end_iter(self):
                return object()

        class DummyTV:
            def __init__(self):
                self.buf = DummyBuf()
                self.scrolls = 0
            def get_buffer(self):
                return self.buf
            def scroll_to_iter(self, *_args):
                self.scrolls += 1

        tv = DummyTV()
        UpdatesPage._update_log_view(tv, ["⠋ Downloading metadata...", "⠙ Downloading metadata..."])
        UpdatesPage._update_log_view(tv, ["⠋ Downloading metadata...", "⠹ Downloading metadata..."])
        self.assertEqual(len(tv.buf.calls), 1)
        self.assertEqual(tv.scrolls, 1)
        UpdatesPage._update_log_view(tv, ["⠋ Downloading metadata...", "⠸ Writing objects..."])
        self.assertEqual(len(tv.buf.calls), 2)
        self.assertEqual(tv.scrolls, 2)



    def test_v110_byte_weighted_progress_log_seq_and_done_collapse(self):
        from backends.queue_manager import QueueTask
        from backends.system_backend import OstreeProgressTracker
        from ui.updates_page import UpdatesPage

        tr = OstreeProgressTracker()
        tr.feed_line("Pulling manifest: ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45")
        tr.feed_line("custom layers needed: 17 (813.5 MB)")
        tr.feed_line("[1/17] Fetching layer f779 (320 bytes)...")
        tr.feed_line("[1/17] Fetching layer f779 (320 bytes)... done")
        tr.feed_line("[2/17] Fetching layer de86 (69.8 MB)...")
        for _ in range(15):
            tr.feed_line("[2/17] Fetching layer de86 (69.8 MB)...")
        self.assertLess(tr.fraction, 0.08)  # Must NOT jump to 17% on spinner ticks
        tr.feed_line("[2/17] Fetching layer de86 (69.8 MB)... done")
        self.assertAlmostEqual(tr.fraction, 0.11, places=2)

        qt = QueueTask(task_id="t", app_id="sadeem-os-image", title="OS", action="sys_update", backend="system")
        for i in range(520):
            qt.append_log(f"line {i}")
        self.assertEqual(len(qt.logs), 500)
        self.assertEqual(qt.log_seq, 520)

        cleaned = UpdatesPage._clean_log_lines([
            "⠋ [1/17] Fetching layer f779 (320 bytes)...",
            "⠙ [1/17] Fetching layer f779 (320 bytes)...",
            "[1/17] Fetching layer f779 (320 bytes)... done",
        ])
        self.assertEqual(cleaned, ["[1/17] Fetching layer f779 (320 bytes)... done"])


class TestPhase1CriticalFixes(unittest.TestCase):
    def test_flatpak_task_pty_streaming_and_use_pty_support(self):
        from utils import run_streaming_command

        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "store.db"))
            try:
                fp = FlatpakBackend(db)
                task = QueueTask(
                    task_id="fp-1",
                    app_id="org.example.App",
                    title="Example",
                    action="update",
                    backend="flatpak",
                )
                ctx = TaskContext(task, lambda _t: None)
                script = (
                    "import sys; "
                    "sys.stdout.write('Updating org.example.App\\n'); "
                    "sys.stdout.write('25% 1.5 MB/s\\r75% 3.0 MB/s\\r100% 3.0 MB/s\\n'); "
                    "sys.stdout.flush()"
                )
                rc, out = fp._run_flatpak_task([sys.executable, "-c", script], ctx)
                self.assertEqual(rc, 0)
                self.assertIn("Updating org.example.App", out)
                self.assertEqual(task.progress, 1.0)
                self.assertGreater(task.speed_mbps, 0.0)
                self.assertTrue(any("Updating org.example.App" in ln for ln in task.logs))

                seen: list[str] = []
                rc2, _out2 = run_streaming_command(
                    [sys.executable, "-c", script],
                    on_line=seen.append,
                    use_pty=True,
                )
                self.assertEqual(rc2, 0)
                self.assertTrue(any("75%" in ln for ln in seen), seen)
            finally:
                db.close()

    def test_system_backend_run_sync_forces_c_utf8_and_strips_language(self):
        sb = SystemBackend()
        old_lc = os.environ.get("LC_ALL")
        old_lang = os.environ.get("LANGUAGE")
        os.environ["LC_ALL"] = "ar_EG.UTF-8"
        os.environ["LANGUAGE"] = "ar:en"
        try:
            res = sb._run_sync(
                [
                    sys.executable,
                    "-c",
                    "import json, os; print(json.dumps({'lc': os.environ.get('LC_ALL'), 'lang': os.environ.get('LANGUAGE')}))",
                ],
                10,
            )
            self.assertEqual(res.returncode, 0)
            data = json.loads(res.stdout)
            self.assertEqual(data["lc"], "C.UTF-8")
            self.assertIsNone(data["lang"])
        finally:
            if old_lc is None:
                os.environ.pop("LC_ALL", None)
            else:
                os.environ["LC_ALL"] = old_lc
            if old_lang is None:
                os.environ.pop("LANGUAGE", None)
            else:
                os.environ["LANGUAGE"] = old_lang

    def test_auto_check_first_5_minutes_and_error_handling(self):
        from app import SadeemStoreWindow

        class _DummyWin:
            _last_updates_auto_check = None
            _should_auto_check_updates = SadeemStoreWindow._should_auto_check_updates

        w = _DummyWin()
        # Even at 45s uptime (<300s), initial None triggers auto-check
        self.assertTrue(w._should_auto_check_updates(now=45.0))
        w._last_updates_auto_check = 45.0
        self.assertFalse(w._should_auto_check_updates(now=120.0))
        self.assertTrue(w._should_auto_check_updates(now=350.0))

        # Verify source initializes _last_updates_auto_check = None and checks error before updating timestamp
        with open(os.path.join(SHARE_DIR, "app.py"), "r", encoding="utf-8") as f:
            app_src = f.read()
        self.assertIn("self._last_updates_auto_check: Optional[float] = None", app_src)
        self.assertNotIn("self._last_updates_auto_check = 0.0", app_src)

    def test_updates_page_keeps_terminal_log_visible_on_failure_and_cancel(self):
        from ui.updates_page import UpdatesPage

        class _Box:
            def __init__(self):
                self.visible = False
            def set_visible(self, v):
                self.visible = bool(v)
            def get_visible(self):
                return self.visible

        class _Btn(_Box):
            def __init__(self):
                super().__init__()
                self.label = ""
                self.sensitive = True
            def set_label(self, lbl):
                self.label = lbl
            def set_sensitive(self, s):
                self.sensitive = bool(s)

        class _Lbl:
            def __init__(self):
                self.text = ""
            def set_text(self, txt):
                self.text = txt
            def set_title(self, txt):
                self.text = txt
            def set_subtitle(self, txt):
                self.text = txt

        class _PBar:
            def __init__(self):
                self.frac = 0.0
                self.text = ""
            def set_fraction(self, f):
                self.frac = float(f)
            def set_text(self, txt):
                self.text = txt

        class _Exp:
            def __init__(self):
                self.expanded = False
            def set_expanded(self, e):
                self.expanded = bool(e)

        class _Buf:
            def __init__(self):
                self.text = ""
            def set_text(self, txt):
                self.text = txt
            def get_end_iter(self):
                return object()

        class _TV:
            def __init__(self):
                self.buf = _Buf()
            def get_buffer(self):
                return self.buf
            def scroll_to_iter(self, *_args):
                pass

        page = UpdatesPage.__new__(UpdatesPage)
        page._last_checked_str = ""
        page._apps_state = "available"
        page._sys_state = "available"
        page._apps_checked = True
        page._sys_info = {"has_updates": True, "guard": "ready"}
        page._app_updates = [{"id": "org.kde.krita", "name": "Krita", "backend": "flatpak"}]
        page._last_sys_log_count = 0
        page._last_apps_log_count = 0
        page._sys_keep_log_visible = False
        page._apps_keep_log_visible = False
        page._active_sys_task_id = None
        page._active_apps_task_id = None
        page._app_rows = []
        page._sys_rows = []
        page._app_update_btns = []
        page._sys_progress_box = _Box()
        page._sys_stage_lbl = _Lbl()
        page._sys_progress_bar = _PBar()
        page._sys_log_exp = _Exp()
        page._sys_log_tv = _TV()
        page._sys_primary_btn = _Btn()
        page._sys_recheck_btn = _Btn()
        page._sys_cancel_btn = _Btn()
        page._sys_reboot_btn = _Btn()
        page._apps_progress_box = _Box()
        page._apps_stage_lbl = _Lbl()
        page._apps_progress_bar = _PBar()
        page._apps_log_exp = _Exp()
        page._apps_log_tv = _TV()
        page._apps_primary_btn = _Btn()
        page._apps_recheck_btn = _Btn()
        page._apps_cancel_btn = _Btn()

        # System update running -> failed must keep terminal visible & expanded with error log
        sys_task = QueueTask(
            task_id="sys-1",
            app_id="sadeem-os-image",
            title="System",
            action="sys_update",
            backend="system",
            status="running",
            progress=0.4,
            logs=["Pulling manifest..."],
            log_seq=1,
        )
        page.sync_task_progress(sys_task)
        self.assertTrue(page._sys_progress_box.get_visible())

        sys_task.status = "failed"
        sys_task.error = "No space left on device"
        sys_task.append_log("ERROR: No space left on device")
        page.sync_task_progress(sys_task)
        self.assertTrue(page._sys_progress_box.get_visible())
        self.assertTrue(page._sys_log_exp.expanded)
        self.assertIn("No space left on device", page._sys_stage_lbl.text)
        self.assertIn("ERROR: No space left on device", page._sys_log_tv.buf.text)
        self.assertEqual(page._sys_state, "available")

        # App update running -> cancelled must keep terminal visible & expanded
        app_task = QueueTask(
            task_id="app-1",
            app_id="flatpak-all",
            title="Apps",
            action="update",
            backend="flatpak",
            status="running",
            progress=0.3,
            logs=["Updating org.kde.krita"],
            log_seq=1,
        )
        page.sync_task_progress(app_task)
        self.assertTrue(page._apps_progress_box.get_visible())

        app_task.status = "cancelled"
        app_task.append_log("Cancelled by user")
        page.sync_task_progress(app_task)
        self.assertTrue(page._apps_progress_box.get_visible())
        self.assertTrue(page._apps_log_exp.expanded)
        self.assertIn("Cancelled by user", page._apps_log_tv.buf.text)
        self.assertEqual(page._apps_state, "available")

    def test_fwupdmgr_refresh_json_preamble_and_failure_propagates(self):
        seen: list[list[str]] = []

        def _fw_runner(argv, _timeout):
            seen.append(argv)
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=json.dumps(
                        {
                            "transaction": None,
                            "deployments": [
                                {
                                    "booted": True,
                                    "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                                    "container-image-reference-digest": "sha256:same",
                                }
                            ],
                        }
                    ),
                    stderr="",
                )
            if argv[:3] == ["skopeo", "inspect", "--no-tags"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"Digest": "sha256:same"}), stderr="")
            if argv == ["fwupdmgr", "refresh"]:
                return subprocess.CompletedProcess(argv, 0, stdout="Metadata updated", stderr="")
            if argv == ["fwupdmgr", "get-updates", "--json"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout='Some non-JSON warning\n{"Devices": [{"Name": "UEFI", "Releases": [{"Version": "1.2.3", "Summary": "Security fix"}]}]}',
                    stderr="",
                )
            if argv[:2] == ["fwupdmgr", "update"]:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Authorization failed")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb = SystemBackend(cmd_runner=_fw_runner, pty_runner=lambda _a, _cb, _ev: (0, "No upgrade available"), sleep_fn=lambda _s: None)
        info = sb.check_updates()
        self.assertIn(["fwupdmgr", "refresh"], seen)
        self.assertEqual(len(info["firmware_updates"]), 1)
        self.assertEqual(info["firmware_updates"][0]["version"], "1.2.3")

        task = QueueTask(task_id="sys-fw", app_id="sadeem-os-image", title="OS", action="sys_update", backend="system")
        ctx = TaskContext(task, lambda _t: None)
        # Default OS upgrade must NOT silently flash BIOS/firmware
        res_os_only = sb.run_system_upgrade(ctx)
        self.assertTrue(res_os_only.get("ok"))
        # Explicit firmware opt-in still runs fwupdmgr and propagates authorization errors
        with self.assertRaises(RuntimeError):
            sb.run_system_upgrade(ctx, include_firmware=True)

    def test_polkit_fwupd_rules_and_detached_notification(self):
        from backends.system_backend import send_store_notification

        polkit_path = os.path.join(REPO_ROOT, "etc", "polkit-1", "rules.d", "49-sadeem-updater.rules")
        with open(polkit_path, "r", encoding="utf-8") as f:
            rules = f.read()
        self.assertIn("org.freedesktop.fwupd.refresh-remote", rules)
        self.assertIn("org.freedesktop.fwupd.update-internal", rules)
        self.assertIn("org.freedesktop.fwupd.update-hotplug", rules)

        popen_calls: list[tuple[list[str], dict]] = []

        def _fake_popen(argv, **kwargs):
            popen_calls.append((argv, kwargs))
            return object()

        with unittest.mock.patch("backends.system_backend.shutil.which", return_value="/usr/bin/notify-send"):
            with unittest.mock.patch("backends.system_backend.subprocess.Popen", side_effect=_fake_popen):
                ok = send_store_notification("Updates", "Body")
        self.assertTrue(ok)
        self.assertEqual(len(popen_calls), 1)
        _argv, kwargs = popen_calls[0]
        self.assertTrue(kwargs.get("start_new_session"))
        self.assertTrue(kwargs.get("close_fds"))

    def test_queue_popover_in_place_update_preserves_expander(self):
        from ui.queue_drawer import QueuePopover

        class _DummyBox:
            def __init__(self):
                self.children = []
                self.visible = True
            def insert_child_after(self, child, sibling):
                if child in self.children:
                    self.children.remove(child)
                if sibling is None:
                    self.children.insert(0, child)
                else:
                    idx = self.children.index(sibling)
                    self.children.insert(idx + 1, child)
            def reorder_child_after(self, child, sibling):
                self.insert_child_after(child, sibling)
            def remove(self, child):
                if child in self.children:
                    self.children.remove(child)
            def set_visible(self, v):
                self.visible = bool(v)

        class _DummyBtn:
            def __init__(self):
                self.sensitive = True
            def set_sensitive(self, s):
                self.sensitive = bool(s)

        class _DummyCard(_DummyBox):
            pass

        class _DummyLbl:
            def __init__(self, text=""):
                self.text = text
                self.classes = set()
            def get_text(self):
                return self.text
            def set_text(self, txt):
                self.text = txt
            def add_css_class(self, c):
                self.classes.add(c)
            def remove_css_class(self, c):
                self.classes.discard(c)

        class _DummyCancel:
            def __init__(self):
                self.visible = True
            def set_visible(self, v):
                self.visible = bool(v)

        class _DummyPBar:
            def __init__(self):
                self.frac = 0.0
            def set_fraction(self, f):
                self.frac = float(f)

        class _DummyExp:
            def __init__(self):
                self.visible = False
                self.expanded = False
            def set_visible(self, v):
                self.visible = bool(v)

        class _DummyBuf:
            def __init__(self):
                self.text = ""
            def set_text(self, t_str):
                self.text = t_str

        class _DummyTV:
            def __init__(self):
                self.buf = _DummyBuf()
            def get_buffer(self):
                return self.buf

        qm = QueueManager()
        task = QueueTask(
            task_id="q1",
            app_id="org.kde.krita",
            title="Update Krita",
            action="update",
            backend="flatpak",
            status="running",
            progress=0.25,
            logs=["line 1"],
            log_seq=1,
        )
        qm._tasks["q1"] = task
        qm._order.append("q1")

        pop = QueuePopover.__new__(QueuePopover)
        pop.queue_mgr = qm
        pop._task_widgets = {}
        pop._empty_box = _DummyBox()
        pop._scroll = _DummyBox()
        pop._clear_btn = _DummyBtn()
        pop._list_box = _DummyBox()

        built_cards = []

        def _fake_build(t_obj):
            entry = {
                "card": _DummyCard(),
                "title_lbl": _DummyLbl(t_obj.title),
                "status_lbl": _DummyLbl(),
                "cancel_btn": _DummyCancel(),
                "pbar": _DummyPBar(),
                "stats_lbl": _DummyLbl(),
                "exp": _DummyExp(),
                "tv": _DummyTV(),
                "last_log_seq": -1,
                "last_log_text": "",
            }
            built_cards.append(entry["card"])
            pop._update_task_card_entry(entry, t_obj)
            return entry

        pop._build_task_card_entry = _fake_build
        pop.refresh()
        self.assertEqual(len(built_cards), 1)
        entry = pop._task_widgets["q1"]
        entry["exp"].expanded = True

        # Second refresh after log/progress update must NOT rebuild card or reset expander
        task.progress = 0.8
        task.append_log("line 2")
        pop.refresh()
        self.assertEqual(len(built_cards), 1)
        self.assertTrue(entry["exp"].expanded)
        self.assertAlmostEqual(entry["pbar"].frac, 0.8)
        self.assertIn("line 2", entry["tv"].buf.text)
        qm.shutdown()


class TestPhase2ReliabilityNetworkSearch(unittest.TestCase):
    def test_skopeo_separates_stderr_and_computes_raw_sha256_index(self):
        raw_index = json.dumps({"schemaVersion": 2, "manifests": [{"digest": "sha256:archdigest"}]})
        raw_index_sha = f"sha256:{hashlib.sha256(raw_index.encode('utf-8')).hexdigest()}"
        status_json = json.dumps(
            {
                "transaction": None,
                "deployments": [
                    {
                        "booted": True,
                        "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                        "container-image-reference-digest": raw_index_sha,
                    }
                ],
            }
        )

        def _runner(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=status_json, stderr="")
            if argv[:3] == ["skopeo", "inspect", "--no-tags"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=json.dumps({"Digest": "sha256:archdigest", "Labels": {}}),
                    stderr='time="2026-12-07" level=warning msg="using cached auth"\n',
                )
            if argv[:3] == ["skopeo", "inspect", "--raw"]:
                return subprocess.CompletedProcess(argv, 0, stdout=raw_index, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb = SystemBackend(cmd_runner=_runner, sleep_fn=lambda _s: None)
        res = sb.check_updates()
        self.assertEqual(res["check_error"], "")
        self.assertFalse(res["ostree_available"])

    def test_skopeo_failure_and_layered_packages_fallback_to_rpm_ostree_check(self):
        # 1. skopeo fails -> falls back to rpm-ostree upgrade --check
        status_oci = json.dumps(
            {
                "transaction": None,
                "deployments": [
                    {
                        "booted": True,
                        "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                        "container-image-reference-digest": "sha256:old111",
                    }
                ],
            }
        )

        def _skopeo_fail_runner(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=status_oci, stderr="")
            if argv[0] == "skopeo":
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unauthorized")
            if argv == ["rpm-ostree", "upgrade", "--check"]:
                return subprocess.CompletedProcess(argv, 0, stdout="AvailableUpdate:\n  Version: 45.99\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_fb = SystemBackend(cmd_runner=_skopeo_fail_runner, sleep_fn=lambda _s: None)
        res_fb = sb_fb.check_updates()
        self.assertTrue(res_fb["ostree_available"])
        self.assertEqual(res_fb["ostree_target_version"], "45.99")

        # 2. Same base digest + layered packages -> still runs rpm-ostree upgrade --check
        status_layered = json.dumps(
            {
                "transaction": None,
                "deployments": [
                    {
                        "booted": True,
                        "requested-packages": ["akmod-nvidia"],
                        "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                        "container-image-reference-digest": "sha256:same",
                    }
                ],
            }
        )

        def _layered_runner(argv, _timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=status_layered, stderr="")
            if argv[:3] == ["skopeo", "inspect", "--no-tags"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"Digest": "sha256:same"}), stderr="")
            if argv == ["rpm-ostree", "upgrade", "--check"]:
                return subprocess.CompletedProcess(argv, 0, stdout="AvailableUpdate:\n  Upgraded: nvidia 580 -> 581\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        sb_lay = SystemBackend(cmd_runner=_layered_runner, sleep_fn=lambda _s: None)
        res_lay = sb_lay.check_updates()
        self.assertTrue(res_lay["ostree_available"])

    def test_has_pending_reboot_ignores_rollback_and_pinned_unstaged(self):
        rollback_json = json.dumps(
            {
                "transaction": None,
                "deployments": [
                    {"booted": False, "staged": False, "pinned": True, "version": "45.2"},
                    {"booted": True, "staged": False, "version": "45.1"},
                ],
            }
        )
        sb = SystemBackend(
            cmd_runner=lambda argv, _t: subprocess.CompletedProcess(argv, 0, stdout=rollback_json, stderr=""),
            sleep_fn=lambda _s: None,
        )
        self.assertFalse(sb.has_pending_reboot())
        self.assertEqual(sb.check_conflict_guard(), "ready")

    def test_queue_log_lock_flatpak_error_and_updates_page_multi_task(self):
        from ui.updates_page import UpdatesPage

        qt = QueueTask(task_id="lock-t", app_id="a", title="A", action="update", backend="flatpak")
        errors: list[Exception] = []

        def _writer():
            try:
                for i in range(200):
                    qt.append_log(f"line-{i}", replace_last=(i % 10 == 9))
            except Exception as exc:
                errors.append(exc)

        def _reader():
            try:
                for _ in range(200):
                    seq, logs = qt.snapshot_logs()
                    self.assertGreaterEqual(seq, len(logs))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_writer), threading.Thread(target=_reader)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5.0)
        self.assertEqual(errors, [])

        # FlatpakBackend.list_updates distinguishes error from empty updates
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "fp.db"))
            try:
                fp = FlatpakBackend(db)
                with unittest.mock.patch("backends.flatpak_backend.shutil.which", return_value="/usr/bin/flatpak"):
                    with unittest.mock.patch(
                        "backends.flatpak_backend.subprocess.run",
                        return_value=subprocess.CompletedProcess(["flatpak"], 1, stdout="", stderr="No route to host"),
                    ):
                        upds = fp.list_updates()
                        self.assertEqual(upds, [])
                        self.assertIn("No route to host", fp.last_updates_error)
                        with self.assertRaises(RuntimeError):
                            fp.list_updates(raise_on_error=True)
            finally:
                db.close()

        # UpdatesPage keeps running state when other app update tasks remain active
        class _Box:
            def __init__(self):
                self.visible = False
            def set_visible(self, v):
                self.visible = bool(v)
            def get_visible(self):
                return self.visible

        class _Btn(_Box):
            def set_label(self, _lbl):
                pass
            def set_sensitive(self, _s):
                pass

        class _Lbl:
            def set_text(self, _txt):
                pass

        class _PBar:
            def set_fraction(self, _f):
                pass
            def set_text(self, _t):
                pass

        class _Exp:
            def set_expanded(self, _e):
                pass

        class _Buf:
            def set_text(self, _t):
                pass
            def get_end_iter(self):
                return object()

        class _TV:
            def __init__(self):
                self.buf = _Buf()
            def get_buffer(self):
                return self.buf
            def scroll_to_iter(self, *_args):
                pass

        page = UpdatesPage.__new__(UpdatesPage)
        page._apps_state = "running"
        page._apps_keep_log_visible = False
        page._active_apps_task_id = "u1"
        page._last_apps_log_count = 0
        page._app_updates = [{"id": "zapfast", "name": "ZapFast", "backend": "github"}]
        page._app_update_btns = []
        page._apps_progress_box = _Box()
        page._apps_progress_box.set_visible(True)
        page._apps_stage_lbl = _Lbl()
        page._apps_progress_bar = _PBar()
        page._apps_log_exp = _Exp()
        page._apps_log_tv = _TV()
        page._apps_primary_btn = _Btn()
        page._apps_recheck_btn = _Btn()
        page._apps_cancel_btn = _Btn()

        t_done = QueueTask(task_id="u1", app_id="flatpak-all", title="Apps", action="update", backend="flatpak", status="done")
        page.sync_task_progress(t_done, other_app_updates_active=True)
        self.assertEqual(page._apps_state, "running")
        self.assertTrue(page._apps_progress_box.get_visible())

        page.sync_task_progress(t_done, other_app_updates_active=False)
        self.assertEqual(page._apps_state, "available")
        self.assertFalse(page._apps_progress_box.get_visible())

    def test_network_probes_incomplete_read_retry_and_pty_cr_network_error(self):
        from utils import is_network_reachable, run_pty_streaming_command

        for err_msg in (
            "dial tcp 1.2.3.4:443: i/o timeout",
            "lookup ghcr.io: no such host",
            "fatal: couldn't resolve host",
            "read: connection reset by peer",
            "write: broken pipe",
            "transfer closed with 1234 bytes remaining to read",
            "http2: client connection lost",
            "HTTP 429 Too Many Requests",
            "500 Internal Server Error",
        ):
            self.assertTrue(is_transient_network_error(err_msg), err_msg)

        # PTY preserves transient network error line terminated by \r
        rc, out = run_pty_streaming_command(
            [sys.executable, "-c", 'import sys; sys.stdout.write("dial tcp 1.2.3.4:443: i/o timeout\\r"); sys.stdout.flush(); sys.exit(1)']
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("dial tcp", out)

        # Multi-host probe succeeds if second host succeeds
        calls: list[tuple[str, int]] = []

        def _fake_conn(addr, timeout=3.0):
            calls.append(addr)
            if addr[0] == "ghcr.io":
                raise OSError("unreachable")
            return contextlib.nullcontext()

        import contextlib
        with unittest.mock.patch("gi.repository.Gio.NetworkMonitor.get_default", return_value=None), \
             unittest.mock.patch("utils.socket.create_connection", side_effect=_fake_conn):
            self.assertTrue(is_network_reachable())
        self.assertGreaterEqual(len(calls), 2)

        # download_file_verified retries on IncompleteRead
        payload = b"SadeemStoreVerifiedPayload" * 200
        req_count = {"n": 0}

        class _FlakyHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                req_count["n"] += 1
                if req_count["n"] == 1:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload[:500])
                    self.wfile.flush()
                    self.connection.close()
                    return
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    start = int(rng.split("=", 1)[1].split("-", 1)[0])
                    part = payload[start:]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                    self.send_header("Content-Length", str(len(part)))
                    self.end_headers()
                    self.wfile.write(part)
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

        with socketserver.TCPServer(("127.0.0.1", 0), _FlakyHandler) as httpd:
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    dest = os.path.join(tmp, "resumed.bin")
                    with unittest.mock.patch("utils.wait_for_network_recovery", return_value=True):
                        info = download_file_verified(
                            f"http://127.0.0.1:{port}/resumed.bin",
                            dest,
                            expected_sha256=hashlib.sha256(payload).hexdigest(),
                        )
                    self.assertEqual(info["size"], len(payload))
                    self.assertGreaterEqual(req_count["n"], 2)
            finally:
                httpd.shutdown()

    def test_db_upsert_preserves_fts_description_symbol_query_and_arabic_al(self):
        from app import SadeemStoreWindow

        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "fts_preserve.db"))
            try:
                db.upsert_apps(
                    [
                        {
                            "id": "org.example.Audio",
                            "backend": "flatpak",
                            "name": "Sound Studio",
                            "name_ar": "استوديو الصوت",
                            "summary": "Edit tracks",
                            "description": "Multitrack mastering synthesizer workstation",
                            "verified": True,
                        },
                        {
                            "id": "org.example.Browser",
                            "backend": "flatpak",
                            "name": "Fast Browser",
                            "name_ar": "المتصفح السريع",
                            "summary": "قارئ ويب سريع",
                            "verified": False,
                        },
                    ]
                )
                # Second upsert with empty description (like sync_popular_from_api / search_remote)
                db.upsert_apps(
                    [
                        {
                            "id": "org.example.Audio",
                            "backend": "flatpak",
                            "name": "Sound Studio",
                            "summary": "Edit tracks",
                            "description": "",
                            "popular": True,
                        }
                    ]
                )
                hits = db.search_apps("synthesizer")
                self.assertTrue(any(h["id"] == "org.example.Audio" for h in hits))

                # Symbol-only queries must return empty list, not all apps
                self.assertEqual(db.search_apps("---"), [])
                self.assertEqual(db.search_apps("..."), [])
                self.assertEqual(db.search_apps("+++"), [])

                # Arabic 'ال' stripping & hamza normalization ('قاري' -> 'قارئ', 'متصفح' -> 'المتصفح')
                self.assertTrue(any(h["id"] == "org.example.Browser" for h in db.search_apps("متصفح")))
                self.assertTrue(any(h["id"] == "org.example.Browser" for h in db.search_apps("المتصفح")))
                self.assertTrue(any(h["id"] == "org.example.Browser" for h in db.search_apps("قاري")))

                # Remote search merge retains remote semantic hits while respecting verified_only
                class _DummySearchWin:
                    def __init__(self, db_ref):
                        self.db = db_ref
                    _merge_remote_search_results = SadeemStoreWindow._merge_remote_search_results

                sw = _DummySearchWin(db)
                remote_hits = [
                    {"id": "org.remote.Verified", "name": "Photo Tool", "verified": True},
                    {"id": "org.remote.Unverified", "name": "Photo Draft", "verified": False},
                ]
                merged_all = sw._merge_remote_search_results([], remote_hits, verified_only=False)
                self.assertEqual({m["id"] for m in merged_all}, {"org.remote.Verified", "org.remote.Unverified"})
                merged_ver = sw._merge_remote_search_results([], remote_hits, verified_only=True)
                self.assertEqual([m["id"] for m in merged_ver], ["org.remote.Verified"])
            finally:
                db.close()

    def test_v116_nvidia_install_skips_pre_reboot_akmods_and_catalog_settings_name(self):
        cat = load_catalog()
        sys_app = next(a for a in cat.get("sadeem_apps", []) if a["id"] == "sadeem-system")
        self.assertEqual(sys_app["name"], "Sadeem Settings")
        self.assertEqual(sys_app["name_ar"], "إعدادات سديم")

        ran: list[list[str]] = []

        def _fake_stream(argv, **_kw):
            ran.append(list(argv))
            return (0, "Changes queued for next boot.")

        drv = DriversBackend(
            cmd_runner=lambda argv, _t: subprocess.CompletedProcess(argv, 0, stdout='{"transaction": null}', stderr=""),
            streaming_runner=_fake_stream,
        )
        ctx = _DummyTaskContext()
        res = drv.install_drivers(["akmod-nvidia", "xorg-x11-drv-nvidia-cuda"], ctx, needs_nvidia_kargs=True, needs_akmods=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["reboot_required"])
        self.assertFalse(any("akmods" in cmd for cmd in ran), f"Unexpected pre-reboot akmods call: {ran}")

    def test_v118_artcraft_antigravity_gnutux_and_davinci_upgrades(self):
        import http.server
        import re
        import socketserver
        import threading
        from backends.distrobox_backend import find_downloaded_davinci_zip

        cat = load_catalog()
        tp = {a["id"]: a for a in cat.get("third_party_apps", [])}

        # 1. Flagship curated apps present with embedded icons & valid metadata
        for aid in (
            "artcraft-launcher",
            "antigravity",
            "opencode",
            "zen-browser",
            "zed-editor",
            "vscodium",
            "ventoy",
            "balena-etcher",
            "appflowy",
            "jan",
            "rustdesk",
            "bruno",
        ):
            self.assertIn(aid, tp, f"Missing flagship third-party app: {aid}")
            app = tp[aid]
            self.assertTrue(app.get("name_ar"))
            self.assertTrue(app.get("summary_ar"))
            emb = app.get("embedded_icon")
            self.assertTrue(emb)
            icon_fp = os.path.join(REPO_ROOT, "usr/share/sadeem-store/icons", emb)
            self.assertTrue(os.path.isfile(icon_fp) and os.path.getsize(icon_fp) > 100, f"Missing icon {icon_fp}")

        # ArtCraft Launcher configures ~/Applications and artcraft-oci Flatpak remote
        ac = tp["artcraft-launcher"]
        self.assertEqual(ac["repo"], "storytold/craft-launcher")
        self.assertEqual(ac["post_install_flatpak_remote"]["name"], "artcraft-oci")
        self.assertIn("~/Applications", ac.get("ensure_user_dirs", []))

        # 2. All 18 safe SalehGNUTUX Linux GUI apps present and never match arm64/aarch64/armv7l
        gnutux_apps = [a for a in cat["third_party_apps"] if a.get("developer") == "Saleh GNUTUX"]
        self.assertEqual(len(gnutux_apps), 18)
        for ga in gnutux_apps:
            rx = ga["asset_regex"]
            self.assertFalse(re.search(rx, f"{ga['id']}-1.0-arm64.AppImage", re.I), f"Regex matched arm64 for {ga['id']}")
            self.assertFalse(re.search(rx, f"{ga['id']}-1.0-aarch64.AppImage", re.I), f"Regex matched aarch64 for {ga['id']}")
            self.assertFalse(re.search(rx, f"{ga['id']}-1.0-armv7l.AppImage", re.I), f"Regex matched armv7l for {ga['id']}")
            self.assertTrue(ga["fallback_url"].endswith(".AppImage"))

        # 3. Google Antigravity url_regex resolver + AppImage install + embedded icon + update detection
        with tempfile.TemporaryDirectory() as tmp:
            serve_dir = os.path.join(tmp, "serve")
            os.makedirs(serve_dir)
            fake_ai = os.path.join(serve_dir, "Antigravity.AppImage")
            with open(fake_ai, "wb") as f:
                f.write(b"#!/bin/sh\necho antigravity-ok\n")

            class _Handler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=serve_dir, **kwargs)
                def log_message(self, *_args):
                    pass

            httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
            port = httpd.server_address[1]
            with open(os.path.join(serve_dir, "getting-started.md"), "w", encoding="utf-8") as f:
                f.write(f"[Download](http://127.0.0.1:{port}/Antigravity.AppImage#v2.44.0)")

            t_srv = threading.Thread(target=httpd.serve_forever, daemon=True)
            t_srv.start()
            db = StoreDB(os.path.join(tmp, "store.db"))
            try:
                gh = GitHubBackend(
                    db,
                    base_dir=os.path.join(tmp, "store"),
                    desktop_dir=os.path.join(tmp, "apps"),
                    icons_dir=os.path.join(tmp, "icons"),
                )
                ag_test = dict(tp["antigravity"])
                ag_test["release_page_url"] = f"http://127.0.0.1:{port}/getting-started.md"
                ag_test["download_url_regex"] = rf"http://127\.0\.0\.1:{port}/Antigravity\.AppImage#v([0-9]+\.[0-9]+\.[0-9]+)"

                rel = gh.resolve_latest_release(ag_test)
                self.assertEqual(rel["version"], "2.44.0")
                self.assertIn("Antigravity.AppImage", rel["url"])

                ctx = _DummyTaskContext()
                res = gh.install_or_update(ag_test, ctx)
                self.assertTrue(res["ok"])
                inst = gh.list_installed()["antigravity"]
                self.assertTrue(inst["exec_path"].endswith("Antigravity.AppImage"))
                self.assertTrue(os.path.isfile(inst["icon_file"]))
                with open(inst["desktop_file"], "r", encoding="utf-8") as df:
                    dtxt = df.read()
                self.assertIn("StartupWMClass=antigravity-app", dtxt)
                self.assertIn(inst["icon_file"], dtxt)

                # Simulate newer version published -> check_updates detects it
                with open(os.path.join(serve_dir, "getting-started.md"), "w", encoding="utf-8") as f:
                    f.write(f"[Download](http://127.0.0.1:{port}/Antigravity.AppImage#v2.45.0)")
                db.set_etag(f"urlre:{ag_test['release_page_url']}", "", None)
                upds = gh.check_updates([ag_test])
                self.assertEqual(len(upds), 1)
                self.assertEqual(upds[0]["version"], "2.45.0")
            finally:
                db.close()
                httpd.shutdown()
                httpd.server_close()

        # 4. DaVinci Resolve Fedora 45 GLib/Pango fix + clean --export-label none + auto-detect zip
        dav = next(a for a in cat["distrobox_apps"] if a["id"] == "davinci-resolve")
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "store.db"))
            cmds: list[list[str]] = []
            dbox = DistroboxBackend(
                db,
                base_dir=os.path.join(tmp, "store"),
                cmd_runner=lambda argv, _t: subprocess.CompletedProcess(argv, 1, stdout="", stderr=""),
                streaming_runner=lambda argv, **_kw: (cmds.append(list(argv)) or (0, "ok")),
            )
            zpath = os.path.join(tmp, "DaVinci_Resolve_20_Linux.zip")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("DaVinci_Resolve_20_Linux.run", "#!/bin/sh\necho ok\n")
            ctx = _DummyTaskContext()
            self.assertTrue(dbox.install_davinci_resolve(dav, zpath, ctx)["ok"])
            self.assertTrue(any("disabled-libraries" in " ".join(c) for c in cmds))
            self.assertTrue(any("--export-label" in c and "none" in c for c in cmds))
            db.close()

        # Verify auto-detect zip helper works without crashing
        _ = find_downloaded_davinci_zip()

    def test_v120_db_preserves_external_metadata_and_external_page(self):
        from app import seed_catalog_into_db
        from ui.external_apps_page import ExternalAppsPage

        cat = load_catalog()
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "store.db"))
            try:
                seed_catalog_into_db(db, cat)
                ag = db.get_app("antigravity")
                self.assertIsNotNone(ag)
                self.assertEqual(ag.get("release_source"), "url_regex")
                self.assertTrue(str(ag.get("release_page_url") or "").startswith("https://antigravity.google/"))
                self.assertTrue(bool(ag.get("download_url_regex")))
                self.assertTrue(str(ag.get("fallback_url") or "").endswith("Antigravity.AppImage"))
                self.assertEqual(ag.get("binary_name"), "Antigravity.AppImage")
                self.assertEqual(ag.get("embedded_icon"), "antigravity.svg")
                self.assertEqual(ag.get("startup_wm_class"), "antigravity-app")

                ac = db.get_app("artcraft-launcher")
                self.assertIsNotNone(ac)
                self.assertEqual(ac.get("asset_regex"), "artcraft-launcher-.*-linux-x86_64\\.AppImage$")
                self.assertEqual((ac.get("post_install_flatpak_remote") or {}).get("name"), "artcraft-oci")
                self.assertIn("~/Applications", ac.get("ensure_user_dirs") or [])

                # Partial upsert (as done during details enrichment) must NOT wipe release metadata
                db.upsert_apps([{"id": "antigravity", "backend": "github", "name": "Google Antigravity", "version": "2.99.0"}])
                ag_after = db.get_app("antigravity")
                self.assertEqual(ag_after.get("release_source"), "url_regex")
                self.assertTrue(bool(ag_after.get("download_url_regex")))
                self.assertEqual(ag_after.get("version"), "2.99.0")

                # External apps list contains both github & distrobox entries
                gh_apps = db.list_apps(backend="github", limit=120)
                dbox_apps = db.list_apps(backend="distrobox", limit=60)
                self.assertGreaterEqual(len(gh_apps), 30)
                self.assertGreaterEqual(len(dbox_apps), 3)
            finally:
                db.close()

        # Verify ExternalAppsPage class & DetailsPage inline progress/error UI when display available
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gdk, Gtk

        if Gtk.init_check() and Gdk.Display.get_default() is not None:
            from ui.details_page import DetailsPage

            ep = ExternalAppsPage(on_open_app=lambda _a: None)
            sample = list(cat["third_party_apps"]) + list(cat["distrobox_apps"])
            ep.populate(sample, installed_ids={"opencode"}, update_ids=set())
            self.assertEqual(len(ep._filter_apps()), len(sample))
            ep.set_filter("gnutux")
            self.assertEqual(len(ep._filter_apps()), 18)
            ep.set_filter("distrobox")
            self.assertEqual(len(ep._filter_apps()), len(cat["distrobox_apps"]))
            ep.set_filter("picks")
            self.assertEqual(len(ep._filter_apps()), len(cat["third_party_apps"]) - 18)

            dp = DetailsPage(
                on_install=lambda _a: None,
                on_update=lambda _a: None,
                on_uninstall=lambda _a: None,
                on_launch=lambda _a: None,
                on_cancel_task=lambda _tid: None,
            )
            ag_cat = next(a for a in cat["third_party_apps"] if a["id"] == "antigravity")
            dp.show_app(ag_cat, is_installed=False, has_update=False, is_busy=True)
            t_run = QueueTask(
                task_id="install:antigravity:1",
                app_id="antigravity",
                title="Install: Google Antigravity",
                action="install",
                backend="github",
                status="running",
                progress=0.42,
                downloaded_bytes=42_000_000,
                total_bytes=100_000_000,
                speed_mbps=12.5,
                message="Downloading Antigravity.AppImage...",
            )
            dp.sync_task_progress(t_run)
            self.assertTrue(dp._task_box.get_visible())
            self.assertTrue(dp._task_progress_bar.get_visible())
            self.assertIn("42%", dp._task_progress_bar.get_text())
            t_fail = QueueTask(
                task_id="install:antigravity:1",
                app_id="antigravity",
                title="Install: Google Antigravity",
                action="install",
                backend="github",
                status="failed",
                error="Network timeout",
            )
            dp.sync_task_progress(t_fail)
            self.assertTrue(dp._task_box.get_visible())
            self.assertFalse(dp._task_progress_bar.get_visible())
            self.assertIn("Network timeout", dp._task_status_lbl.get_text())

        # Verify concise External Apps sidebar label across locales
        from i18n import TRANSLATIONS
        self.assertEqual(TRANSLATIONS["ar"]["nav_external"], "تطبيقات خارجية")
        self.assertEqual(TRANSLATIONS["en"]["nav_external"], "External Apps")

        # Verify v1.2.2 AppImage FUSE2 auto-fallback wrapper, unified pill buttons, and Official source badge
        from ui.widgets import SADEEM_STORE_CSS, build_source_badge
        self.assertIn(".sadeem-secondary-btn", SADEEM_STORE_CSS)
        self.assertIn(".sadeem-destructive-btn", SADEEM_STORE_CSS)
        with open(os.path.join(SHARE_DIR, "ui", "details_page.py"), "r", encoding="utf-8") as f:
            dp_src = f.read()
        self.assertIn("sadeem-destructive-btn", dp_src)
        self.assertIn("sadeem-secondary-btn", dp_src)
        with tempfile.TemporaryDirectory() as tmpdir:
            db2 = StoreDB(os.path.join(tmpdir, "s.db"))
            try:
                gb = GitHubBackend(
                    db2,
                    base_dir=os.path.join(tmpdir, "base"),
                    desktop_dir=os.path.join(tmpdir, "apps"),
                    icons_dir=os.path.join(tmpdir, "icons"),
                )
                app_dir = os.path.join(tmpdir, "base", "apps", "antigravity")
                os.makedirs(app_dir, exist_ok=True)
                fake_ai = os.path.join(app_dir, "Antigravity.AppImage")
                with open(fake_ai, "wb") as f:
                    f.write(b"\x7fELF")
                dpath = gb._create_desktop_entry(
                    {"id": "antigravity", "name": "Google Antigravity", "name_ar": "أنتيجرافتي"},
                    fake_ai,
                    "antigravity",
                )
                with open(dpath, "r", encoding="utf-8") as dfp:
                    dtxt = dfp.read()
                wrapper_path = os.path.join(app_dir, "sadeem-launch.sh")
                self.assertTrue(os.path.isfile(wrapper_path))
                with open(wrapper_path, "r", encoding="utf-8") as wfp:
                    wtxt = wfp.read()
                self.assertIn("APPIMAGE_EXTRACT_AND_RUN=1", wtxt)
                self.assertIn("sadeem-app-doctor", wtxt)
                self.assertNotIn("--no-sandbox", wtxt)
                self.assertIn(f'Exec="{wrapper_path}" %U', dtxt)
                self.assertIn(f"Path={app_dir}", dtxt)
                self.assertIn("@accent_bg_color", SADEEM_STORE_CSS)
                with open(os.path.join(SHARE_DIR, "ui", "drivers_page.py"), "r", encoding="utf-8") as df:
                    self.assertIn("sadeem-destructive-btn", df.read())
                with open(os.path.join(SHARE_DIR, "ui", "updates_page.py"), "r", encoding="utf-8") as uf:
                    usrc = uf.read()
                    self.assertIn("sadeem-install-btn", usrc)
                    self.assertIn("sadeem-destructive-btn", usrc)
                    self.assertIn("sadeem-secondary-btn", usrc)
            finally:
                db2.close()

    def test_v124_flatpak_timeout_cached_fallback_parallel_updates_and_nvidia_image_rebase(self):
        import subprocess
        from unittest import mock
        from backends.drivers_backend import DriversBackend
        from backends.flatpak_backend import FlatpakBackend

        # 1. Flatpak list_updates falls back to --cached on TimeoutExpired with clean localized message
        with tempfile.TemporaryDirectory() as tmpdir:
            db = StoreDB(os.path.join(tmpdir, "s.db"))
            try:
                fp = FlatpakBackend(db)
                calls = []
                def _fake_run(argv, **kwargs):
                    calls.append((argv, kwargs.get("timeout")))
                    if "--cached" not in argv:
                        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 60))
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        stdout="org.kde.krita\tKrita\t5.2\tflathub\t12 MB\n",
                        stderr="",
                    )
                with mock.patch.object(fp, "has_flatpak", return_value=True):
                    with mock.patch("backends.flatpak_backend.subprocess.run", side_effect=_fake_run):
                        upds = fp.list_updates()
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[0][1], 60)
                self.assertIn("--cached", calls[1][0])
                self.assertEqual(len(upds), 1)
                self.assertEqual(upds[0]["id"], "org.kde.krita")
                self.assertNotIn("Command '[", fp.last_updates_error)
            finally:
                db.close()

        # 2. Parallel app update check & force_refresh in app.py / github_backend.py
        with open(os.path.join(SHARE_DIR, "app.py"), "r", encoding="utf-8") as f:
            app_src = f.read()
        self.assertIn("ThreadPoolExecutor", app_src)
        self.assertIn("force_refresh=True", app_src)

        # 3. DriversBackend booted Sadeem image detection & atomic prebuilt NVIDIA rebase
        fake_status = json.dumps({
            "deployments": [{
                "booted": True,
                "container-image-reference": "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem:45",
                "requested-packages": ["akmod-nvidia-580xx", "xorg-x11-drv-nvidia-580xx-cuda"],
            }]
        })
        recorded_stream = []
        def _fake_cmd(argv, timeout):
            if argv[:2] == ["rpm-ostree", "status"]:
                return subprocess.CompletedProcess(argv, 0, stdout=fake_status, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        def _fake_stream(argv, on_line=None, cancel_event=None):
            recorded_stream.append(argv)
            return 0, "Rebase queued"

        drv = DriversBackend(cmd_runner=_fake_cmd, streaming_runner=_fake_stream)
        img_info = drv.get_booted_ostree_image()
        self.assertTrue(img_info["is_sadeem_image"])
        self.assertFalse(img_info["is_prebuilt_nvidia"])
        self.assertEqual(img_info["repo_name"], "sadeem")
        self.assertEqual(img_info["tag"], "45")
        self.assertEqual(img_info["layered_nvidia_pkgs"], ["akmod-nvidia-580xx", "xorg-x11-drv-nvidia-580xx-cuda"])

        class _Ctx:
            cancel_event = None
            def log(self, _m): pass
            def set_progress(self, _f): pass

        res = drv.switch_sadeem_image(
            "sadeem-nvidia-580xx",
            _Ctx(),
            image_tag="45",
            uninstall_layered_pkgs=["akmod-nvidia-580xx", "xorg-x11-drv-nvidia-580xx-cuda"],
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["reboot_required"])
        self.assertEqual(
            recorded_stream[-1],
            [
                "pkexec", "rpm-ostree", "rebase",
                "ostree-image-signed:docker://ghcr.io/saifdiv432/sadeem-nvidia-580xx:45",
                "--uninstall=akmod-nvidia-580xx",
                "--uninstall=xorg-x11-drv-nvidia-580xx-cuda",
            ],
        )
        with self.assertRaises(ValueError):
            drv.switch_sadeem_image("evil-image", _Ctx())

    def test_v126_startup_wm_class_auto_detection_sync_and_distrobox_guard(self):
        from backends.distrobox_backend import ensure_exported_desktop_wm_class
        from backends.github_backend import (
            extract_appimage_icon_bytes,
            resolve_startup_wm_class,
        )

        # 1. Catalog entries carry accurate fallback StartupWMClass values
        cat = load_catalog()
        tp = {a["id"]: a for a in cat["third_party_apps"]}
        self.assertEqual(tp["antigravity"]["startup_wm_class"], "antigravity-app")
        self.assertEqual(tp["opencode"]["startup_wm_class"], "ai.opencode.desktop")
        self.assertEqual(tp["misterDM"]["startup_wm_class"], "misterdownloadmanager")
        self.assertEqual(tp["zapfast"]["startup_wm_class"], "zapfast")
        self.assertEqual(tp["ventoy"]["startup_wm_class"], "VentoyGUI.x86_64")

        with tempfile.TemporaryDirectory() as tmpdir:
            # 2. Fake AppImage script implementing --appimage-extract for .desktop + symlinked .DirIcon
            app_dir = os.path.join(tmpdir, "apps", "demo-app")
            os.makedirs(app_dir, exist_ok=True)
            fake_ai = os.path.join(app_dir, "Demo.AppImage")
            fake_script = (
                "#!/usr/bin/env python3\n"
                "import os, sys\n"
                "os.makedirs('squashfs-root/usr/share/icons/hicolor/512x512/apps', exist_ok=True)\n"
                "pat = sys.argv[2] if len(sys.argv) > 2 else ''\n"
                "if pat == '*.desktop':\n"
                "    with open('squashfs-root/real-demo-app.desktop', 'w') as f:\n"
                "        f.write('[Desktop Entry]\\nName=Demo\\nStartupWMClass=real-demo-wm\\nIcon=demo\\n')\n"
                "elif pat == '.DirIcon':\n"
                "    dst = 'squashfs-root/.DirIcon'\n"
                "    if not os.path.lexists(dst):\n"
                "        os.symlink('usr/share/icons/hicolor/512x512/apps/demo.png', dst)\n"
                "elif pat.endswith('demo.png'):\n"
                "    with open('squashfs-root/' + pat, 'wb') as f:\n"
                "        f.write(b'\\x89PNG\\r\\n\\x1a\\nFAKEPNGDATA')\n"
            )
            with open(fake_ai, "w", encoding="utf-8") as f:
                f.write(fake_script)
            os.chmod(fake_ai, 0o755)

            # Embedded StartupWMClass must override a wrong catalog guess
            wm = resolve_startup_wm_class(
                {"id": "demo-app", "startup_wm_class": "WrongGuess"},
                app_dir,
                fake_ai,
            )
            self.assertEqual(wm, "real-demo-wm")

            # Symlinked .DirIcon extraction resolves target safely
            raw_icon, ext = extract_appimage_icon_bytes(fake_ai, "demo")
            self.assertEqual(ext, ".png")
            self.assertTrue(raw_icon.startswith(b"\x89PNG\r\n\x1a\n"))

            # 3. Extracted archive with .desktop omitting StartupWMClass uses desktop filename stem
            tar_dir = os.path.join(tmpdir, "apps", "tar-app")
            os.makedirs(tar_dir, exist_ok=True)
            tar_bin = os.path.join(tar_dir, "tarapp")
            with open(tar_bin, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            with open(os.path.join(tar_dir, "org.example.TarApp.desktop"), "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nName=TarApp\nExec=tarapp\n")
            self.assertEqual(
                resolve_startup_wm_class({"id": "tar-app"}, tar_dir, tar_bin),
                "org.example.TarApp",
            )

            # 4. Archive without any .desktop falls back to catalog or executable basename
            plain_dir = os.path.join(tmpdir, "apps", "plain-app")
            os.makedirs(plain_dir, exist_ok=True)
            plain_bin = os.path.join(plain_dir, "plain-tool")
            with open(plain_bin, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            self.assertEqual(
                resolve_startup_wm_class({"id": "plain-app"}, plain_dir, plain_bin),
                "plain-tool",
            )

            # 5. sync_installed_desktop_entries repairs stale StartupWMClass once and caches sha256
            db = StoreDB(os.path.join(tmpdir, "s.db"))
            try:
                base_dir = os.path.join(tmpdir, "store")
                desk_dir = os.path.join(tmpdir, "applications")
                icons_dir = os.path.join(tmpdir, "icons")
                os.makedirs(desk_dir, exist_ok=True)
                gh = GitHubBackend(db, base_dir=base_dir, desktop_dir=desk_dir, icons_dir=icons_dir)
                desk_file = os.path.join(desk_dir, "sadeem-store-demo-app.desktop")
                with open(desk_file, "w", encoding="utf-8") as f:
                    f.write("[Desktop Entry]\nType=Application\nName=Demo\nStartupWMClass=WrongGuess\n")
                gh._save_state({
                    "demo-app": {
                        "id": "demo-app",
                        "name": "Demo",
                        "version": "1.0",
                        "sha256": "abc123",
                        "install_dir": app_dir,
                        "exec_path": fake_ai,
                        "desktop_file": desk_file,
                        "icon_file": "",
                    }
                })
                changed = gh.sync_installed_desktop_entries([{"id": "demo-app", "startup_wm_class": "WrongGuess"}])
                self.assertEqual(changed, 1)
                with open(desk_file, "r", encoding="utf-8") as f:
                    dtxt = f.read()
                self.assertIn("StartupWMClass=real-demo-wm", dtxt)
                self.assertNotIn("StartupWMClass=WrongGuess", dtxt)
                # Second call is a cached no-op
                self.assertEqual(gh.sync_installed_desktop_entries(), 0)
            finally:
                db.close()

            # 6. Distrobox exported desktop guard injects StartupWMClass only when missing
            dbox_dir = os.path.join(tmpdir, "dbox-apps")
            os.makedirs(dbox_dir, exist_ok=True)
            d_missing = os.path.join(dbox_dir, "sadeem-box-org.example.Tool.desktop")
            with open(d_missing, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nName=Tool\nExec=distrobox-enter\n\n[Desktop Action New]\nName=New\n")
            d_existing = os.path.join(dbox_dir, "sadeem-box-code.desktop")
            with open(d_existing, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nName=Code\nStartupWMClass=Code\n")

            self.assertEqual(ensure_exported_desktop_wm_class("sadeem-box", "org.example.Tool", dbox_dir), 1)
            self.assertEqual(ensure_exported_desktop_wm_class("sadeem-box", "code", dbox_dir), 0)
            with open(d_missing, "r", encoding="utf-8") as f:
                mtxt = f.read()
            self.assertIn("StartupWMClass=org.example.Tool", mtxt)
            self.assertLess(mtxt.index("StartupWMClass=org.example.Tool"), mtxt.index("[Desktop Action New]"))
            with open(d_existing, "r", encoding="utf-8") as f:
                self.assertIn("StartupWMClass=Code", f.read())

    def test_check_background_cli_flattens_catalog_and_runs_update_check(self):
        import app as app_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            captured_cat_items: list[dict] = []
            captured_kwargs: dict = {}

            def fake_run_bg(self_sb, *, flatpak_lister=None, extra_app_lister=None, check_firmware=False, notifier=None):
                captured_kwargs["check_firmware"] = check_firmware
                self.assertIsNotNone(flatpak_lister)
                self.assertIsNotNone(extra_app_lister)
                fp_res = flatpak_lister()
                gh_res = extra_app_lister()
                return {"notified": False, "fp": fp_res, "gh": gh_res}

            def fake_gh_check(self_gh, cat_items, *, force_refresh=False):
                captured_cat_items.extend(cat_items)
                return []

            with (
                unittest.mock.patch.object(app_mod, "StoreDB", lambda: StoreDB(os.path.join(tmpdir, "bg.db"))),
                unittest.mock.patch.object(app_mod.SystemBackend, "run_background_update_check", fake_run_bg),
                unittest.mock.patch.object(app_mod.FlatpakBackend, "list_updates", return_value=[]),
                unittest.mock.patch.object(app_mod.GitHubBackend, "check_updates", fake_gh_check),
            ):
                rc = app_mod.main(["sadeem-store", "--check-background"])

            self.assertEqual(rc, 0)
            self.assertTrue(captured_kwargs.get("check_firmware"))
            self.assertGreater(len(captured_cat_items), 0)
            gh_items = [a for a in captured_cat_items if a.get("backend") == "github"]
            self.assertGreater(len(gh_items), 0)
            for item in gh_items:
                self.assertIsInstance(item.get("metadata"), dict)

    def test_electron_launch_wrapper_and_launch_app_never_auto_add_no_sandbox(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = StoreDB(os.path.join(tmpdir, "s.db"))
            try:
                base_dir = os.path.join(tmpdir, "base")
                desk_dir = os.path.join(tmpdir, "applications")
                icons_dir = os.path.join(tmpdir, "icons")
                os.makedirs(desk_dir, exist_ok=True)
                gh = GitHubBackend(db, base_dir=base_dir, desktop_dir=desk_dir, icons_dir=icons_dir)

                app_dir = os.path.join(base_dir, "apps", "electron-demo")
                os.makedirs(app_dir, exist_ok=True)
                args_log = os.path.join(tmpdir, "args.txt")
                bin_path = os.path.join(app_dir, "electron-demo")
                with open(bin_path, "w", encoding="utf-8") as f:
                    f.write(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{args_log}'\nexit 0\n")
                os.chmod(bin_path, 0o755)

                # Non-SUID chrome-sandbox (standard in extracted Electron tarballs)
                sb_path = os.path.join(app_dir, "chrome-sandbox")
                with open(sb_path, "wb") as f:
                    f.write(b"\x7fELF")
                os.chmod(sb_path, 0o755)

                dpath = gh._create_desktop_entry(
                    {"id": "electron-demo", "name": "Electron Demo"},
                    bin_path,
                    "electron-demo",
                )
                wrapper_path = os.path.join(app_dir, "sadeem-launch.sh")
                with open(wrapper_path, "r", encoding="utf-8") as wf:
                    wtxt = wf.read()
                self.assertNotIn("--no-sandbox", wtxt)
                self.assertNotIn("chrome-sandbox", wtxt)

                # Actually execute generated wrapper and verify --no-sandbox is NOT passed
                res = subprocess.run([wrapper_path, "--version"], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)
                with open(args_log, "r", encoding="utf-8") as af:
                    passed_args = af.read().splitlines()
                self.assertNotIn("--no-sandbox", passed_args)
                self.assertEqual(passed_args, ["--version"])

                # Also test launch_app() fallback when wrapper is absent: must NOT inject --no-sandbox
                os.remove(wrapper_path)
                gh._save_state({
                    "electron-demo": {
                        "id": "electron-demo",
                        "name": "Electron Demo",
                        "version": "1.0.0",
                        "install_dir": app_dir,
                        "exec_path": bin_path,
                        "desktop_file": dpath,
                        "icon_file": "",
                    }
                })
                launched_cmds = []
                with unittest.mock.patch(
                    "backends.github_backend.subprocess.Popen",
                    side_effect=lambda cmd, **_kw: launched_cmds.append(list(cmd)),
                ):
                    self.assertTrue(gh.launch_app({"id": "electron-demo"}))
                self.assertEqual(len(launched_cmds), 1)
                self.assertNotIn("--no-sandbox", launched_cmds[0])
            finally:
                db.close()


class TestPhaseB3FlatpakProgress(unittest.TestCase):
    def test_install_and_update_omit_noninteractive_and_keep_y(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "b3_args.db"))
            try:
                fp = FlatpakBackend(db)
                recorded: list[list[str]] = []

                def _fake_run(argv, _ctx, **_kw):
                    recorded.append(list(argv))
                    return 0, "ok"

                task = QueueTask(
                    task_id="t-b3",
                    app_id="org.example.App",
                    title="App",
                    action="install",
                    backend="flatpak",
                )
                ctx = TaskContext(task, lambda _t: None)
                with unittest.mock.patch.object(fp, "_run_flatpak_task", side_effect=_fake_run):
                    fp.install_app("org.example.App", ctx)
                    fp.update_app("org.example.App", ctx)
                    fp.update_app(None, ctx)

                self.assertEqual(recorded[0], ["flatpak", "install", "-y", "flathub", "org.example.App"])
                self.assertEqual(recorded[1], ["flatpak", "update", "-y", "org.example.App"])
                self.assertEqual(recorded[2], ["flatpak", "update", "-y"])
                for cmd in recorded:
                    self.assertIn("-y", cmd)
                    self.assertNotIn("--noninteractive", cmd)
            finally:
                db.close()

    def test_ansi_osc_stripping_monotonic_nm_progress_and_10hz_throttle(self):
        from backends.flatpak_backend import FlatpakProgressTracker
        from utils import strip_terminal_escapes

        raw = "\x1b]9;4;1;42\x07\x1b]0;flatpak\x1b\\\x1b[1;32mInstalling 2/4… 40%  3.5 MB/s\x1b[0m"
        cleaned = strip_terminal_escapes(raw)
        self.assertEqual(cleaned, "Installing 2/4… 40%  3.5 MB/s")
        self.assertNotIn("\x1b", cleaned)

        tracker = FlatpakProgressTracker()
        stream_lines = [
            "\x1b]9;4;1;20\x07Installing 1/4… 20% 2.0 MB/s",
            "\x1b]9;4;1;100\x07Installing 1/4… 100% 3.0 MB/s",
            "\x1b]9;4;1;5\x07Installing 2/4… 5% 3.5 MB/s",
            "\x1b]9;4;1;50\x07Installing 2/4… 50% 4.0 MB/s",
            "\x1b]9;4;1;10\x07Installing 3/4… 10% 4.2 MB/s",
            "\x1b]9;4;1;80\x07Installing 4/4… 80% 5.0 MB/s",
            "\x1b]9;4;1;100\x07Installing 4/4… 100% 5.0 MB/s",
        ]
        seen_progress: list[float] = []
        for ln in stream_lines:
            c, ov, _spd, _sc = tracker.feed(ln)
            self.assertNotIn("\x1b", c)
            self.assertIsNotNone(ov)
            seen_progress.append(ov)
        # Strictly non-decreasing across 1/4 -> 2/4 -> 3/4 -> 4/4 (never jumps backward!)
        for prev, curr in zip(seen_progress, seen_progress[1:]):
            self.assertGreaterEqual(curr, prev, f"Progress moved backward: {seen_progress}")
        self.assertAlmostEqual(seen_progress[0], 0.05, places=3)
        self.assertAlmostEqual(seen_progress[1], 0.25, places=3)
        self.assertAlmostEqual(seen_progress[2], 0.2625, places=3)
        self.assertAlmostEqual(seen_progress[3], 0.375, places=3)
        self.assertAlmostEqual(seen_progress[4], 0.525, places=3)
        self.assertAlmostEqual(seen_progress[5], 0.95, places=3)

        # PTY burst of 80 rapid CR progress updates over ~0.35s should throttle UI emits (~10/s)
        with tempfile.TemporaryDirectory() as tmp:
            db = StoreDB(os.path.join(tmp, "b3_pty.db"))
            try:
                fp = FlatpakBackend(db)
                task = QueueTask(
                    task_id="t-b3-pty",
                    app_id="org.example.BigApp",
                    title="BigApp",
                    action="install",
                    backend="flatpak",
                )
                emitted_progress: list[float] = []
                ctx = TaskContext(task, lambda t_obj: emitted_progress.append(t_obj.progress))
                script = (
                    "import sys, time\n"
                    "for step in (1, 2):\n"
                    "    for pct in range(0, 101, 2):\n"
                    "        sys.stdout.write(f'\\x1b]9;4;1;{pct}\\x07Installing {step}/2... {pct}% 4.2 MB/s\\r')\n"
                    "        sys.stdout.flush()\n"
                    "        time.sleep(0.004)\n"
                    "sys.stdout.write('Installation complete.\\n')\n"
                    "sys.stdout.flush()\n"
                )
                rc, _out = fp._run_flatpak_task([sys.executable, "-c", script], ctx, ui_min_interval=0.10)
                self.assertEqual(rc, 0)
                self.assertEqual(task.progress, 1.0)
                # 102 CR frames in ~0.4s -> should emit far fewer than 102 UI callbacks (<= 25)
                self.assertLess(len(emitted_progress), 25, f"UI not throttled: {len(emitted_progress)} emits")
                self.assertGreaterEqual(len(emitted_progress), 3)
                for prev, curr in zip(emitted_progress, emitted_progress[1:]):
                    self.assertGreaterEqual(curr, prev, f"UI progress went backward: {emitted_progress}")
                for log_ln in task.logs:
                    self.assertNotIn("\x1b", log_ln)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
