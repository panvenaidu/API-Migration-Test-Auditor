# The website

Live at [api-migration-test-auditor.vercel.app](https://api-migration-test-auditor.vercel.app/).

    uv run python website/build.py --out site

| File | What it is |
|---|---|
| `pages/` | Our own texts. `{{places}}` are filled from saved records |
| `shell.html` | The frame around every page |
| `site.css` | The whole look, also of the reports |
| `fonts/` | Archivo and Martian Mono, both under the SIL Open Font License |
| `poster.jpg` | The still picture of the video, also the preview of a shared link: the frame at 62 seconds |
| `build.py` | Joins them, makes one report for each saved audit, `robots.txt` and `sitemap.xml` |
| `vercel.json` | The security headers that the host sends. It is not part of the built pages |

The site runs no scripts and loads nothing from other sites. The steps on the first page work with CSS alone.

## Link to the source code

The default build leaves out repository links. Once the repository is public, include the GitHub
links and installation commands with `uv run python website/build.py --public-code --out site`.
The builder reads the repository URL from `pyproject.toml`.

## Put it online

A new upload replaces all files of the site.

1. Make an empty folder, here called `upload`, and build into it:

       uv run python website/build.py --public-code --out upload/public
       cp website/vercel.json upload/

2. Add the two demo files to `upload/public`. They are not in this repository, because the video has 17 MB. The [demo site](https://api-migration-test-auditor-demo.vercel.app/) has them.

   | File | sha1 |
   |---|---|
   | `demo.mp4` | `6d2056d97a1e7b93ec7a4b6994207ae6a998a261` |
   | `demo.vtt` | `d38b2a1b1d8f8fe91b259165dfe7ef5832e9a027` |

3. Upload the folder `upload`, built on your own computer from the reviewed commit, to the Vercel project `api-migration-test-auditor`, as production.
4. Check the live site:
   - every file is the same as in `upload/public`;
   - an address that does not exist, such as `/nothing.html`, answers 404 with the site's own page;
   - the first page sends `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`.
