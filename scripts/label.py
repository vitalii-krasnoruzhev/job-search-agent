"""Local page for labeling the collected vacancies. Works only on this computer.

  python scripts/label.py            open the page
  python scripts/label.py report     compare the rules with the labels
"""
import json
import os
import random
import secrets
import sys
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.evaluation import APPLY, REJECT, REVIEW, best_judgement, load_facts  # noqa: E402
from core.search_profiles import load_profiles  # noqa: E402

SAMPLE_FILE = ROOT / "data" / "vacancy_sample.json"
LABELS_FILE = ROOT / "data" / "vacancy_labels.json"
TARGET = 50
PORT = 8791
ANSWERS = ("fit", "maybe", "no")

PAGE = """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Разметка вакансий</title><style>
:root{color-scheme:light dark;--bg:#f6f6f3;--card:#fff;--fg:#1d1d1b;--muted:#6b6b66;--line:#ddddd6}
@media(prefers-color-scheme:dark){:root{--bg:#171716;--card:#222220;--fg:#ececea;--muted:#a3a39d;--line:#3a3a36}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui}
main{max-width:820px;margin:auto;padding:20px 16px 120px}h1{font-size:24px;line-height:1.25;margin:8px 0}
.meta{color:var(--muted)}#text{white-space:pre-wrap;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-top:16px}
footer{position:fixed;inset:auto 0 0;background:var(--card);border-top:1px solid var(--line);padding:12px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
button{font:inherit;padding:10px 16px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
button[data-a=fit]{background:#1f7a44;color:#fff}button[data-a=no]{background:#a33a2f;color:#fff}input{font:inherit;padding:9px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);width:230px}
</style><main><div class="meta" id="count"></div><h1 id="title"></h1><div class="meta" id="meta"></div><a id="link" target="_blank" rel="noreferrer">Открыть на StepStone</a><div id="text"></div></main>
<footer><button data-a="fit">1 Подходит</button><button data-a="maybe">2 Может быть</button><button data-a="no">3 Не подходит</button><input id="why" placeholder="почему (не обязательно)"><button id="back">Назад</button></footer>
<script>
const $=i=>document.getElementById(i),token="TOKEN";let job=null;
async function call(path,body){const r=await fetch(path,{method:'POST',headers:{'X-Token':token,'Content-Type':'application/json'},body:JSON.stringify(body||{})});if(!r.ok)throw new Error(await r.text());return r.json()}
function show(d){job=d.job;$('count').textContent=`Размечено ${d.done} из ${d.target}`;$('why').value='';
if(!job){$('title').textContent=d.done>=d.target?'Готово, спасибо!':'Вакансии закончились';$('meta').textContent='Страницу можно закрыть.';$('text').textContent='';$('link').hidden=true;return}
$('link').hidden=false;$('title').textContent=job.title;$('meta').textContent=[job.company,job.raw_location,job.work_type,job.contract,job.published].filter(Boolean).join(' · ');$('text').textContent=job.description;$('link').href=job.link;scrollTo(0,0)}
async function go(path,body){try{show(await call(path,body))}catch(e){alert('Не сохранено: '+e.message)}}
const answer=a=>{if(job){const body={link:job.link,answer:a,why:$('why').value};job=null;go('/answer',body)}};
document.querySelectorAll('[data-a]').forEach(b=>b.onclick=()=>answer(b.dataset.a));$('back').onclick=()=>go('/back');
addEventListener('keydown',e=>{if(e.target.id==='why'||e.repeat||e.metaKey||e.ctrlKey)return;const a={1:'fit',2:'maybe',3:'no'}[e.key];if(a)answer(a)});go('/next');
</script></html>"""


def read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


class Labels:
    def __init__(self, jobs, path, seed=7):
        self.path = path
        self.labels = read(path, [])
        # Mixed order: the order must not reveal what the rules think.
        self.jobs = list(jobs)
        random.Random(seed).shuffle(self.jobs)
        self.by_link = {job["link"]: job for job in self.jobs}

    def save(self):
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(self.labels, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temporary, self.path)

    def state(self):
        done = {label["link"] for label in self.labels}
        left = [job for job in self.jobs if job["link"] not in done]
        fields = ("link", "title", "company", "raw_location", "work_type", "contract", "published", "description")
        job = {k: left[0].get(k, "") for k in fields} if left and len(done) < TARGET else None
        return {"job": job, "done": len(done), "target": TARGET}

    def answer(self, link, answer, why):
        if link not in self.by_link or answer not in ANSWERS:
            raise ValueError("unknown vacancy or answer")
        if all(label["link"] != link for label in self.labels):
            self.labels.append({"link": link, "answer": answer, "why": str(why)[:300], "job": self.by_link[link]})
            self.save()

    def back(self):
        if self.labels:
            self.labels.pop()
            self.save()


def make_handler(labels, token, port):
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
                length = min(int(self.headers.get("Content-Length", 0)), 10000)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/answer":
                    labels.answer(body["link"], body["answer"], body.get("why", ""))
                elif self.path == "/back":
                    labels.back()
                elif self.path != "/next":
                    return self.reply(404, "not found", "text/plain")
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                return self.reply(400, f"wrong request: {exc}", "text/plain")
            return self.reply(200, json.dumps(labels.state(), ensure_ascii=False), "application/json")

        def log_message(self, *args):
            pass

    return Handler


def report(labels, profiles, facts):
    """Share of wanted vacancies the rules reject, and how the rest is judged."""
    table, lost, wrong = Counter(), [], []
    for label in labels:
        result = best_judgement(label["job"], profiles, facts)
        table[label["answer"], result.verdict] += 1
        line = f"{label['job']['title']}: {result.score} {result.blockers or result.reasons} {label['why']}"
        if label["answer"] == "fit" and result.verdict == REJECT:
            lost.append(line)
        if label["answer"] == "no" and result.verdict == APPLY:
            wrong.append(line)
    fits = sum(n for (answer, _), n in table.items() if answer == "fit")
    return {"table": table, "fits": fits, "lost": lost, "wrong": wrong, "share": len(lost) / fits if fits else None}


def print_report():
    labels = read(LABELS_FILE, [])
    result = report(labels, load_profiles(ROOT / "data" / "search_profiles.json"), load_facts(ROOT / "data" / "candidate_facts.json"))
    print(f"labels: {len(labels)}")
    print("answer   " + "".join(f"{v:>8}" for v in (APPLY, REVIEW, REJECT)))
    for answer in ANSWERS:
        print(f"{answer:9}" + "".join(f"{result['table'][answer, v]:8}" for v in (APPLY, REVIEW, REJECT)))
    print("wanted vacancies lost:", "no wanted ones labeled" if result["share"] is None else f"{result['share']:.0%}")
    for name in ("lost", "wrong"):
        for line in result[name]:
            print(f"- {name}: {line}")


def serve():
    jobs = read(SAMPLE_FILE, {"jobs": []})["jobs"]
    if not jobs:
        sys.exit("No sample yet: python scripts/collect_sample.py")
    handler = make_handler(Labels(jobs, LABELS_FILE), secrets.token_urlsafe(24), PORT)
    try:
        server = HTTPServer(("127.0.0.1", PORT), handler)
    except OSError as exc:
        sys.exit(f"Port {PORT} cannot be used, another program may be running there: {exc}")
    print(f"http://127.0.0.1:{PORT}  (stop with Ctrl+C)")
    webbrowser.open(f"http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    print_report() if sys.argv[1:] == ["report"] else serve()
