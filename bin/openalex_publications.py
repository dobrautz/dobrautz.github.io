#!/usr/bin/env python3
"""Build the publication lists for the CASUS website from OpenAlex.

Writes two files in the format the CASUS website plugin reads (the same format
as https://github.com/acangi/acangi.github.io/tree/main/_data):

    assets/json/articles.json   journal articles
    assets/json/preprints.json  preprints without a published journal version

Each entry: {"title", "year", "authors", "venue", "doi", "url", "type", "pdf"},
with type "journal" or "preprint", newest first.

Policy: the lists hold journal articles and preprints that have not been
published in a journal yet. Everything else OpenAlex links to the author
(datasets, software, peer-review records, book chapters, Faraday Discussions
"general discussion" transcripts, ...) is left out and only reported.

Runs with the Python standard library only:
    python3 bin/openalex_publications.py            # write the files
    python3 bin/openalex_publications.py --dry-run  # only report
The GitHub workflow .github/workflows/update-publications.yml runs it daily.
"""
import html
import json
import os
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request

# --- CONFIGURATION -----------------------------------------------------------
# Works of these ORCIDs are listed. Add the ORCIDs of group members to also list
# their papers without Werner as a co-author.
ORCIDS = ["0000-0001-6479-1874"]  # Werner Dobrautz

# OpenAlex work IDs (e.g. "W1234567890") to leave out by hand.
EXCLUDE_WORK_IDS = set()

# Titles matching this are not research papers.
EXCLUDE_TITLE = re.compile(r"general discussion", re.I)

# Journal abbreviations where OpenAlex's own abbreviation is not usable.
VENUE_OVERRIDES = {
    "Quantum": "Quantum",
    "PRX Quantum": "PRX Quantum",
    "Physical review. B./Physical review. B": "Phys. Rev. B",
}

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "assets" / "json"
ARTICLES_FILE = OUT_DIR / "articles.json"
PREPRINTS_FILE = OUT_DIR / "preprints.json"

API = "https://api.openalex.org"
USER_AGENT = "dobrautz.github.io publication list (https://github.com/dobrautz/dobrautz.github.io)"
API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
# Refuse to write if the new lists are much shorter than the current ones
# (a broken API answer must not empty the website). Override with FORCE=1.
MIN_KEEP_FRACTION = 0.8
PREPRINT_SERVERS = ("arxiv", "chemrxiv", "biorxiv", "research square", "ssrn", "preprints.org")


def get(path, params):
    if API_KEY:
        params = dict(params, api_key=API_KEY)
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # network errors, 429, 5xx
            if attempt == 3:
                raise RuntimeError(f"OpenAlex request failed: {url}: {e}") from e
            time.sleep(5 * (attempt + 1))


def fetch_works():
    select = ("id,doi,title,display_name,publication_year,publication_date,type,"
              "primary_location,locations,best_oa_location,authorships")
    works, cursor = {}, "*"
    while cursor:
        d = get("works", {"filter": "author.orcid:" + "|".join(ORCIDS),
                          "select": select, "per-page": 200, "cursor": cursor})
        for w in d["results"]:
            works[w["id"]] = w
        cursor = d["meta"].get("next_cursor") if d["results"] else None
    return list(works.values())


def fetch_abbreviations(source_ids):
    abbr, ids = {}, sorted(source_ids)
    for i in range(0, len(ids), 50):
        d = get("sources", {"filter": "openalex:" + "|".join(ids[i:i + 50]),
                            "select": "id,abbreviated_title", "per-page": 50})
        for s in d["results"]:
            abbr[s["id"]] = s.get("abbreviated_title") or ""
    return abbr


def clean_title(t):
    t = html.unescape(re.sub(r"<[^>]+>", "", t or ""))
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\b([A-Za-z]) -(?=[A-Za-z])", r"\1-", t)   # "N -Electron" -> "N-Electron"
    t = re.sub(r"(?<=[a-z])- ([A-Z])\b", r"-\1", t)        # "large- U" -> "large-U"
    return t


def norm(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())


def venue_name(source, abbr):
    name = (source or {}).get("display_name") or ""
    if name in VENUE_OVERRIDES:
        return VENUE_OVERRIDES[name]
    short = abbr.get((source or {}).get("id"), "")
    if not short:
        return name
    # OpenAlex abbreviations have no dots ("J Chem Phys"): add one to every
    # word that is a shortened word of the full name.
    full = [w.lower() for w in re.findall(r"[A-Za-z]+", name)]
    out = []
    for w in short.split():
        lw = w.lower()
        cut = any(f.startswith(lw) and len(f) > len(lw) for f in full) and lw not in full
        out.append(w + "." if cut else w)
    return " ".join(out)


