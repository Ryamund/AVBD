"""Export licensed entries from WebTorrent's public sample catalog for AVdb."""

import argparse
import csv
import re
from html.parser import HTMLParser
from pathlib import Path


ENTRIES = {
    "big-buck-bunny": (2026062601, "BIG-BUCK-BUNNY-2008", "Big Buck Bunny", "Animated short"),
    "cosmos-laundromat": (2026062602, "COSMOS-LAUNDROMAT-2015", "Cosmos Laundromat", "Animated short"),
    "tears-of-steel": (2026062603, "TEARS-OF-STEEL-2012", "Tears of Steel", "Science fiction short"),
}


class Catalog(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entry = None
        self.magnets = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        torrent = re.fullmatch(r"https://webtorrent\.io/torrents/([a-z-]+)\.torrent", href)
        if torrent:
            self.entry = torrent[1]
        if self.entry in ENTRIES and re.match(r"magnet:\?xt=urn:btih:[0-9a-fA-F]{40}(?=&|$)", href):
            self.magnets[self.entry] = href
            self.entry = None

    def handle_endtag(self, tag):
        if tag == "li":
            self.entry = None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    catalog = Catalog()
    catalog.feed(args.snapshot.read_text(encoding="utf-8"))
    if catalog.magnets.keys() != ENTRIES.keys():
        raise SystemExit("Catalog changed. Review the licensed source links before exporting.")
    with args.output.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(("tid", "number", "title", "magnet", "website", "section", "category"))
        for slug, (tid, number, title, category) in ENTRIES.items():
            writer.writerow((tid, number, title, catalog.magnets[slug], "webtorrent", "Creative Commons", category))
    print(f"{len(catalog.magnets)} licensed titles exported")


if __name__ == "__main__":
    main()
