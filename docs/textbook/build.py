"""Build the lesson pages and the textbook from one set of chapters.

  python docs/textbook/build.py          writes docs/lessons/*.html and docs/textbook/dinghy-textbook.html
  python docs/textbook/build.py --pdf    also prints the book to PDF with Chromium

Edit the files in src/, never the built pages. Each chapter starts with <!-- number | file name | title | summary -->.
"""
from __future__ import annotations

import base64
import re
import shutil
import subprocess
import sys
from pathlib import Path

from motifs import motif

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"
LESSONS = HERE.parent / "lessons"
BOOK = HERE / "dinghy-textbook.html"
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{css}</style>
</head>
<body>
<script>
{js}</script>
{body}
</body>
</html>
"""


FONTS = [("Archivo Display", 400, "archivo-880"), ("Plex", 400, "plex-400"), ("Plex", 600, "plex-600"), ("Plex Mono", 400, "plex-mono-400")]


def font_css() -> str:
    """Fonts go inside the page, so the book is one file that looks the same everywhere."""
    return "".join(f'@font-face{{font-family:"{family}";font-weight:{weight};src:url(data:font/woff2;base64,'
                   f'{base64.b64encode((SRC / "fonts" / f"{name}.woff2").read_bytes()).decode()}) format("woff2")}}\n'
                   for family, weight, name in FONTS)


TALK = """<h3>Talk it through</h3>
<p>Once lab {n} runs, ask an AI assistant to question you on chapter {n}, one question at a time. Give it this page to work from.</p>
</section>
<script>"""


def chapters() -> list[dict]:
    found = []
    for path in sorted(SRC.glob("[0-9][0-9].html")):
        head, body = path.read_text().split("-->", 1)
        number, name, title, summary = (part.strip() for part in head.removeprefix("<!--").split("|"))
        before, after = body.split("</section>\n<script>")
        body = before + TALK.format(n=number) + after
        found.append({"number": number, "name": name, "title": title, "summary": summary, "body": re.sub(r"<h2>(\d)\. (.*?)</h2>", r'<h2><span class="no">\1</span><span>\2</span></h2>', body.strip())})
    return found


def main() -> None:
    css, js = (SRC / "kit.css").read_text(), (SRC / "kit.js").read_text()
    book = chapters()
    LESSONS.mkdir(exist_ok=True)
    for c in book:
        page = PAGE.format(title=f"Lesson {c['number']}: {c['title']}", css=css, js=js, body=c["body"])
        (LESSONS / f"{c['name']}.html").write_text(page)
    contents = "".join(f'<li><span class="no">{c["number"]}</span><div><a href="#ch{c["number"]}">{c["title"]}</a><p>{c["summary"]}</p></div></li>' for c in book)
    links = "".join(f'<li><a href="#ch{c["number"]}"><span>{c["number"]}</span><span>{c["title"]}</span></a></li>' for c in book)
    side = (f"<ol>{links}</ol><ul>" + "".join(f'<li><a href="#{name.lower()}">{name}</a></li>' for name in ("Labs", "Glossary", "Measurements", "Sources")) + "</ul>")
    parts = []
    for c in book:
        # Chapter headings become h1, so sections keep their level inside each chapter.
        parts.append(f'<article id="ch{c["number"]}"><header class="opener"><p class="chno">Chapter {c["number"]}</p><h1>{c["title"]}</h1>'
                     f'{motif(c["number"])}</header>\n{c["body"]}\n</article>')
    front = (SRC / "front.html").read_text().replace("{contents}", contents)
    back, cover = (SRC / "back.html").read_text(), (SRC / "cover.html").read_text()
    body = (f'{cover}<div class="book"><nav aria-label="Contents">{side}</nav>\n'
            f'<details class="mnav"><summary>Contents</summary><div>{side}</div></details>\n'
            f'<main>{front}\n{"".join(parts)}\n{back}</main></div>\n<script>\n{(SRC / "cover.js").read_text()}</script>')
    BOOK.write_text(PAGE.format(title="How a sleeping computer wakes up", css=font_css() + css + (SRC / "book.css").read_text(),
                                js=js, body=body))
    ids = re.findall(r'\sid="([^"]+)"', BOOK.read_text())
    repeated = {i for i in ids if ids.count(i) > 1}
    if repeated:
        raise SystemExit(f"repeated ids: {sorted(repeated)}")
    print(f"{len(book)} lessons and {BOOK.name}, {BOOK.stat().st_size // 1024} KiB")
    if "--pdf" in sys.argv:
        browser = shutil.which("chromium") or shutil.which("google-chrome")
        if not browser:
            raise SystemExit("printing the PDF needs Chromium")
        subprocess.run([browser, "--headless", "--no-pdf-header-footer", "--virtual-time-budget=5000",
                        f"--print-to-pdf={BOOK.with_suffix('.pdf')}", BOOK.as_uri()], check=True, capture_output=True, timeout=90)
        print(BOOK.with_suffix(".pdf").name)


if __name__ == "__main__":
    main()
