#!/usr/bin/python3
"""Turns `appstreamcli compose` output into a catalog Discover can match to the package.

COPR serves repos through Pulp, which publishes no AppStream catalog, so the RPM ships
its own in /usr/share/swcatalog/xml. compose leaves out what a repo catalog would have:
the package name (how Discover's PackageKit backend links the app to the installed
package) and the origin (where the cached icons are looked up).

    catalog-fixup.py IN.xml.gz OUT.xml PKGNAME ORIGIN
"""
import gzip
import sys
import xml.etree.ElementTree as ET


def main(src: str, dest: str, pkgname: str, origin: str) -> None:
    with gzip.open(src) as f:
        tree = ET.parse(f)
    root = tree.getroot()
    root.set("origin", origin)
    components = root.findall("component")
    if not components:
        sys.exit(f"{src} has no components")
    for comp in components:
        for old in comp.findall("pkgname"):
            comp.remove(old)
        pkg = ET.Element("pkgname")
        pkg.text = pkgname
        ids = [i for i, child in enumerate(comp) if child.tag == "id"]
        comp.insert(ids[0] + 1 if ids else 0, pkg)
    ET.indent(tree, space="  ")
    tree.write(dest, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__.strip().splitlines()[-1].strip())
    main(*sys.argv[1:])