def is_preprint_server(loc):
    name = ((loc or {}).get("source") or {}).get("display_name") or ""
    return any(s in name.lower() for s in PREPRINT_SERVERS)


def arxiv_id(w):
    for loc in w.get("locations") or []:
        m = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+/[0-9]{7})", loc.get("landing_page_url") or "")
        if m:
            return m.group(1)
    m = re.search(r"10\.48550/arxiv\.(.+)$", (w.get("doi") or "").lower())
    return m.group(1) if m else ""


def build():
    works = fetch_works()
    if not works:
        raise RuntimeError("OpenAlex returned no works; not touching the lists")
    journal_sources = {loc["source"]["id"] for w in works for loc in (w.get("locations") or [])
                       if (loc.get("source") or {}).get("type") == "journal"}
    abbr = fetch_abbreviations(journal_sources) if journal_sources else {}

    articles, preprints, skipped = [], [], []
    for w in works:
        wid = w["id"].rsplit("/", 1)[-1]
        title = clean_title(w.get("title") or w.get("display_name"))
        if wid in EXCLUDE_WORK_IDS or EXCLUDE_TITLE.search(title):
            skipped.append((wid, w.get("type"), title))
            continue
        authors = ", ".join(clean_title((a.get("author") or {}).get("display_name"))
                            for a in w.get("authorships") or [] if (a.get("author") or {}).get("display_name"))
        doi = (w.get("doi") or "").replace("https://doi.org/", "")
        journal_loc = next((loc for loc in w.get("locations") or []
                            if (loc.get("source") or {}).get("type") == "journal"), None)
        entry = {"title": title, "year": w.get("publication_year"), "authors": authors,
                 "_date": w.get("publication_date") or ""}
        if w.get("type") in ("article", "review", "letter") and journal_loc and not doi.lower().startswith("10.48550/"):
            pdf = (w.get("best_oa_location") or {}).get("pdf_url") or f"https://doi.org/{doi}"
            articles.append(dict(entry, venue=venue_name(journal_loc["source"], abbr), doi=doi,
                                 url=f"https://doi.org/{doi}" if doi else w["id"], type="journal", pdf=pdf))
        elif w.get("type") == "preprint" or is_preprint_server(w.get("primary_location")):
            ax = arxiv_id(w)
            server = ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "Preprint"
            preprints.append(dict(entry, venue="arXiv" if ax else server,
                                  doi="" if ax or doi.lower().startswith("10.48550/") else doi,
                                  url=f"https://arxiv.org/abs/{ax}" if ax else (f"https://doi.org/{doi}" if doi else w["id"]),
                                  type="preprint", pdf=f"https://arxiv.org/pdf/{ax}" if ax else ""))
        else:
            skipped.append((wid, w.get("type"), title))

    # A preprint whose journal version is listed is left out.
    published = {norm(a["title"]) for a in articles}
    kept = []
    for p in preprints:
        (skipped.append(("-", "published preprint", p["title"])) if norm(p["title"]) in published else kept.append(p))
    preprints = kept

    def finish(lst):
        lst.sort(key=lambda e: (e["year"] or 0, e["_date"], e["title"]), reverse=True)
        for e in lst:
            del e["_date"]
        return lst
    return finish(articles), finish(preprints), skipped


def main():
    dry = "--dry-run" in sys.argv
    articles, preprints, skipped = build()
    print(f"{len(articles)} journal articles, {len(preprints)} preprints")
    for wid, typ, title in sorted(skipped, key=lambda s: str(s[1])):
        print(f"  left out [{typ}] {title[:90]} ({wid})")
    if dry:
        return
    old = 0
    for f in (ARTICLES_FILE, PREPRINTS_FILE):
        if f.exists():
            old += len(json.loads(f.read_text(encoding="utf-8")))
    new = len(articles) + len(preprints)
    if old and new < MIN_KEEP_FRACTION * old and os.getenv("FORCE") != "1":
        sys.exit(f"Refusing to shrink the lists from {old} to {new} entries (set FORCE=1 to allow)")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for f, data in ((ARTICLES_FILE, articles), (PREPRINTS_FILE, preprints)):
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {f.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
