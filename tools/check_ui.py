"""Statyczne sprawdzenie panelu (index.html + app.js) – uruchamiaj przed każdym wydaniem:
    uv run python tools/check_ui.py
"""
import re, sys
from html.parser import HTMLParser
html = open("gyvt/static/index.html", encoding="utf-8").read()
js = open("gyvt/static/app.js", encoding="utf-8").read()
# nazwy zdefiniowane w komponencie: metody, gettery, pola (4 spacje wcięcia) + globalne funkcje/stałe
defined = set(re.findall(r"^    (?:async |get )?([A-Za-z_$][\w$]*)\s*\(", js, re.M))
defined |= set(re.findall(r"^    ([A-Za-z_$][\w$]*)\s*:", js, re.M))
defined |= set(re.findall(r"^(?:const|let|var|function|async function)\s+([A-Za-z_$][\w$]*)", js, re.M))
# zagnieżdżone pola stanu (np. check: {...}) nie są potrzebne – sprawdzamy tylko pierwszy człon
JS_GLOBALS = set("""true false null undefined this Math Number String Object Array Date JSON window document
console navigator location Boolean parseInt parseFloat isNaN Infinity encodeURIComponent confirm alert localStorage
setTimeout clearTimeout new typeof instanceof in of return if else let const var await async function
$event $el $refs $nextTick $watch $dispatch $data $store $root $id e i n s x k v f j r it st t c p a b""".split())
class P(HTMLParser):
    def __init__(s):
        super().__init__(); s.exprs=[]; s.scopes=[]
    def handle_starttag(s, tag, attrs):
        local=set()
        for k,v in attrs:
            if k=="x-for" and v:
                m=re.match(r"\s*\(?\s*([\w$]+)(?:\s*,\s*([\w$]+))?\s*\)?\s+(?:in|of)\s", v)
                if m: local |= {g for g in m.groups() if g}
            if k=="x-data" and v and v.strip().startswith("{"):
                local |= set(re.findall(r"([\w$]+)\s*:", v))
        s.scopes.append(local)
        allloc=set().union(*s.scopes)
        for k,v in attrs:
            if v and (k.startswith("x-") or k.startswith(":") or k.startswith("@")) and k not in ("x-cloak","x-transition","x-ref"):
                s.exprs.append((s.getpos()[0], k, v, allloc))
        if tag in ("br","img","input","hr","meta","link","col","source","wbr"): s.scopes.pop()
    def handle_endtag(s, tag):
        if s.scopes: s.scopes.pop()
p=P(); p.feed(html)
problems=set()
for line,k,v,loc in p.exprs:
    code=re.sub(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`", "''", v)   # bez napisów
    code=re.sub(r"=>", " => ", code)
    arrow_params=set(re.findall(r"\(?\s*([\w$]+(?:\s*,\s*[\w$]+)*)\s*\)?\s*=>", code))
    ap=set(); [ap.update(x.replace(" ","").split(",")) for x in arrow_params]
    for m in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)", code):
        name=m.group(1)
        after=code[m.end():m.end()+2]
        if after.startswith(":") and not after.startswith("::"):  # klucz obiektu {a: ...}
            continue
        if name in defined or name in JS_GLOBALS or name in loc or name in ap: continue
        problems.add((line,k,name))
for line, k, name in sorted(problems): print(f"index.html:{line}: {k} – nieznana nazwa {name!r}")
print("sprawdzonych wyrażeń:", len(p.exprs))


# --- <template x-if> z więcej niż jednym elementem głównym (Alpine po cichu pomija kolejne) ---
VOID = {"br","img","input","hr","meta","link","col","source","wbr"}
class XIf(HTMLParser):
    def __init__(s): super().__init__(); s.stack=[]; s.bad=[]
    def handle_starttag(s, tag, attrs):
        a = dict(attrs)
        if s.stack and s.stack[-1][0]=="template" and len(s.stack)==s.stack[-1][2]+1 and s.stack[-1][3]:
            s.stack[-1][1] += 1
            if s.stack[-1][1] == 2: s.bad.append(s.stack[-1][4])
        if tag in VOID: return
        s.stack.append([tag, 0, len(s.stack), tag=="template" and any(k.startswith("x-if") for k in a), s.getpos()[0]])
    def handle_endtag(s, tag):
        if tag in VOID: return
        while s.stack:
            t = s.stack.pop()
            if t[0]==tag: break
x = XIf(); x.feed(html)
for line in x.bad: print(f"index.html:{line}: <template x-if> ma więcej niż jeden element główny")

# --- metody komponentu wywołane w app.js bez this. ---
methods = set(re.findall(r"^    (?:async |get )?([A-Za-z_$][\w$]*)\s*\(", js, re.M))
glob = set(re.findall(r"^(?:const|let|var|function|async function)\s+([A-Za-z_$][\w$]*)", js, re.M))
code = re.sub(r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"", "''", js)
no_this = []
for i, line in enumerate(code.split("\n"), 1):
    if re.match(r"^    (?:async |get )?[A-Za-z_$][\w$]*\s*\(", line): continue
    for m in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(", line):
        if m.group(1) in methods and m.group(1) not in glob: no_this.append((i, m.group(1)))
for i, n in no_this: print(f"app.js:{i}: {n}() bez this.")

total = len(problems) + len(x.bad) + len(no_this)
print("OK – panel bez znanych błędów" if not total else f"BŁĘDÓW: {total}")
sys.exit(1 if total else 0)
