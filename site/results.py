"""Results pages: render the final report and the per-analysis reports as HTML.

`/results/` shows course/report.md; `/results/<name>/` shows analysis/out/<name>/report.md;
`/results/<name>/<file>` serves that analysis's figures (PNG) and tables (CSV).
Markdown is the subset the reports use: ATX headings, paragraphs, bullet and numbered
lists (nested by indentation), pipe tables, fenced code, block quotes, rules, images,
links, **bold**, *italic*, `code`. Everything is HTML-escaped first.
"""
import html
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "analysis" / "out"
REPORT = ROOT / "course" / "report.md"
SERVABLE = {".png": "image/png", ".csv": "text/csv; charset=utf-8", ".md": "text/markdown; charset=utf-8",
            ".txt": "text/plain; charset=utf-8", ".json": "application/json"}
NAME_RX = re.compile(r"^[a-z0-9_]+$")
FILE_RX = re.compile(r"^[A-Za-z0-9_.\-]+$")

h = html.escape


def analyses():
    """Analysis directories that have a report, in a stable order."""
    return sorted(p.name for p in OUT.iterdir() if (p / "report.md").is_file())


# ---------------------------------------------------------------- markdown ---
_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)(?:\{[^}]*\})?")  # {width=…} is for pandoc
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_EMPHASIS = [
    (re.compile(r"\*\*([^*]+)\*\*"), r"<b>\1</b>"),
    (re.compile(r"(?<![\w*])\*([^*\s][^*]*?)\*(?![\w*])"), r"<i>\1</i>"),
    (re.compile(r"(?<![\w/])_([^_\s][^_]*?)_(?![\w])"), r"<i>\1</i>"),
]


def _url(u, base):
    """Rewrite a relative link from a report to its URL on this site."""
    if re.match(r"^[a-z]+:", u) or u.startswith(("/", "#")):
        return u
    if u.startswith("../analysis/out/"):
        return "/results/" + u[len("../analysis/out/"):]
    if u.startswith("../") and base.startswith("/results/"):
        return "/results/" + u[3:]
    return base + u


def inline(text, base):
    # Code spans first, protected from the other rules.
    codes = []

    def keep(m):
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    s = re.sub(r"`([^`]+)`", keep, h(text, quote=False))
    # Text is already escaped (quote=False), so only quotes still need escaping inside attributes.
    s = _IMG.sub(lambda m: f'<img src="{_url(m.group(2), base).replace(chr(34), "&quot;")}" '
                           f'alt="{m.group(1).replace(chr(34), "&quot;")}" loading="lazy">', s)
    s = _LINK.sub(lambda m: f'<a href="{_url(m.group(2), base).replace(chr(34), "&quot;")}">{m.group(1)}</a>', s)
    for rx, repl in _EMPHASIS:
        s = rx.sub(repl, s)
    return re.sub(r"\x00(\d+)\x00", lambda m: f"<code>{codes[int(m.group(1))]}</code>", s)


def _cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


def render(md, base):
    lines = md.splitlines()
    out, i = [], 0
    para = []

    def flush():
        if para:
            out.append(f"<p>{inline(' '.join(para), base)}</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s:
            flush()
            i += 1
        elif s.startswith("```"):
            flush()
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            out.append("<pre><code>" + h("\n".join(lines[i + 1:j])) + "</code></pre>")
            i = j + 1
        elif m := re.match(r"^(#{1,6})\s+(.*)$", s):
            flush()
            n = len(m.group(1))
            text = m.group(2)
            slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
            out.append(f'<h{n} id="{slug}">{inline(text, base)}</h{n}>')
            i += 1
        elif re.match(r"^(-{3,}|\*{3,})$", s):
            flush()
            out.append("<hr>")
            i += 1
        elif s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|?\s*:?-{2,}", lines[i + 1].strip()):
            flush()
            head = _cells(s)
            aligns = ["num" if c.strip().endswith(":") else "" for c in _cells(lines[i + 1])]
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(_cells(lines[j]))
                j += 1

            def cell(tag, k, v):
                cls = f' class="{aligns[k]}"' if k < len(aligns) and aligns[k] else ""
                return f"<{tag}{cls}>{inline(v, base)}</{tag}>"

            out.append('<div class="tablewrap"><table class="report"><thead><tr>'
                       + "".join(cell("th", k, v) for k, v in enumerate(head)) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(cell("td", k, v) for k, v in enumerate(r)) + "</tr>" for r in rows)
                       + "</tbody></table></div>")
            i = j
        elif s.startswith(">"):
            flush()
            j = i
            quote = []
            while j < len(lines) and lines[j].strip().startswith(">"):
                quote.append(lines[j].strip()[1:].lstrip())
                j += 1
            out.append(f"<blockquote>{render(chr(10).join(quote), base)}</blockquote>")
            i = j
        elif re.match(r"^\s*([-*+]|\d+[.)])\s+", line) and (
                not para or re.match(r"^\s*([-*+]|1[.)])\s+", line)):  # "2014. They…" mid-paragraph is text
            flush()
            j, block = i, []
            while j < len(lines) and lines[j].strip() and (
                    re.match(r"^\s*([-*+]|\d+[.)])\s+", lines[j]) or lines[j].startswith((" ", "\t"))):
                block.append(lines[j])
                j += 1
            out.append(_list(block, base))
            i = j
        else:
            para.append(s)
            i += 1
    flush()
    return "\n".join(out)


