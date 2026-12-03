"""Local review queue: every ready letter with its vacancy and judgement. Works only on this computer.

  python scripts/review_queue.py           real history
  python scripts/review_queue.py --test    test history
  python scripts/review_queue.py stats     how often letters were approved, edited or skipped

Nothing is sent from here. "Ready to send" only marks the application as approved
for the manual sending step. Every decision is appended to data/queue_edits.jsonl,
so the share of letters that needed a change can be measured.
"""
import json
import secrets
import sys
import webbrowser
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.apply_pool import letter_problem, letter_record_path  # noqa: E402
from core.letters import rewrite_letter, shown_body  # noqa: E402
from core.storage import normalize_status  # noqa: E402
from core.store import REAL, TEST, Store  # noqa: E402

EDITS_FILE = ROOT / "data" / "queue_edits.jsonl"
PORT = 8792
WAITING = ("draft", "ready_for_review")
MAX_WHY = 300

PAGE = """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Очередь откликов</title><style>
:root{color-scheme:light dark;--bg:#f6f6f3;--card:#fff;--fg:#1d1d1b;--muted:#6b6b66;--line:#ddddd6;--warn:#a33a2f}
@media(prefers-color-scheme:dark){:root{--bg:#171716;--card:#222220;--fg:#ececea;--muted:#a3a39d;--line:#3a3a36;--warn:#e07a6c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui}
main{max-width:860px;margin:auto;padding:20px 16px 140px}h1{font-size:24px;line-height:1.25;margin:8px 0}
.meta{color:var(--muted)}.box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-top:16px}
.warn{color:var(--warn);font-weight:600}ul{margin:4px 0;padding-left:20px}#letter p{margin:0 0 12px}
textarea{width:100%;min-height:420px;font:inherit;padding:12px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg)}
footer{position:fixed;inset:auto 0 0;background:var(--card);border-top:1px solid var(--line);padding:12px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
button{font:inherit;padding:10px 16px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
#approve{background:#1f7a44;color:#fff}#skip{background:#a33a2f;color:#fff}button:disabled{opacity:.45;cursor:default}
input{font:inherit;padding:9px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);width:240px}
</style><main><div class="meta" id="count"></div><h1 id="title"></h1><div class="meta" id="meta"></div>
<a id="link" target="_blank" rel="noreferrer">Открыть вакансию</a>
<div class="box" id="judge"></div><div class="box"><div class="meta" id="file"></div><div id="problem" class="warn"></div><div id="letter"></div>
<textarea id="editor" hidden></textarea></div></main>
<footer><button id="approve">Готово к отправке</button><button id="edit">Изменить письмо</button><button id="save" hidden>Сохранить</button>
<button id="cancel" hidden>Отмена</button><input id="why" placeholder="почему пропустить (не обязательно)"><button id="skip">Пропустить</button></footer>
<script>
const $=i=>document.getElementById(i),token="TOKEN";let item=null;
async function call(path,body){const r=await fetch(path,{method:'POST',headers:{'X-Token':token,'Content-Type':'application/json'},body:JSON.stringify(body||{})});if(!r.ok)throw new Error(await r.text());return r.json()}
const esc=t=>String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const list=(name,xs)=>xs&&xs.length?`<div><b>${name}</b><ul>${xs.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></div>`:'';
const verdicts={apply:'откликнуться',review:'проверить',reject:'отсеять'};
function editing(on){$('editor').hidden=!on;$('letter').hidden=on;$('save').hidden=!on;$('cancel').hidden=!on;$('edit').hidden=on;$('approve').disabled=on||!!(item&&item.problem)}
function show(d){item=d.item;$('count').textContent=`Ждут решения: ${d.left}. Сегодня: готово ${d.today.approve||0}, изменено ${d.today.edit||0}, пропущено ${d.today.skip||0}.`+(d.hidden?` Старых черновиков без файла письма: ${d.hidden} (не показаны).`:'');$('why').value='';editing(false);
if(!item){$('title').textContent='Очередь пуста';$('meta').textContent='Новые письма появятся после следующего прогона main.py.';['judge','letter','file','problem'].forEach(i=>$(i).innerHTML='');$('link').hidden=true;['approve','edit','skip'].forEach(i=>$(i).disabled=true);return}
['edit','skip'].forEach(i=>$(i).disabled=false);$('link').hidden=false;$('link').href=item.link;$('title').textContent=item.title;
$('meta').textContent=[item.company,item.location,item.work_mode,item.track&&('направление: '+item.track)].filter(Boolean).join(' · ');
const e=item.evaluation||{};$('judge').innerHTML=(e.verdict?`<div><b>Оценка: ${esc(e.score)}, ${esc(verdicts[e.verdict]||e.verdict)}</b></div>`:'<div><b>Оценки нет</b></div>')+list('Почему',e.reasons)+list('Против',e.blockers)+list('Вопросы',e.questions);
$('file').textContent=item.letter_file+(item.edited?' · изменено вами':'');$('problem').textContent=item.problem?'Письмо не прошло проверку: '+item.problem+'. Его нельзя отметить готовым.':'';
$('letter').innerHTML=`<p>${esc(item.greeting)}</p>`+item.body.split('\\n\\n').map(p=>`<p>${esc(p)}</p>`).join('')+`<p>${esc(item.closing)}</p>`;$('editor').value=item.body;$('approve').disabled=!!item.problem;scrollTo(0,0)}
async function go(path,body){try{show(await call(path,body))}catch(e){alert('Не сохранено: '+e.message)}}
$('approve').onclick=()=>item&&go('/approve',{link:item.link});$('skip').onclick=()=>item&&go('/skip',{link:item.link,why:$('why').value});
$('edit').onclick=()=>editing(true);$('cancel').onclick=()=>editing(false);$('save').onclick=()=>item&&go('/edit',{link:item.link,body:$('editor').value});go('/next');
</script></html>"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Queue:
    """Decisions on waiting letters; the history database is opened anew for every change."""

    def __init__(self, store_path, scope, printer_factory, person, signature="", edits_path=EDITS_FILE):
        self.store_path, self.scope = store_path, scope
        self.printer_factory, self.person, self.signature = printer_factory, person, signature
        self.edits_path = Path(edits_path)

    # reading ------------------------------------------------------------------
    def _record(self, entry):
        try:
            return json.loads(letter_record_path(entry["cover_letter_path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _waiting(self, applications):
        """Waiting letters, best score first; drafts whose letter file is gone (older runs) are left out."""
        rows = [a for a in applications if normalize_status(a.get("status")) in WAITING and a.get("cover_letter_path")
                and Path(a["cover_letter_path"]).is_file()]
        return sorted(rows, key=lambda a: -int((a.get("evaluation") or {}).get("score") or 0))

    def _hidden(self, applications):
        return sum(1 for a in applications if normalize_status(a.get("status")) in WAITING) - len(self._waiting(applications))

    def _view(self, entry):
        record = self._record(entry) or {}
        problem = letter_problem(entry.get("cover_letter_path"), entry)
        return {
            "link": entry["link"], "title": entry.get("title", ""), "company": entry.get("company", ""),
            "location": entry.get("raw_location") or entry.get("city", ""), "work_mode": entry.get("work_mode", ""),
            "track": entry.get("track", ""), "evaluation": entry.get("evaluation") or {},
            "letter_file": Path(entry["cover_letter_path"]).name, "problem": problem,
            "greeting": record.get("greeting", ""), "closing": record.get("closing", ""),
            "body": shown_body(record) if record.get("body") else "", "edited": bool(record.get("edited_by_person")),
        }

    def _today(self):
        day, counts = _now()[:10], Counter()
        if self.edits_path.exists():
            for line in self.edits_path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("at", "").startswith(day) and row.get("scope") == self.scope:
                    counts[row.get("action")] += 1
        return dict(counts)

    def state(self):
        with Store(self.store_path) as store:
            applications = store.load(self.scope)
        waiting = self._waiting(applications)
        return {"item": self._view(waiting[0]) if waiting else None, "left": len(waiting),
                "hidden": self._hidden(applications), "today": self._today()}

    # changing -----------------------------------------------------------------
    def _log(self, row):
        self.edits_path.parent.mkdir(parents=True, exist_ok=True)
        with self.edits_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now(), "scope": self.scope, **row}, ensure_ascii=False) + "\n")

    def _change(self, link, change):
        with Store(self.store_path) as store:
            applications = store.load(self.scope)
            matches = [a for a in applications if a.get("link") == link and normalize_status(a.get("status")) in WAITING]
            if len(matches) != 1:
                raise ValueError("this vacancy is not waiting in the queue")
            change(matches[0])
            store.save(self.scope, applications)

    def approve(self, link):
        def change(entry):
            problem = letter_problem(entry.get("cover_letter_path"), entry)
            if problem:
                raise ValueError(f"the letter failed its check: {problem}")
            entry.update(status="approved", approved_at=_now())
        self._change(link, change)
        self._log({"action": "approve", "link": link})
        return self.state()

    def skip(self, link, why=""):
        why = str(why or "")[:MAX_WHY]
        self._change(link, lambda entry: entry.update(status="ignored", skipped_at=_now(), skip_reason=why))
        self._log({"action": "skip", "link": link, "why": why})
        return self.state()

    def edit(self, link, body):
        found = {}

        def change(entry):
            if letter_problem(entry.get("cover_letter_path"), entry):
                raise ValueError("the letter failed its check and cannot be edited here")
            before = shown_body(self._record(entry))
            with self.printer_factory() as printer:
                after = rewrite_letter(printer, entry["cover_letter_path"], body, self.person, self.signature)["body"]
            entry["letter_edited_at"] = _now()
            found.update(before=before, after=after)
        self._change(link, change)
        self._log({"action": "edit", "link": link, **found})
        return self.state()


def stats(edits_path=EDITS_FILE):
    """Per scope: approved without change, edited, skipped (an edited letter counts once)."""
    edited, decided = {}, {}
    if Path(edits_path).exists():
        for line in Path(edits_path).read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            key = (row.get("scope"), row.get("link"))
            if row.get("action") == "edit":
                edited[key] = True
            elif row.get("action") in ("approve", "skip"):
                decided[key] = row["action"]
    result = Counter()
    for key, action in decided.items():
        result[key[0], "skipped" if action == "skip" else "edited" if edited.get(key) else "as_written"] += 1
    return result


def make_handler(queue, token, port):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, kind):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def allowed_host(self):
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def do_GET(self):
            if not self.allowed_host() or self.path != "/":
                return self.reply(404, "not found", "text/plain")
            return self.reply(200, PAGE.replace("TOKEN", token), "text/html")

        def do_POST(self):
            if not self.allowed_host() or not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                return self.reply(403, "forbidden", "text/plain")
            try:
                length = min(int(self.headers.get("Content-Length", 0)), 20000)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/next":
                    result = queue.state()
                elif self.path == "/approve":
                    result = queue.approve(body["link"])
                elif self.path == "/skip":
                    result = queue.skip(body["link"], body.get("why", ""))
                elif self.path == "/edit":
                    result = queue.edit(body["link"], body["body"])
                else:
                    return self.reply(404, "not found", "text/plain")
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                return self.reply(400, f"wrong request: {exc}", "text/plain")
            return self.reply(200, json.dumps(result, ensure_ascii=False), "application/json")

        def log_message(self, *args):
            pass

    return Handler


def print_stats():
    table = stats()
    if not table:
        print("no decisions yet")
    for scope in (REAL, TEST):
        row = {kind: table[scope, kind] for kind in ("as_written", "edited", "skipped")}
        total = sum(row.values())
        if total:
            print(f"{scope}: {total} decided, {row['as_written']} as written, {row['edited']} edited, {row['skipped']} skipped"
                  f" ({(row['edited'] + row['skipped']) / total:.0%} needed a change or were skipped)")


def serve(scope):
    from core.candidate import load_candidate
    from core.pdf import PdfPrinter

    candidate = load_candidate(ROOT / "data" / "candidate_cv.json")
    signature = candidate.data.get("cv", {}).get("signature")
    queue = Queue(None, scope, PdfPrinter, candidate.person, ROOT / signature if signature else "")
    queue.state()  # a missing history stops here, before a page opens
    handler = make_handler(queue, secrets.token_urlsafe(24), PORT)
    try:
        server = HTTPServer(("127.0.0.1", PORT), handler)
    except OSError as exc:
        sys.exit(f"Port {PORT} cannot be used, another program may be running there: {exc}")
    print(f"http://127.0.0.1:{PORT}  ({scope} history; stop with Ctrl+C)")
    webbrowser.open(f"http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if sys.argv[1:] == ["stats"]:
        print_stats()
    else:
        serve(TEST if "--test" in sys.argv[1:] else REAL)
