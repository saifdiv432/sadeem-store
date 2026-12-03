# Sadeem Store (`sadeem-store`)

A modern, zero-daemon software center for **Sadeem OS** (Fedora 45 / GNOME / Wayland) built with Python 3, GTK4, and Libadwaita.

## Architecture

- `usr/bin/sadeem-store` — Application entry point
- `usr/share/sadeem-store/app.py` — `org.sadeem.Store` GTK4/Libadwaita shell (`Adw.NavigationSplitView` + `Adw.HeaderBar`)
- `usr/share/sadeem-store/i18n.py` — Full Arabic (RTL) & English (LTR) localization
- `usr/share/sadeem-store/db.py` — Local SQLite + FTS5 catalog & ETag cache (`~/.cache/sadeem-store/store.db`)
- `usr/share/sadeem-store/catalog.json` — Curated native Sadeem apps, verified GitHub releases (`misterDM`, `zapfast`), and Flathub picks
- `usr/share/sadeem-store/backends/` — Modular Flatpak, GitHub user-space, System (`rpm-ostree` / `fwupdmgr`), and Queue engines
- `usr/share/sadeem-store/ui/` — Explore, Sadeem Apps, Categories, Installed, Updates, Drivers (Stage 2 ready), Details, and Queue Drawer views
