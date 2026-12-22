# Fedora COPR's "make srpm" build method runs:  make -f .copr/Makefile srpm outdir=DIR
# Builds the source RPM from the checked-out commit. Release is the commit count plus
# the short hash, so every push to master makes a newer package for dnf and Discover.

TOP     := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
outdir  ?= $(TOP)/rpmbuild
# COPR's checkout belongs to another user; allow it for these commands only
GIT     := git -c safe.directory='*'

srpm:
	command -v git >/dev/null && command -v rpmbuild >/dev/null || dnf -y install git rpm-build
	set -e; cd "$(TOP)"; \
	version=$$(sed -n 's/^Version:[[:space:]]*//p' saddle-up.spec); \
	app=$$(sed -n 's/^__version__ = "\(.*\)"/\1/p' saddleup/__init__.py); \
	[ "$$version" = "$$app" ] || { echo "saddle-up.spec says $$version, saddleup/__init__.py says $$app"; exit 1; }; \
	release="$$($(GIT) rev-list --count HEAD).git$$($(GIT) rev-parse --short HEAD)"; \
	mkdir -p "$(outdir)"; \
	$(GIT) archive --prefix="saddle-up-$$version/" -o "$(outdir)/saddle-up-$$version.tar.gz" HEAD; \
	sed "s/^Release:.*/Release:        $$release%{?dist}/" saddle-up.spec > "$(outdir)/saddle-up.spec"; \
	rpmbuild -bs --define "_sourcedir $(outdir)" --define "_srcrpmdir $(outdir)" "$(outdir)/saddle-up.spec"

.PHONY: srpm
