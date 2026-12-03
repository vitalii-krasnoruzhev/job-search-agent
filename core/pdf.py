"""The CV and the letters as PDF. Text stays selectable, so it can be read by software."""
import base64
import html
import mimetypes
import os
from pathlib import Path

CV_WORDS = {
    "de": {"profile": "Profil", "experience": "Berufserfahrung", "projects": "Projekte", "education": "Ausbildung",
           "skills": "Kenntnisse", "languages": "Sprachen", "other": "Weiteres"},
}
_PAGE = "@page { size: A4; margin: %s; } * { box-sizing: border-box; } body { margin: 0; color: #1b1f24; font: %s Helvetica, Arial, sans-serif; } a { color: inherit; text-decoration: none; }"
_CV_STYLE = _PAGE % ("14mm 17mm 13mm", "9.8pt/1.38") + """
header { display: flex; gap: 8mm; align-items: center; border-bottom: 1.6pt solid #1f4e79; padding-bottom: 4mm; }
header .text { flex: 1; } header img { width: 27mm; height: 34mm; object-fit: cover; object-position: 50% 18%; border-radius: 1.5mm; }
h1 { margin: 0; font-size: 21pt; color: #1f4e79; } .headline { font-size: 11.5pt; margin: 1mm 0 2mm; } .contact { color: #444; font-size: 9.2pt; }
h2 { margin: 4.6mm 0 1.8mm; font-size: 11.2pt; color: #1f4e79; border-bottom: .5pt solid #c5d0db; padding-bottom: .8mm; break-after: avoid; }
p { margin: 0; } .row { display: flex; gap: 5mm; margin-bottom: 2.2mm; break-inside: avoid; } .when { width: 31mm; flex: none; color: #444; }
.what { flex: 1; } .title { font-weight: bold; } .place { color: #444; } ul { margin: .5mm 0 0; padding-left: 4mm; } li { margin: 0; }
.end { margin-top: 5mm; display: flex; gap: 6mm; align-items: flex-end; } .end img { height: 13mm; }
"""
_LETTER_STYLE = _PAGE % ("20mm 24mm 16mm 25mm", "10.6pt/1.5") + """
.sender { text-align: right; line-height: 1.35; color: #333; } .sender b { font-size: 13pt; color: #1f4e79; }
.to { margin-top: 12mm; line-height: 1.35; } .date { text-align: right; margin-top: 8mm; } h1 { font-size: 11.6pt; margin: 7mm 0 6mm; }
p { margin: 0 0 3.4mm; } .end { margin-top: 5mm; break-inside: avoid; } .end img { height: 15mm; display: block; }
"""


def _e(value):
    return html.escape(str(value or ""))


def _image(path):
    path = Path(path) if path else None
    if not path or not path.is_file():
        return ""
    kind = mimetypes.guess_type(path.name)[0] or "image/png"
    return f'<img alt="" src="data:{kind};base64,{base64.b64encode(path.read_bytes()).decode()}">'


def _document(title, style, body, language="de"):
    return f'<!doctype html><html lang="{language}"><head><meta charset="utf-8"><title>{_e(title)}</title><style>{style}</style></head><body>{body}</body></html>'


def _row(when, title, place="", points=(), link=""):
    shown = f'<a href="{_e(link)}">{_e(link.removeprefix("https://"))}</a>' if link else ""
    items = "".join(f"<li>{_e(point)}</li>" for point in points)
    return (
        f'<div class="row"><div class="when">{_e(when)}</div><div class="what"><span class="title">{_e(title)}</span>'
        + (f' <span class="place">{_e(place)}</span>' if place else "") + (f"<br>{shown}" if shown else "")
        + (f"<ul>{items}</ul>" if items else "") + "</div></div>"
    )


def cv_html(person, cv, projects, date_text, photo="", signature="", links=()):
    """`links` are the addresses that really open for everybody; others are not printed."""
    words = CV_WORDS["de"]
    contact = " · ".join(_e(person[k]) for k in ("street", "city") if person.get(k))
    second = " · ".join(_e(person[k]) for k in ("phone", "email") if person.get(k))
    if person.get("github") in links:
        second += f' · <a href="{_e(person["github"])}">{_e(person["github"].removeprefix("https://"))}</a>'
    parts = [
        f'<header><div class="text"><h1>{_e(person["name"])}</h1><div class="headline">{_e(cv["headline"])}</div>'
        f'<div class="contact">{contact}<br>{second}</div></div>{_image(photo)}</header>',
        f'<h2>{words["profile"]}</h2><p>{_e(cv["profile"])}</p>',
    ]
    chosen = [projects[name] for name in cv["projects"]]
    sections = {
        "experience": "".join(_row(i["when"], i["title"], i.get("place", ""), i.get("points", ())) for i in cv["experience"]),
        "projects": "".join(
            _row(p["name"], p["title"], p.get("stack", ""), p.get("points", ()), p["url"] if p.get("url") in links else "")
            for p in chosen
        ),
        "skills": "".join(_row(group, value) .replace('class="title"', 'class="value"') for group, value in cv["skills"]),
        "education": "".join(_row(i["when"], i["title"], i.get("place", ""), i.get("points", ())) for i in cv["education"]),
        "languages": f"<p>{_e(cv['languages'])}</p>",
        "other": f"<p>{_e(cv['other'])}</p>" if cv.get("other") else "",
    }
    for name in cv.get("order", ("experience", "projects", "skills", "education", "languages", "other")):
        if sections[name]:
            parts.append(f"<h2>{words[name]}</h2>{sections[name]}")
    parts.append(f'<div class="end"><span>{_e(date_text)}</span>{_image(signature)}</div>')
    return _document(f"Lebenslauf {person['name']}", _CV_STYLE, "".join(parts))


def letter_html(person, company, subject, date_text, greeting, paragraphs, closing, signature="", language="de"):
    body = (
        f'<div class="sender"><b>{_e(person["name"])}</b><br>{_e(person["street"])}<br>{_e(person["city"])}<br>'
        f'{_e(person["phone"])}<br>{_e(person["email"])}</div><div class="to">{_e(company)}</div>'
        f'<div class="date">{_e(date_text)}</div><h1>{_e(subject)}</h1><p>{_e(greeting)}</p>'
        + "".join(f"<p>{_e(p)}</p>" for p in paragraphs)
        + f'<div class="end">{_e(closing)}{_image(signature)}{_e(person["name"])}</div>'
    )
    return _document(subject, _LETTER_STYLE, body, language)


_SCREEN = "@media screen { html { background: #fff; } body { padding: 14mm 17mm; } }"


class PdfPrinter:
    """Prints without network: the pages hold everything they need."""

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch()
            self._context = self._browser.new_context(offline=True, java_script_enabled=False, device_scale_factor=2)
        except Exception:
            self._playwright.stop()
            raise
        return self

    def __exit__(self, *args):
        self._browser.close()
        self._playwright.stop()

    def save(self, document, path, preview=False):
        """`preview` also writes a PNG beside the PDF: editors that cannot show a PDF show the picture."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        page = self._context.new_page()
        try:
            page.set_content(document)
            data = page.pdf(prefer_css_page_size=True, print_background=True)
            if preview:
                page.set_viewport_size({"width": 794, "height": 1123})  # A4 at 96 dpi
                page.set_content(document.replace("</style>", _SCREEN + "</style>", 1))
                picture = page.screenshot(full_page=True)
        finally:
            page.close()
        written = [(path, data)] + ([(path.with_suffix(".png"), picture)] if preview else [])
        for target, content in written:
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_bytes(content)
            os.replace(temporary, target)
        return path
