"""Whitelist HTML sanitizer for archived SMF post bodies (stdlib html.parser).

The output is rebuilt from parser events, so only tags and attributes listed
here can appear, every text node and attribute value is re-escaped, and the
open-tag stack is balanced so a malformed post cannot break the page layout.

- script/style/iframe/object/embed/... are removed with their content
  (iframe/object/embed leave a link placeholder to the media URL).
- on* handlers, target, id, and any attribute not whitelisted are dropped.
- href/src must be http(s)/mailto/ftp or relative; javascript:/data: etc. are dropped.
- style keeps only typographic properties without url()/expression().
- <img> becomes a text link placeholder unless show_images=True.
- Links back to forum.blockland.us are rewritten to the local archive routes.
"""
import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

ALLOWED = {
    "a", "abbr", "b", "blockquote", "br", "center", "code", "del", "div", "em",
    "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "li",
    "ol", "p", "pre", "s", "small", "span", "strike", "strong", "sub", "sup",
    "table", "tbody", "td", "th", "thead", "tr", "tt", "u", "ul", "big",
}
VOID = {"br", "hr", "img"}
# Removed together with everything inside them.
DROP_CONTENT = {
    "script", "style", "iframe", "object", "noscript", "template", "frame",
    "frameset", "svg", "math", "applet", "head", "title", "textarea", "select",
}
MEDIA = {"iframe", "object", "embed", "frame"}
STYLE_PROPS = {
    "color", "background-color", "font-size", "font-family", "font-weight",
    "font-style", "text-decoration", "text-align", "margin-left", "white-space",
}
STYLE_VALUE = re.compile(r"^[#\w\s.,%'\"()+-]{1,80}$")
STYLE_BAD = re.compile(r"url|expression|image|var\(|\\|@", re.I)
CLASS_OK = re.compile(r"^[\w -]{1,100}$")
SAFE_SCHEMES = {"http", "https", "mailto", "ftp"}
CONTROL = re.compile(r"[\x00-\x20\x7f]+")

FORUM_URL = re.compile(
    r"^(?:https?:)?//(?:www\.)?(?:forum\.)?blockland\.us(?:/smf)?/(?:index\.php)?\?(.*)$", re.I
)


def local_href(url):
    """Map a forum.blockland.us URL to its archive route, or None."""
    m = FORUM_URL.match(url)
    if not m:
        return None
    q = m.group(1)
    if mm := re.search(r"topic=(\d+)\.msg(\d+)", q):
        return f"/msg/{mm.group(2)}"
    if mm := re.search(r"(?:^|[;&])msg=(\d+)", q):
        return f"/msg/{mm.group(1)}"
    if mm := re.search(r"topic=(\d+)(?:\.(\d+))?", q):
        off = int(mm.group(2) or 0)
        return f"/topic/{mm.group(1)}" + (f"?page={off // 15 + 1}" if off >= 15 else "")
    if mm := re.search(r"action=profile;u=(\d+)", q):
        return f"/member/{mm.group(1)}"
    if mm := re.search(r"board=(\d+)", q):
        return f"/board/{mm.group(1)}"
    return None


def safe_url(url):
    if not url:
        return None
    url = url.strip()
    probe = CONTROL.sub("", url).lower()
    if ":" in probe.split("/", 1)[0]:
        scheme = probe.split(":", 1)[0]
        if scheme not in SAFE_SCHEMES:
            return None
    return url


def url_label(url, limit=60):
    try:
        p = urlsplit(url)
        label = (p.netloc + p.path) or url
    except ValueError:
        label = url
    return label if len(label) <= limit else label[: limit - 1] + "…"


def clean_style(value):
    out = []
    for decl in value.split(";"):
        if ":" not in decl:
            continue
        prop, val = (x.strip() for x in decl.split(":", 1))
        prop = prop.lower()
        if prop in STYLE_PROPS and STYLE_VALUE.match(val) and not STYLE_BAD.search(val):
            out.append(f"{prop}: {val}")
    return "; ".join(out)


def esc(s):
    return html.escape(s, quote=True)


