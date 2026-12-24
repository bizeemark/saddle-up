# Built in Fedora COPR from .copr/Makefile, which sets Release from the git history
# so every push to master is a newer package.
%global appdir %{_libexecdir}/saddle-up

Name:           saddle-up
Version:        1.0.0
Release:        1%{?dist}
Summary:        Network drive mount manager (rclone, NFS) for KDE Plasma and GNOME
License:        BSD-3-Clause
URL:            https://github.com/bizeemark/saddle-up
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  desktop-file-utils
BuildRequires:  appstream
BuildRequires:  appstream-compose
# For %%check: the tests use the real ssh-keygen, systemd-escape and gpg
BuildRequires:  openssh-clients
BuildRequires:  systemd
BuildRequires:  gnupg2

Requires:       %{name}-cli = %{version}-%{release}
Requires:       python3-pyside6
Requires:       polkit
Requires:       hicolor-icon-theme
# Preferred for SSH password prompts on KDE; elsewhere the app uses its own window, so
# don't pull KDE libraries onto GNOME
Recommends:     (ksshaskpass if plasma-workspace)

%description
Saddle Up mounts folders from other machines and storage services as ordinary
folders: SSH/SFTP, NFS, SMB, WebDAV/Nextcloud, Google Drive, OneDrive, Dropbox,
S3-compatible storage and Backblaze B2. Each mount is a systemd unit that
starts when opened and gives up quickly when the remote is out of reach.

This package is the desktop app. The terminal version is saddle-up-cli.

%package cli
Summary:        Network drive mount manager (rclone, NFS), terminal version
Requires:       python3
Requires:       rclone
Requires:       fuse3
Requires:       openssh-clients
Requires:       systemd
# Locks the secrets in backups with the user's passcode
Requires:       gnupg2
Recommends:     nfs-utils

%description cli
The terminal version of Saddle Up (saddle-up-cli), and the root helper and
shared code the desktop app uses. Works on machines without a desktop.

%prep
%autosetup

%build
# Nothing to build: plain Python

%install
install -d %{buildroot}%{appdir}/saddleup/gui %{buildroot}%{appdir}/docs
install -p -m 644 saddleup/*.py %{buildroot}%{appdir}/saddleup/
install -p -m 644 saddleup/gui/*.py %{buildroot}%{appdir}/saddleup/gui/
install -p -m 755 bin/saddle-up bin/saddle-up-askpass bin/saddle-up-cli bin/saddle-up-helper \
    %{buildroot}%{appdir}/
install -p -m 644 docs/google-client-id.md %{buildroot}%{appdir}/docs/
for d in icons/hicolor/*/; do
    size=$(basename "$d")
    install -D -p -m 644 "$d/apps/saddle-up.png" \
        %{buildroot}%{_datadir}/icons/hicolor/$size/apps/saddle-up.png
done
# The window falls back to icons next to the app when the theme has none
ln -s %{_datadir}/icons %{buildroot}%{appdir}/icons
install -d %{buildroot}%{_bindir}
ln -s %{appdir}/saddle-up %{buildroot}%{_bindir}/saddle-up
ln -s %{appdir}/saddle-up-cli %{buildroot}%{_bindir}/saddle-up-cli
desktop-file-install --dir=%{buildroot}%{_datadir}/applications data/saddle-up.desktop
# AppStream: Discover lists the app (search, Installed, screenshots) from this
install -D -p -m 644 data/io.github.bizeemark.SaddleUp.metainfo.xml \
    %{buildroot}%{_datadir}/metainfo/io.github.bizeemark.SaddleUp.metainfo.xml
# COPR's Pulp repos publish no AppStream catalog, so ship our own: Discover then
# lists the installed app (Installed, updates with icon) by its package name
appstreamcli compose --no-net --origin=saddle-up --result-root=%{buildroot} \
    --components=io.github.bizeemark.SaddleUp %{buildroot}
%{python3} data/catalog-fixup.py %{buildroot}%{_datadir}/swcatalog/xml/saddle-up.xml.gz \
    %{buildroot}%{_datadir}/swcatalog/xml/saddle-up.xml saddle-up saddle-up
rm %{buildroot}%{_datadir}/swcatalog/xml/saddle-up.xml.gz
# The full version-release, for About and saddle-up-cli --version
echo 'VERSION = "%{version}-%{release}"' > %{buildroot}%{appdir}/saddleup/_build.py
%py_byte_compile %{python3} %{buildroot}%{appdir}/saddleup

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/saddle-up.desktop
appstreamcli validate --no-net %{buildroot}%{_datadir}/metainfo/io.github.bizeemark.SaddleUp.metainfo.xml
appstreamcli validate --no-net %{buildroot}%{_datadir}/swcatalog/xml/saddle-up.xml
grep -q '<pkgname>saddle-up</pkgname>' %{buildroot}%{_datadir}/swcatalog/xml/saddle-up.xml
%{python3} -m unittest discover -s tests

# Removed for good, not upgraded: scheduled backups run the helper, so turn them off
# (rpm-ostree doesn't run this; there the service's ConditionPathExists skips them)
%preun cli
if [ "$1" -eq 0 ] && grep -qs ' %{appdir}/saddle-up-helper ' \
        /etc/systemd/system/saddle-up-backup.service; then
    systemctl disable --now saddle-up-backup.timer >/dev/null 2>&1 || :
    rm -f /etc/systemd/system/saddle-up-backup.timer \
          /etc/systemd/system/saddle-up-backup.service
    systemctl daemon-reload >/dev/null 2>&1 || :
fi
:

%files
%{_bindir}/saddle-up
%{appdir}/saddle-up
%{appdir}/saddle-up-askpass
%{appdir}/icons
%{appdir}/saddleup/gui/app.py
%{appdir}/saddleup/gui/askpass.py
%{appdir}/saddleup/gui/desktop.py
%{appdir}/saddleup/gui/icons.py
%{appdir}/saddleup/gui/__pycache__/app.*
%{appdir}/saddleup/gui/__pycache__/askpass.*
%{appdir}/saddleup/gui/__pycache__/desktop.*
%{appdir}/saddleup/gui/__pycache__/icons.*
%{_datadir}/applications/saddle-up.desktop
%{_datadir}/metainfo/io.github.bizeemark.SaddleUp.metainfo.xml
%{_datadir}/swcatalog/xml/saddle-up.xml
%{_datadir}/swcatalog/icons/saddle-up/
%{_datadir}/icons/hicolor/*/apps/saddle-up.png

%files cli
%license LICENSE
%doc README.md
%{_bindir}/saddle-up-cli
%dir %{appdir}
%{appdir}/saddle-up-cli
%{appdir}/saddle-up-helper
%{appdir}/docs
%dir %{appdir}/saddleup
%{appdir}/saddleup/*.py
%{appdir}/saddleup/__pycache__
%dir %{appdir}/saddleup/gui
%{appdir}/saddleup/gui/__init__.py
%{appdir}/saddleup/gui/backend.py
%dir %{appdir}/saddleup/gui/__pycache__
%{appdir}/saddleup/gui/__pycache__/__init__.*
%{appdir}/saddleup/gui/__pycache__/backend.*

%changelog
* Tue Dec 22 2026 bizeemark - 1.0.0-1
- First package: the desktop app and saddle-up-cli
