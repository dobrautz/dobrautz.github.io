# dobrautz.github.io

Source of [dobrautz.github.io](https://dobrautz.github.io/), the homepage of Werner Dobrautz and the AI 4 Quantum group at CASUS/HZDR and ScaDS.AI. Built with [Jekyll](https://jekyllrb.com/) and the [al-folio](https://github.com/alshedivat/al-folio) theme.

## Where the content lives

| Page | Source |
|---|---|
| Home | `_pages/about.md`; featured papers are the entries with `selected={true}` in `_bibliography/papers.bib` |
| Group | `_group/` (one file per person; `category` sets the section) |
| Jobs | `_jobs/` |
| Teaching | `_pages/teaching.md` and the [Boltzmann Machine Teaching Hub](boltzmann/) (plain HTML/JS) |
| Research | `_projects/` |
| Publications | `_bibliography/papers.bib` |
| Talks | `_data/talks.yml` (also shown on the CV page) |
| CV | `_data/cv.yml` and `assets/pdf/cv_werner_dobrautz.pdf` |
| News | `_news/` |

## Preview locally

```sh
brew install ruby@3.3 imagemagick   # once
bin/serve-local                     # http://localhost:4000, reloads on save
```

## Publishing

Every push to `master` builds the site and publishes it to the `gh-pages` branch (`.github/workflows/deploy.yml`).

## Automatic updates

- **Publication lists for the CASUS website.** `.github/workflows/update-publications.yml` runs `bin/openalex_publications.py` daily. It writes the journal articles and unpublished preprints that [OpenAlex](https://openalex.org/) links to the ORCID [0000-0001-6479-1874](https://orcid.org/0000-0001-6479-1874) to
  [`assets/json/publications.json`](https://raw.githubusercontent.com/dobrautz/dobrautz.github.io/master/assets/json/publications.json), one list in which `"type": "preprint"` marks the preprints.
  The same workflow adds new papers to the Publications page, turns preprints into journal entries once they are published, and writes a short news item for each recent one. Anything it cannot add by itself is listed in an issue.
- **Monthly reminder.** `.github/workflows/monthly-website-check.yml` opens an issue on the first of each month as a reminder to bring the site up to date.

## License

The al-folio theme is MIT licensed (see `LICENSE`).