class _Sanitizer(HTMLParser):
    def __init__(self, show_images):
        super().__init__(convert_charrefs=True)
        self.show_images = show_images
        self.out = []
        self.stack = []
        self.drop = []  # stack of tag names whose content is being suppressed

    # -- helpers -------------------------------------------------------------
    def _attrs(self, tag, attrs):
        a = {}
        for k, v in attrs:
            k = k.lower()
            v = v or ""
            if k.startswith("on"):
                continue
            if k == "class" and CLASS_OK.match(v):
                a["class"] = v
            elif k == "style":
                s = clean_style(v)
                if s:
                    a["style"] = s
            elif k == "title" or (k == "alt" and tag == "img"):
                a[k] = v[:300]
            elif k == "align" and v.lower() in ("left", "right", "center", "justify"):
                a["align"] = v.lower()
            elif k in ("colspan", "rowspan") and tag in ("td", "th") and v.isdigit():
                a[k] = v
            elif k in ("width", "height") and tag == "img" and v.isdigit() and int(v) <= 4000:
                a[k] = v
            elif k == "color" and tag == "font" and re.match(r"^#?\w{1,20}$", v):
                a["color"] = v
            elif k == "href" and tag == "a":
                a["href"] = v
            elif k == "src":
                a["src"] = v
            elif k == "data" and tag == "object":
                a["src"] = v
        return a

    def _emit_open(self, tag, a):
        parts = [tag] + [f'{k}="{esc(v)}"' for k, v in a.items()]
        self.out.append("<" + " ".join(parts) + ">")

    def _media_placeholder(self, tag, a):
        url = safe_url(a.get("src"))
        if url and url.lower().startswith(("http:", "https:", "//")):
            self.out.append(
                f'<a class="media-ph" href="{esc(url)}" rel="nofollow noopener noreferrer">'
                f"[embedded {esc(tag)}: {esc(url_label(url))}]</a>"
            )

    def _img(self, a):
        url = safe_url(a.get("src"))
        alt = a.get("alt", "")
        is_smiley = "smiley" in a.get("class", "")
        if not url:
            if alt:
                self.out.append(f'<span class="img-alt">{esc(alt)}</span>')
            return
        if self.show_images:
            attrs = {"src": url, "alt": alt, "loading": "lazy", "referrerpolicy": "no-referrer"}
            for k in ("width", "height", "title", "class"):
                if k in a:
                    attrs[k] = a[k]
            self._emit_open("img", attrs)
        elif is_smiley:
            self.out.append(f'<span class="smiley" title="smiley (image not loaded)">{esc(alt or ":)")}</span>')
        else:
            self.out.append(
                f'<a class="img-ph" href="{esc(url)}" rel="nofollow noopener noreferrer" '
                f'title="remote image, not loaded">[image: {esc(url_label(url))}]</a>'
            )

    # -- parser events -------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.drop:
            if tag in DROP_CONTENT:
                self.drop.append(tag)
            return
        if tag in DROP_CONTENT or tag in MEDIA:
            a = self._attrs(tag, attrs)
            if tag in MEDIA:
                self._media_placeholder(tag, a)
            if tag in DROP_CONTENT:
                self.drop.append(tag)
            return
        if tag not in ALLOWED:
            return
        a = self._attrs(tag, attrs)
        if tag == "img":
            self._img(a)
            return
        if tag == "a":
            if "codeoperation" in a.get("class", ""):
                self.drop.append("a")  # SMF's javascript "[Select]" link
                return
            href = safe_url(a.pop("href", None))
            a.pop("src", None)
            if href:
                loc = local_href(href)
                if loc:
                    a = {"href": loc, **{k: v for k, v in a.items() if k != "href"}}
                else:
                    a = {"href": href, **a, "rel": "nofollow noopener noreferrer"}
        else:
            a.pop("href", None)
            a.pop("src", None)
        self._emit_open(tag, a)
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        tag = tag.lower()
        if tag not in VOID and self.stack and self.stack[-1] == tag and not self.drop:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.drop:
            if tag == self.drop[-1]:
                self.drop.pop()
            return
        if tag in VOID or tag not in self.stack:
            return
        while self.stack:
            t = self.stack.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.drop:
            self.out.append(html.escape(data, quote=False))

    def result(self):
        self.close()
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out)


def sanitize(body_html, show_images=False):
    if not body_html:
        return ""
    p = _Sanitizer(show_images)
    p.feed(body_html)
    return p.result()
