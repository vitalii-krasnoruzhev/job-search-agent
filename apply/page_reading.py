"""Reading the current page and its form."""
from pathlib import Path
from urllib.parse import urlparse

from apply.constants import (
    APPLY_FIELD_TIMEOUT_MS,
    APPLY_RENDER_TIMEOUT_MS,
    POST_CLICK_SNIPPET_MAX_CHARS,
)
from core.text import safe_text


def _get_page_text(page):
    try:
        text = safe_text(page.locator("body").inner_text(timeout=APPLY_FIELD_TIMEOUT_MS))
    except Exception:
        text = ""
    return text[:4000]


def _get_body_snippet(page, max_chars=POST_CLICK_SNIPPET_MAX_CHARS):
    text = _get_page_text(page)
    if not text:
        return ""
    return text[:max_chars]


def _extract_domain(url):
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return ""


def _is_stepstone_domain(domain):
    return "stepstone" in (domain or "").lower()


def _find_form_container(page):
    selectors = [
        "form",
        "[data-testid*='apply']",
        "[data-testid*='application']",
        "[class*='apply']",
        "[class*='application']",
        "[class*='bewerbung']",
        "main",
    ]
    best_locator = None
    best_selector = ""
    best_count = 0
    for selector in selectors:
        try:
            locator = page.locator(selector)
            count = locator.count()
        except Exception:
            continue
        for index in range(min(count, 3)):
            candidate = locator.nth(index)
            try:
                field_count = candidate.locator("input, select, textarea").count()
            except Exception:
                field_count = 0
            if field_count > best_count:
                best_count = field_count
                best_locator = candidate
                best_selector = selector
    if best_count >= 3:
        return best_locator, best_selector
    return None, ""


def _extract_form_fields(page, container=None):
    script = """
    (root) => {
      const scope = root || document;
      const fields = [];
      const elements = scope.querySelectorAll('input, select, textarea, button');
      elements.forEach(el => {
        const tag = el.tagName.toLowerCase();
        const type = (el.getAttribute('type') || '').toLowerCase();
        const name = el.getAttribute('name') || '';
        const id = el.getAttribute('id') || '';
        const placeholder = el.getAttribute('placeholder') || '';
        const required = el.hasAttribute('required');
        const accept = el.getAttribute('accept') || '';
        const autocomplete = el.getAttribute('autocomplete') || '';
        const ariaLabel = el.getAttribute('aria-label') || '';
        let label = '';
        if (id) {
          const labelEl = scope.querySelector(`label[for="${id}"]`);
          if (labelEl) label = labelEl.innerText || '';
        }
        if (!label && el.closest('label')) {
          label = el.closest('label').innerText || '';
        }
        fields.push({
          tag, type, name, id, placeholder, required, accept, autocomplete, label, ariaLabel
        });
      });
      return fields;
    }
    """
    try:
        if container is not None:
            return container.evaluate(script)
        return page.evaluate(script)
    except Exception:
        return []


def _count_meaningful_fields(fields):
    count = 0
    for field in fields:
        tag = field.get("tag")
        if tag not in {"input", "select", "textarea"}:
            continue
        if field.get("type") == "hidden":
            continue
        if any(
            field.get(key)
            for key in ["label", "placeholder", "name", "id", "ariaLabel"]
        ):
            count += 1
    return count


def _validate_transition(page, original_url):
    page_changed = page.url != original_url
    apply_context = False
    if page_changed:
        apply_context = True
    else:
        try:
            if page.locator("text=/Schritt\\s*\\d+/i").count() > 0:
                apply_context = True
        except Exception:
            apply_context = False
    return page_changed, apply_context


def _wait_for_apply_render(page, timeout_ms=APPLY_RENDER_TIMEOUT_MS):
    waited = 0
    while waited < timeout_ms:
        try:
            fields = page.locator("input, select, textarea")
            if fields.count() >= 3:
                return
        except Exception:
            pass
        try:
            if page.locator("[data-testid*='loading'], [class*='loading'], [class*='spinner']").count() == 0:
                if page.locator("input, select, textarea").count() > 0:
                    return
        except Exception:
            pass
        try:
            if page.locator("text=/Schritt\\s*\\d+/i").count() > 0:
                return
        except Exception:
            pass
        page.wait_for_timeout(500)
        waited += 500


def _resolve_file_path(path_value):
    if not path_value:
        return ""
    raw_path = Path(path_value)
    if not raw_path.is_absolute():
        raw_path = Path(__file__).resolve().parents[1] / raw_path
    return str(raw_path) if raw_path.exists() else ""


def _resolve_project_path(path_value):
    if not path_value:
        return ""
    path = Path(path_value).expanduser()
    if not path.is_absolute():
        path = (Path(__file__).resolve().parents[1] / path).resolve()
    return str(path)
