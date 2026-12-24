#!/usr/bin/env python3
"""Build the publication lists for the CASUS website from OpenAlex.

Writes one list, assets/json/publications.json, in the entry format the CASUS
website plugin reads (as in https://github.com/acangi/acangi.github.io/tree/main/_data):

    {"title", "year", "authors", "venue", "doi", "url", "type", "pdf"}

newest first. "type" is "journal" or "preprint"; "preprint" marks the entries
the CASUS page shows with a "Preprint" badge.

Policy: the lists hold journal articles and preprints that have not been
published in a journal yet. Everything else OpenAlex links to the author
(datasets, software, peer-review records, book chapters, Faraday Discussions
"general discussion" transcripts, ...) is left out and only reported.

Runs with the Python standard library only:
    python3 bin/openalex_publications.py            # write the files
    python3 bin/openalex_publications.py --dry-run  # only report
    python3 bin/openalex_publications.py --update-site
        # also add papers that OpenAlex has but the website's Publications page
        # (_bibliography/papers.bib) does not, turn listed preprints that have
        # been published into journal entries, and write a news item for each
    python3 bin/openalex_publications.py --report new.md
        # write a Markdown list of what is still missing from the Publications page
The GitHub workflow .github/workflows/update-publications.yml runs it daily.
"""
import html
import json
import os
import pathlib
import re
import sys
import time
import unicodedata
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
# Full journal names where OpenAlex's display name is not usable.
JOURNAL_NAME_OVERRIDES = {
    "Physical review. B./Physical review. B": "Physical Review B",
}

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "assets" / "json"
PUBLICATIONS_FILE = OUT_DIR / "publications.json"
BIB_FILE = ROOT / "_bibliography" / "papers.bib"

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
              "primary_location,locations,best_oa_location,authorships,biblio")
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
    t = re.sub(r"(?<=\w)---?(?=\w)", "\u2013", t)              # TeX "Accuracy--Cost" -> "Accuracy–Cost"
    return t