def _list(block, base):
    """Render a (possibly nested) list block; nesting follows indentation."""
    html_, stack = [], []  # stack of (indent, tag)
    item_open = []
    for line in block:
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if not m:  # continuation line of the current item
            html_.append(" " + inline(line.strip(), base))
            continue
        ind = len(m.group(1).expandtabs(4))
        tag = "ol" if m.group(2)[0].isdigit() else "ul"
        while stack and ind < stack[-1][0]:
            html_.append("</li>" if item_open.pop() else "")
            html_.append(f"</{stack.pop()[1]}>")
        if not stack or ind > stack[-1][0]:
            stack.append((ind, tag))
            item_open.append(False)
            html_.append(f"<{tag}>")
        if item_open[-1]:
            html_.append("</li>")
        html_.append("<li>" + inline(m.group(3), base))
        item_open[-1] = True
    while stack:
        html_.append("</li>" if item_open.pop() else "")
        html_.append(f"</{stack.pop()[1]}>")
    return "".join(html_)


# ------------------------------------------------------------------ routes ---
def nav(current):
    links = [f'<a href="/results/"{" class=on" if current == "" else ""}>Final report</a>']
    for n in analyses():
        cls = " class=on" if n == current else ""
        links.append(f'<a href="/results/{n}/"{cls}>{h(n.replace("_", " "))}</a>')
    links.append('<a href="/results/integrity/"' + (" class=on" if current == "integrity" else "") + ">integrity audit</a>")
    return '<nav class="results">' + " · ".join(links) + "</nav>"


def report_page(name):
    """Return (title, body html) for a report, or None if it does not exist."""
    if name == "":
        path, base = REPORT, "/results/"
    elif name == "integrity":
        path, base = OUT / "integrity.md", "/results/"
    elif NAME_RX.match(name) and (OUT / name / "report.md").is_file():
        path, base = OUT / name / "report.md", f"/results/{name}/"
    else:
        return None
    if not path.is_file():
        return None
    md = path.read_text(encoding="utf-8")
    head = ""
    if md.startswith("---\n"):  # YAML front matter of the final report (pandoc metadata)
        end = md.index("\n---\n", 4)
        meta = dict(re.findall(r'^(\w+):\s*"?(.*?)"?\s*$', md[4:end], re.M))
        md = md[end + 5:]
        pdf = ' · <a href="/results/report.pdf">PDF</a>' if (REPORT.with_suffix(".pdf")).is_file() else ""
        head = (f"<h1>{h(meta.get('title', ''))}</h1><p class=\"dim\">{h(meta.get('subtitle', ''))} · "
                f"{h(meta.get('author', ''))} · {h(meta.get('date', ''))}{pdf}</p>")
        title = meta.get("title", name)
    else:
        m = re.search(r"^#\s+(.*)$", md, re.M)
        title = m.group(1) if m else name
    return title, nav(name) + '<article class="report">' + head + render(md, base) + "</article>"


def report_pdf():
    p = REPORT.with_suffix(".pdf")
    return (p.read_bytes(), "application/pdf") if p.is_file() else None


def asset(name, fname):
    """Return (bytes, content type) for /results/<name>/<fname>, or None."""
    if not (NAME_RX.match(name) and FILE_RX.match(fname)):
        return None
    p = (OUT / name / fname).resolve()
    if OUT not in p.parents or not p.is_file() or p.suffix not in SERVABLE:
        return None
    return p.read_bytes(), SERVABLE[p.suffix]
