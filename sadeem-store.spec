Name:           sadeem-store
Version:        %{?pkg_version}%{!?pkg_version:1.0.2}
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

%post
gtk-update-icon-cache -f -t %{_datadir}/icons/hicolor >/dev/null 2>&1 || :

%postun
gtk-update-icon-cache -f -t %{_datadir}/icons/hicolor >/dev/null 2>&1 || :

%files
%doc README.md
%attr(0755,root,root) %{_bindir}/sadeem-store
%{_datadir}/sadeem-store/
%{_datadir}/applications/org.sadeem.Store.desktop
%{_datadir}/icons/hicolor/scalable/apps/org.sadeem.Store.svg
%{_datadir}/icons/hicolor/scalable/apps/sadeem-store.svg

%changelog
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