def norm(t):
    t = unicodedata.normalize("NFKD", t or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", t.lower())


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
        names = [clean_title((a.get("author") or {}).get("display_name"))
                 for a in w.get("authorships") or [] if (a.get("author") or {}).get("display_name")]
        authors = ", ".join(names)
        doi = (w.get("doi") or "").replace("https://doi.org/", "")
        journal_loc = next((loc for loc in w.get("locations") or []
                            if (loc.get("source") or {}).get("type") == "journal"), None)
        biblio = w.get("biblio") or {}
        pages = "--".join(p for p in (biblio.get("first_page"), biblio.get("last_page")) if p)
        entry = {"title": title, "year": w.get("publication_year"), "authors": authors,
                 "_date": w.get("publication_date") or "", "_arxiv": arxiv_id(w), "_names": names,
                 "_wid": wid, "_volume": biblio.get("volume") or "", "_pages": pages}
        if w.get("type") in ("article", "review", "letter") and journal_loc and not doi.lower().startswith("10.48550/"):
            pdf = (w.get("best_oa_location") or {}).get("pdf_url") or f"https://doi.org/{doi}"
            jname = journal_loc["source"].get("display_name") or ""
            articles.append(dict(entry, _journal=JOURNAL_NAME_OVERRIDES.get(jname, jname),
                                 venue=venue_name(journal_loc["source"], abbr), doi=doi,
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
        return lst
    return finish(articles), finish(preprints), skipped


def public(entries):
    return [{k: v for k, v in e.items() if not k.startswith("_")} for e in entries]


def load_bib(path):
    """DOIs, arXiv IDs and titles of the entries on the Publications page."""
    entries = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,(.*?)\n\}", path.read_text(encoding="utf-8"), re.S):
        kind, key, body = m.group(1).lower(), m.group(2), m.group(3)
        title = re.search(r"^\s*title\s*=\s*\{(.*)\},?\s*$", body, re.M)
        entries.append({
            "key": key,
            "preprint": kind in ("misc", "unpublished", "online"),
            "dois": {d.lower().rstrip(".") for d in re.findall(r"10\.\d{4,9}/[^\s,}\"']+", body)},
            "arxiv": set(re.findall(r"\b\d{4}\.\d{4,5}\b", " ".join(re.findall(r"(?:arxiv|eprint)\s*=\s*\{([^}]*)\}", body)))),
            "title": norm(title.group(1)) if title else "",
        })
    return entries


def check_site(articles, preprints, bib_path=None):
    """Papers missing from the website, and listed preprints that are now published."""
    bib = load_bib(bib_path or BIB_FILE)

    def find(e):
        doi, ax, ti = e.get("doi", "").lower(), e.get("_arxiv"), norm(e["title"])
        for b in bib:
            if doi and doi in b["dois"]:
                return b, "doi"
        for b in bib:
            if (ax and ax in b["arxiv"]) or (ti and ti == b["title"]):
                return b, "preprint"
        return None, None

    missing, published = [], []
    for e in articles:
        b, how = find(e)
        if b is None:
            missing.append(e)
        elif how == "preprint" and b["preprint"] and e.get("doi"):
            published.append((e, b["key"]))
    missing += [e for e in preprints if find(e)[0] is None]
    return missing, published


# --- Publications page and news of dobrautz.github.io ---------------------------
SELF_NAME = "Werner Dobrautz"
NEWS_DIR = ROOT / "_news"
GROUP_DIR = ROOT / "_group"
NEWS_MAX_AGE_DAYS = 90          # older papers get a Publications entry but no news item
ROLE_WORDS = {"PhDs": "our PhD student", "PostDocs": "our postdoc",
              "Student Assistants": "our student assistant", "Bachelor/Master students": "our student"}
PARTICLES = {"von", "van", "de", "der", "den", "da", "di", "del", "la", "le", "du"}
CORE_FIELDS = {"title", "author", "journal", "abbr", "volume", "pages", "year", "doi", "eprint", "url", "html", "arxiv"}
FIELD_LINE = re.compile(r"^\s*([A-Za-z_]+)\s*=\s*(\{.*\}|\d+)\s*,?\s*$")


def ascii_letters(s):
    s = unicodedata.normalize("NFKD", s or "")
    return re.sub(r"[^A-Za-z0-9 ]", "", "".join(c for c in s if not unicodedata.combining(c)))


def bib_author(name):
    """'Anatole von Lilienfeld' -> 'von Lilienfeld, Anatole'."""
    parts = name.split()
    if len(parts) < 2:
        return name
    i = len(parts) - 1
    while i > 1 and parts[i - 1].lower() in PARTICLES:
        i -= 1
    return f"{' '.join(parts[i:])}, {' '.join(parts[:i])}"


def bib_fields(e):
    tex = lambda s: re.sub(r"(?<!\\)([&%#_])", r"\\\1", s)
    f = [("title", tex(e["title"])), ("author", " and ".join(bib_author(n) for n in e["_names"]))]
    if e["type"] == "journal":
        f += [("journal", e.get("_journal") or e["venue"]), ("abbr", e["venue"]), ("volume", e["_volume"]),
              ("pages", e["_pages"]), ("year", str(e["year"])), ("doi", e["doi"]), ("arxiv", e["_arxiv"]),
              ("html", e["url"])]
    else:
        f += [("year", str(e["year"])), ("eprint", e["_arxiv"]), ("arxiv", e["_arxiv"]),
              ("url", e["url"] if e["_arxiv"] else ""), ("doi", e["doi"]), ("html", e["url"]), ("abbr", e["venue"])]
    return [(k, v) for k, v in f if v]


def format_entry(kind, key, fields):
    return f"@{kind}{{{key},\n" + ",\n".join(f"  {k} = {{{v}}}" for k, v in fields) + "\n}"


def convert_to_article(bibtext, key, e):
    """Turn the preprint entry `key` into a journal article, keeping its other fields
    (selected, project tags, ...). None if the entry is not in the expected one-field-per-line form."""
    m = re.search(r"@\w+\s*\{\s*" + re.escape(key) + r"\s*,(.*?)\n\}", bibtext, re.S)
    if not m:
        return None
    extras = []
    for line in m.group(1).split("\n"):
        if not line.strip():
            continue
        fm = FIELD_LINE.match(line)
        if not fm:
            return None
        name, value = fm.group(1), fm.group(2)
        value = value[1:-1] if value.startswith("{") else value
        if name.lower() == "arxiv" and not e["_arxiv"]:
            e = dict(e, _arxiv=value)
        if name.lower() not in CORE_FIELDS:
            extras.append((name, value))
    return bibtext[:m.start()] + format_entry("article", key, bib_fields(e) + extras) + bibtext[m.end():]


def group_roster():
    people = {}
    for f in GROUP_DIR.glob("*.md"):
        fm = f.read_text(encoding="utf-8").split("---")[1]
        get_ = lambda k: (re.search(rf"^{k}:\s*(.+)$", fm, re.M) or [None, ""])[1].strip().strip("'\"")
        name = re.sub(r"^(Dr\.|Prof\.)\s+", "", get_("title"))
        if name:
            people[name] = (get_("category"), get_("permalink"))
    return people


def find_person(name, people):
    toks = name.split()
    for pname, info in people.items():
        pt = pname.split()
        if norm(pname) == norm(name) or (len(toks) > 1 and len(pt) > 1 and norm(pt[0]) == norm(toks[0])
                                         and norm(pt[-1]) == norm(toks[-1])):
            return pname, info
    return None, (None, None)


def join_names(names):
    if len(names) > 6:
        return ", ".join(names[:5]) + f" and {len(names) - 5} others"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def news_text(e, people):
    names = e["_names"]
    is_me = lambda n: norm(n) == norm(SELF_NAME)
    lead = names[0] if names and not is_me(names[0]) else None
    lead_txt = ""
    if lead:
        pname, (cat, link) = find_person(lead, people)
        if pname and cat != "Group Leader":
            who = f"<a href='{link}'>{pname}</a>" if link else pname
            lead_txt = f"led by {ROLE_WORDS[cat] + ' ' if cat in ROLE_WORDS else ''}{who}"
        else:
            lead_txt = f"led by {lead}"
    others = [n for n in names if not is_me(n) and n != lead]
    with_txt = f"with {join_names(others)}" if others else ""
    paper = f"<a href='{e['url']}'><i>{html.escape(e['title'], quote=False)}</i></a>"
    if e["type"] == "preprint":
        return f"New preprint{' ' + lead_txt if lead_txt else ''}: {paper}" + (f", {with_txt}" if with_txt else "") + "."
    parts = [p for p in (lead_txt, with_txt) if p]
    return f"Published in {e.get('_journal') or e['venue']}: {paper}" + (", " + ", ".join(parts) if parts else "") + "."


def write_news(e, people):
    """One inline news item per new paper or newly published preprint (only recent ones)."""
    date = e["_date"] or ""
    if not re.match(r"\d{4}-\d{2}-\d{2}$", date):
        return None
    age = (time.time() - time.mktime(time.strptime(date, "%Y-%m-%d"))) / 86400
    marker = (e["doi"] if e["type"] == "journal" else (e["_arxiv"] or e["url"])).lower()
    if age > NEWS_MAX_AGE_DAYS or not marker or any(
            marker in f.read_text(encoding="utf-8").lower() for f in NEWS_DIR.glob("*.md")):
        return None
    stop = {"a", "an", "the", "of", "for", "and", "on", "in", "with", "to", "via", "by", "using"}
    words = [w for w in ascii_letters(e["title"]).lower().split() if w not in stop][:4]
    path = NEWS_DIR / f"news_{date.replace('-', '')}_{'paper' if e['type'] == 'journal' else 'preprint'}_{'_'.join(words)}.md"
    path.write_text(f"---\nlayout: post\ndate: {date}\ninline: true\nrelated_posts: false\n---\n\n"
                    f"{news_text(e, people)}\n", encoding="utf-8")
    return path


def update_site(articles, preprints):
    """Add missing papers to papers.bib, turn published preprints into articles, write news."""
    missing, published = check_site(articles, preprints)
    if not missing and not published:
        return []
    bibtext = BIB_FILE.read_text(encoding="utf-8")
    keys = set(re.findall(r"@\w+\s*\{\s*([^,\s]+)\s*,", bibtext))
    changes = []
    for e, key in published:
        new = convert_to_article(bibtext, key, e)
        if new is not None:
            bibtext = new
            changes.append(("now published", e, key))
    for e in missing:
        last = ascii_letters(bib_author(e["_names"][0]).split(",")[0]).replace(" ", "") if e["_names"] else "Anon"
        key, n = f"{last}{e['year']}", 0
        while key in keys:
            n += 1
            key = f"{last}{e['year']}{'abcdefghijklmnopqrstuvwxyz'[n - 1]}"
        keys.add(key)
        entry = format_entry("article" if e["type"] == "journal" else "misc", key, bib_fields(e) + [("bibtex_show", "true")])
        bibtext = bibtext.rstrip("\n") + "\n\n" + entry + "\n"
        changes.append(("added", e, key))
    BIB_FILE.write_text(bibtext, encoding="utf-8")
    people = group_roster()
    for what, e, key in changes:
        news = write_news(e, people)
        print(f"Publications page: {what} {key}: {e['title'][:80]}" + (f" (news: {news.name})" if news else ""))
    return changes


def report_markdown(missing, published):
    if not missing and not published:
        return ""
    cite = lambda e: f"**{e['title']}**, {e['authors']}. *{e['venue']}* ({e['year']}), {e['url']}"
    out = []
    if missing:
        out += ["### On OpenAlex but not on the Publications page", ""] + [f"- {cite(e)}" for e in missing] + [""]
    if published:
        out += ["### Listed as preprints, now published", ""] + [f"- {cite(e)} (entry `{key}`)" for e, key in published] + [""]
    out += ["The daily publication workflow could not add these to `_bibliography/papers.bib` by itself, "
            "so please add or update them by hand. It keeps this issue up to date and closes it once the "
            "Publications page lists everything."]
    return "\n".join(out) + "\n"


def main():
    dry = "--dry-run" in sys.argv
    report = sys.argv[sys.argv.index("--report") + 1] if "--report" in sys.argv else None
    articles, preprints, skipped = build()
    print(f"{len(articles)} journal articles, {len(preprints)} preprints")
    for wid, typ, title in sorted(skipped, key=lambda s: str(s[1])):
        print(f"  left out [{typ}] {title[:90]} ({wid})")
    if "--update-site" in sys.argv and not dry:
        update_site(articles, preprints)
    missing, published = check_site(articles, preprints)
    text = report_markdown(missing, published)
    print(f"Publications page: {len(missing)} missing, {len(published)} preprints now published")
    if text:
        print(text)
    if report:
        pathlib.Path(report).write_text(text, encoding="utf-8")
    if dry:
        return
    old = len(json.loads(PUBLICATIONS_FILE.read_text(encoding="utf-8"))) if PUBLICATIONS_FILE.exists() else 0
    new = len(articles) + len(preprints)
    if old and new < MIN_KEEP_FRACTION * old and os.getenv("FORCE") != "1":
        sys.exit(f"Refusing to shrink the list from {old} to {new} entries (set FORCE=1 to allow)")
    combined = sorted(articles + preprints, key=lambda e: (e["year"] or 0, e["_date"], e["title"]), reverse=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    PUBLICATIONS_FILE.write_text(json.dumps(public(combined), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {PUBLICATIONS_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
