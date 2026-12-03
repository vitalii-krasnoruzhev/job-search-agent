"""Checks that decide whether a filled form is really ready for a person."""

_MISSING_SCRIPT = r"""
() => {
  const missing = [];
  const visible = el => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
  };
  const label = el => {
    const own = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    const group = el.closest('fieldset');
    const text = own ? own.textContent : (group && group.querySelector('legend') ? group.querySelector('legend').textContent : '');
    return (text || el.getAttribute('aria-label') || el.name || el.id || el.type || el.tagName).trim().slice(0, 80);
  };
  const marked = el => el.required || el.getAttribute('aria-required') === 'true' || /\*/.test(label(el));
  const stepOpen = el => {
    let node = el.parentElement;
    while (node) {
      if (getComputedStyle(node).display === 'none') return false;
      node = node.parentElement;
    }
    return true;
  };
  const groups = new Set();
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search'].includes(type) || el.disabled) continue;
    if (type === 'radio') {
      const key = el.name || label(el);
      if (groups.has(key) || !stepOpen(el)) continue;
      groups.add(key);
      const all = [...document.querySelectorAll('input[type=radio]')].filter(r => (r.name || label(r)) === key);
      if (!all.some(r => r.checked)) missing.push(label(el));
      continue;
    }
    if (type === 'file') {
      if (stepOpen(el) && marked(el) && !el.files.length) missing.push(label(el));
      continue;
    }
    if (type === 'checkbox') {
      if (stepOpen(el) && marked(el) && !el.checked) missing.push(label(el));
      continue;
    }
    if (!visible(el)) continue;
    const empty = !String(el.value || '').trim();
    if (empty && marked(el)) missing.push(label(el));
    else if (el.getAttribute('aria-invalid') === 'true') missing.push(label(el));
  }
  for (const el of document.querySelectorAll('[role=combobox], [role=radiogroup], [role=checkbox], [role=listbox]')) {
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) || !visible(el)) continue;
    const role = el.getAttribute('role');
    if (role === 'radiogroup') {
      if (!el.querySelector('[aria-checked=true], input:checked')) missing.push(label(el));
    } else if (el.getAttribute('aria-required') === 'true') {
      const filled = role === 'checkbox' ? el.getAttribute('aria-checked') === 'true'
        : !!(el.getAttribute('aria-valuetext') || el.querySelector('[aria-selected=true]'));
      if (!filled) missing.push(label(el));
    }
  }
  return [...new Set(missing)];
}
"""


def missing_required_fields(page):
    """Labels of unanswered required fields. Failure to read counts as a problem."""
    try:
        return list(page.evaluate(_MISSING_SCRIPT))
    except Exception:
        return ["form_could_not_be_checked"]


def file_is_attached(locator, path_value):
    name = str(path_value).replace("\\", "/").rsplit("/", 1)[-1]
    try:
        return name in locator.evaluate("el => [...(el.files || [])].map(f => f.name)")
    except Exception:
        return False


def presubmit_problems(page, cv_status, cover_status):
    problems = []
    if cv_status not in {"already_attached", "uploaded"}:
        problems.append(f"cv:{cv_status or 'unknown'}")
    if cover_status not in {"uploaded", "replaced"}:
        problems.append(f"cover_letter:{cover_status or 'unknown'}")
    problems.extend(f"required:{name}" for name in missing_required_fields(page))
    return problems
