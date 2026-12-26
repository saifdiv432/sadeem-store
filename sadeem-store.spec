Name:           sadeem-store
Version:        %{?pkg_version}%{!?pkg_version:1.2.6}
Release:        1
Summary:        Sadeem Store — Modern Software Center for Sadeem OS (GTK4 + Libadwaita)
License:        GPL-3.0-or-later
URL:            https://github.com/saifdiv432/sadeem-store
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

Requires:       python3
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       flatpak
Requires:       pciutils
Requires:       usbutils
Requires:       rpm-ostree
Requires:       skopeo
Requires:       fwupd
Requires:       distrobox
Requires:       hicolor-icon-theme

%description
Sadeem Store (متجر سديم) is a lightweight, zero-daemon GTK4 + Libadwaita
software center for Sadeem OS (Fedora Atomic Silverblue / GNOME / Wayland),
integrating local AppStream + Flathub API v2, verified GitHub Releases in
user space, native Sadeem apps, hardware/drivers management, Distrobox
recipes (including guided DaVinci Resolve), and independent rpm-ostree/fwupd updates.

%prep
%setup -q

%build
# Pure Python + GTK4/Libadwaita UI; no native compilation required.

%install
install -D -m 0755 usr/bin/sadeem-store %{buildroot}%{_bindir}/sadeem-store
install -d -m 0755 %{buildroot}%{_datadir}/sadeem-store
cp -a usr/share/sadeem-store/* %{buildroot}%{_datadir}/sadeem-store/
install -d -m 0755 %{buildroot}%{_datadir}/sadeem-store/icons
for iconf in usr/share/sadeem-store/icons/*.svg usr/share/sadeem-store/icons/*.png; do
  if [ -f "${iconf}" ]; then
    install -m 0644 "${iconf}" %{buildroot}%{_datadir}/sadeem-store/icons/
  fi
done
install -D -m 0644 usr/share/applications/org.sadeem.Store.desktop %{buildroot}%{_datadir}/applications/org.sadeem.Store.desktop
install -D -m 0644 usr/share/icons/hicolor/scalable/apps/org.sadeem.Store.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/org.sadeem.Store.svg
ln -sfn org.sadeem.Store.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/sadeem-store.svg

install -D -m 0644 etc/polkit-1/rules.d/49-sadeem-updater.rules %{buildroot}%{_sysconfdir}/polkit-1/rules.d/49-sadeem-updater.rules

install -D -m 0644 usr/lib/systemd/user/sadeem-store-check.service %{buildroot}%{_prefix}/lib/systemd/user/sadeem-store-check.service
install -D -m 0644 usr/lib/systemd/user/sadeem-store-check.timer %{buildroot}%{_prefix}/lib/systemd/user/sadeem-store-check.timer
install -d -m 0755 %{buildroot}%{_prefix}/lib/systemd/user/timers.target.wants
ln -sfn ../sadeem-store-check.timer %{buildroot}%{_prefix}/lib/systemd/user/timers.target.wants/sadeem-store-check.timer

%post
gtk-update-icon-cache -f -t %{_datadir}/icons/hicolor >/dev/null 2>&1 || :

%postun
gtk-update-icon-cache -f -t %{_datadir}/icons/hicolor >/dev/null 2>&1 || :

%files
%license LICENSE
%doc README.md
%attr(0755,root,root) %{_bindir}/sadeem-store
%{_datadir}/sadeem-store/
%{_datadir}/applications/org.sadeem.Store.desktop
%{_datadir}/icons/hicolor/scalable/apps/org.sadeem.Store.svg
%{_datadir}/icons/hicolor/scalable/apps/sadeem-store.svg
%config(noreplace) %{_sysconfdir}/polkit-1/rules.d/49-sadeem-updater.rules
%{_prefix}/lib/systemd/user/sadeem-store-check.service
%{_prefix}/lib/systemd/user/sadeem-store-check.timer
%{_prefix}/lib/systemd/user/timers.target.wants/sadeem-store-check.timer

%changelog
* Sat Dec 26 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.2.6-1
- Auto-detect upstream StartupWMClass from embedded AppImage and archive .desktop files (fixing missing taskbar/dock icons on Wayland/GNOME Shell for Antigravity, OpenCode, GNUTUX apps, and all external apps)
- Extract AppImage .DirIcon/embedded icon as fallback and silently sync StartupWMClass for already-installed third-party desktop entries on startup
- Guard distrobox-exported .desktop launchers with fallback StartupWMClass when omitted upstream

* Thu Dec 24 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.1.6-1
- Fix NVIDIA driver installation failing on fresh Silverblue installs by removing premature pre-reboot `akmods --force` invocation and clearing read-only rpm-ostree checks before driver transactions
- Prevent non-fatal fwupdmgr failures from failing a succeeded rpm-ostree OS upgrade
- Rename Sadeem System catalog entry to Sadeem Settings (إعدادات سديم)

* Fri Dec 04 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.4-1
- Detect OCI image updates accurately via `skopeo inspect --no-tags` comparing remote Digest against booted and staged digests (with rpm-ostree upgrade --check fallback) and add `Requires: skopeo`
- Implement lazy page loading and shared ThreadPoolExecutor background dispatching across Store pages for instant zero-freeze navigation

* Fri Dec 04 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.3-1
- Polish UI: remove sidebar subtitle, set flat header download button, drop colored top page icon badges, full-width carousel banner with inner overlay arrows, standard Libadwaita .card tiles, neutral active category chips, and immediate installed Flatpak filtering in Explore picks
- Migrate Polkit 49-sadeem-updater.rules and systemd user timer (sadeem-store-check.timer) to sadeem-store
- Add clean --check-background handler skipping active rpm-ostree transactions and pending reboots silently, reporting honest update notifications without misleading full OCI image sizes, attributed to org.sadeem.Store opening --tab=updates

* Fri Dec 04 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.2-1
- Remove false sadeem-system process conflict block and rely solely on rpm-ostree status --json transaction state (auto-waiting/cancelling read-only check/refresh-md transactions)
- Redesign Updates page with a clear 4-state sequential workflow and live inline ProgressBar, stage status, cancel control, and streaming log expander inside the update cards
- Stream rpm-ostree upgrade via pseudo-TTY (pty.openpty) splitting on \\r and \\n with monotonic OstreeProgressTracker (0% -> 100%) and localized Arabic firmware phrasing ("البرامج الثابتة") across all 10 languages

* Thu Dec 03 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.1-1
- Prioritize downloaded/cached icon_url artwork over local fallbacks and support Gtk.Image/Gtk.Picture updates
- Replace approximate third-party icons with official icons and HTTP 200 icon_url links for ZapFast, MisterDM, DaVinci Resolve, VSCode, and Google Chrome
- Install both .svg and .png icons in usr/share/sadeem-store/icons/

* Thu Dec 03 2026 Sadeem OS <saifdiv432@users.noreply.github.com> - 1.0.0-1
- Initial standalone v1.0.0 release of Sadeem Store (sadeem-store)
