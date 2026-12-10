#!/usr/bin/env python3
"""cppdep - first draft.

Pipeline (steps 1-6 of the methodology):
  fetch   : get a C++ repository (git URL or local path)
  graph   : build the class dependency graph  i -> j  ("class i uses class j")
  markov  : row-normalise into a Markov transition matrix P, compute the
            stationary distribution (PageRank-style) and basic structure info
  run     : fetch + graph + markov in one go

Only the Python standard library is needed.  The C++ "parser" is a lightweight
brace/regex scanner (good enough for a draft; see LIMITATIONS in README.md).
"""
try:
    import cppwcet
except ImportError:  # optional
    cppwcet = None
import argparse
import csv
import json
import os
import re
import subprocess
import sys
from collections import defaultdict

SRC_EXT = {".h", ".hh", ".hpp", ".hxx", ".c", ".cc", ".cpp", ".cxx", ".ipp", ".tpp"}
DEFAULT_EXCLUDE = {
    ".git", "build", "cmake-build-debug", "cmake-build-release", "third_party",
    "thirdparty", "external", "extern", "vendor", "test", "tests", "unittest",
    "unittests", "benchmark", "benchmarks", "doc", "docs",
}
DEFAULT_WEIGHTS = {"call": 1.0, "type": 1.0, "new": 1.0, "inherit": 1.0}
STRICT_VISIBILITY = True
LOOP_BOUND = 10          # assumed iterations for loops whose bound is not a literal (cppwcet)
KEYWORDS = {"public", "protected", "private", "virtual", "class", "struct", "typename"}


# --------------------------------------------------------------------------
# Step 1: fetch
# --------------------------------------------------------------------------
def fetch(src, dest="repo"):
    """Return a local directory holding the repo (clone it if src is a URL)."""
    if re.match(r"^(https?://|git@|ssh://)", src) or src.endswith(".git"):
        if os.path.isdir(os.path.join(dest, ".git")):
            print(f"[fetch] {dest} already cloned, reusing")
        else:
            print(f"[fetch] cloning {src} -> {dest}")
            subprocess.run(["git", "clone", "--depth", "1", src, dest], check=True)
        return dest
    if not os.path.isdir(src):
        sys.exit(f"[fetch] not a directory or URL: {src}")
    return src


def list_sources(root, exclude):
    files = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in exclude]
        for fn in fns:
            if os.path.splitext(fn)[1].lower() in SRC_EXT:
                files.append(os.path.join(dp, fn))
    return sorted(files)


# --------------------------------------------------------------------------
# Step 2: lightweight C++ scanning
# --------------------------------------------------------------------------
def _blank(s):
    return re.sub(r"[^\n]", " ", s)


def strip_code(s):
    """Remove comments, string/char literals and preprocessor lines (keep newlines)."""
    out, i, n = [], 0, len(s)
    while i < n:
        c, d = s[i], s[i:i + 2]
        if d == "//":
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif d == "/*":
            j = s.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(_blank(s[i:j]))
            i = j
        elif c == '"':
            if i > 0 and s[i - 1] == "R":  # raw string R"delim( ... )delim"
                m = re.match(r'"([^()\\ ]{0,16})\(', s[i:])
                if m:
                    end = s.find(")" + m.group(1) + '"', i)
                    j = n if end < 0 else end + len(m.group(1)) + 2
                    out.append(_blank(s[i:j]))
                    i = j
                    continue
            j = i + 1
            while j < n and s[j] not in '"\n':
                j += 2 if s[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(_blank(s[i:j]))
            i = j
        elif c == "'" and not (i > 0 and s[i - 1].isalnum()):
            j = i + 1
            while j < n and s[j] not in "'\n":
                j += 2 if s[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(_blank(s[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    text = "".join(out)
    lines, res, cont = text.split("\n"), [], False
    for ln in lines:  # blank preprocessor lines (incl. continuations)
        if cont or ln.lstrip().startswith("#"):
            cont = ln.rstrip().endswith("\\")
            res.append("")
        else:
            res.append(ln)
    return "\n".join(res)


RE_NS = re.compile(r"(?:^|\s)namespace\s*([\w:]*)\s*$")
RE_EXTERN = re.compile(r"(?:^|\s)extern\s*$")
RE_CLASS = re.compile(
    r"(?:^|[\s>}])(?:class|struct)\s+(?:alignas\s*\([^)]*\)\s*)?"
    r"(?:[A-Z][A-Z0-9_]{2,}\s+)*([A-Za-z_]\w*)\s*(?:<[^{;]*?>)?\s*(?:final\s*)?"
    r"(?::(?!:)([^{;]*))?$"
)
RE_METHOD = re.compile(
    r"((?:[A-Za-z_]\w*(?:<[^()]*?>)?\s*::\s*)+)(~?[A-Za-z_]\w*|operator[^(]*)\s*\("
)


def scan_file(path, text):
    """Return (clean_text, classes, methods) found in one file."""
    clean = strip_code(text)
    stack, classes, methods, seg = [], [], [], 0
    for m in re.finditer(r"[{};]", clean):
        i, ch = m.start(), m.group()
        if ch == "{":
            header = clean[seg:i].strip()
            fr = {"kind": "other", "start": i + 1, "excl": []}
            plain = all(f["kind"] in ("ns", "class") for f in stack)
            nm = RE_NS.search(header)
            if nm:
                fr.update(kind="ns", name=nm.group(1))
            elif RE_EXTERN.search(header):
                fr.update(kind="ns", name="")
            elif plain and not re.search(r"\benum\b", header) and RE_CLASS.search(header):
                cm = RE_CLASS.search(header)
                parts = [f["name"] for f in stack if f["kind"] in ("ns", "class") and f["name"]]
                fr.update(kind="class", name=cm.group(1), bases=cm.group(2) or "",
                          qual="::".join(parts + [cm.group(1)]),
                          line=clean.count("\n", 0, i) + 1)
            elif (plain and not any(f["kind"] == "class" for f in stack)
                  and "(" in header and RE_METHOD.search(header)):
                mm = RE_METHOD.search(header)
                owner = re.sub(r"<[^<>]*>", "", mm.group(1))
                owner = re.sub(r"\s+", "", owner).rstrip(":")
                fr.update(kind="method", owner=owner,
                          ns=[f["name"] for f in stack if f["kind"] == "ns" and f["name"]])
            stack.append(fr)
        elif ch == "}":
            if stack:
                fr = stack.pop()
                fr["end"] = i
                if fr["kind"] == "class":
                    if stack and stack[-1]["kind"] == "class":
                        stack[-1]["excl"].append((fr["start"], fr["end"]))
                    classes.append(fr)
                elif fr["kind"] == "method":
                    methods.append(fr)
        seg = i + 1
    return clean, classes, methods


def _slice_excl(text, start, end, excl):
    pieces, cur = [], start
    for s, e in sorted(excl):
        pieces.append(text[cur:s])
        cur = e
    pieces.append(text[cur:end])
    return "\n".join(pieces)


# --------------------------------------------------------------------------
# Step 3 & 4: dependency graph
# --------------------------------------------------------------------------
def resolve(tok, ctx, simple_index):
    """Resolve a (possibly qualified) name used inside class `ctx`."""
    tok = re.sub(r"\s+", "", tok)
    cands = simple_index.get(tok.split("::")[-1])
    if not cands:
        return []
    if "::" in tok:
        cands = [c for c in cands if c == tok or c.endswith("::" + tok)]
        if not cands:
            return []
    if "::" not in tok and STRICT_VISIBILITY:
        # an unqualified name can only mean classes whose enclosing scope
        # (namespace or class) encloses the user, or global classes
        def visible(c):
            parent = c.rsplit("::", 1)[0] if "::" in c else ""
            return parent == "" or ctx == parent or ctx.startswith(parent + "::")
        cands = [c for c in cands if visible(c)]
        if not cands:
            return []
    if len(cands) == 1:
        return [(cands[0], 1.0)]
    cp = ctx.split("::")

    def score(c):
        k = 0
        for a, b in zip(c.split("::"), cp):
            if a != b:
                break
            k += 1
        return k

    best = max(score(c) for c in cands)
    top = [c for c in cands if score(c) == best]
    return [(c, 1.0 / len(top)) for c in top]


def build_graph(root, exclude, weights):
    files = list_sources(root, exclude)
    print(f"[graph] {len(files)} source files")
    classes = {}  # qual -> dict(file, line, bases, texts)
    cleans, all_methods = {}, []
    for f in files:
        try:
            raw = open(f, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        clean, cls, meths = scan_file(f, raw)
        cleans[f] = clean
        rel = os.path.relpath(f, root)
        for c in cls:
            e = classes.setdefault(c["qual"], {"file": rel, "line": c["line"], "bases": [], "texts": [], "inclass": [], "ooc": []})
            e["bases"].append(c["bases"])
            body_ = _slice_excl(clean, c["start"], c["end"], c["excl"])
            e["texts"].append(body_)
            e["inclass"].append(body_)
        for m in meths:
            all_methods.append((f, m))

    # attach out-of-class method bodies (Foo::bar(){...}) to their class
    for f, m in all_methods:
        parts, owner = m["ns"], m["owner"]
        cand = None
        for k in range(len(parts), -1, -1):
            q = "::".join(parts[:k] + [owner])
            if q in classes:
                cand = q
                break
        if cand:
            ooc_ = cleans[f][m["start"]:m["end"]]
            classes[cand]["texts"].append(ooc_)
            classes[cand]["ooc"].append(ooc_)

    names = sorted(classes)
    index = {q: i for i, q in enumerate(names)}
    simple_index = defaultdict(list)
    for q in names:
        simple_index[q.split("::")[-1]].append(q)
    if not names:
        return {"nodes": [], "edges": []}

    alt = "|".join(re.escape(s) for s in sorted(simple_index, key=len, reverse=True))
    qual = r"((?:[A-Za-z_]\w*\s*::\s*)*)"
    re_use = re.compile(r"(?<![\w.>])" + qual + "(" + alt + r")\b")
    re_var1 = re.compile(
        r"(?<![\w.>])(?:[A-Za-z_]\w*\s*::\s*)*(" + alt + r")\b\s*(?:<[^;{}()]*>)?\s*"
        r"(?:const\s+)?[*&\s]*?([A-Za-z_]\w*)\s*(?=[;=,){(\[])"
    )
    re_var2 = re.compile(
        r"[A-Za-z_][\w:]*\s*<[^;{}()]*?\b(" + alt + r")\b[^;{}()]*?>\s*[*&]*\s*"
        r"([A-Za-z_]\w*)\s*(?=[;=,){(\[])"
    )

    edges = defaultdict(lambda: defaultdict(float))  # (i,j) -> kind -> count

    def add(src, tok, kind, ctx):
        for q, share in resolve(tok, ctx, simple_index):
            if q != src:
                edges[(index[src], index[q])][kind] += share

    for src in names:
        info = classes[src]
        # inheritance
        for b in info["bases"]:
            b = b or ""
            while True:
                nb = re.sub(r"<[^<>]*>", "", b)
                if nb == b:
                    break
                b = nb
            for t in re.findall(r"(?:[A-Za-z_]\w*\s*::\s*)*[A-Za-z_]\w*", b):
                if t not in KEYWORDS:
                    add(src, t, "inherit", src)
        body = "\n".join(info["texts"])
        # type mentions / new / static calls
        for m in re_use.finditer(body):
            tok = (m.group(1) + m.group(2))
            before = body[max(0, m.start() - 8):m.start()]
            after = body[m.end():m.end() + 80]
            if re.search(r"\bnew\s+$", before):
                kind = "new"
            elif re.match(r"\s*::\s*[A-Za-z_]\w*\s*\(", after):
                kind = "call"
            elif re.match(r"\s*[({]", after):
                kind = "new"
            else:
                kind = "type"
            add(src, tok, kind, src)
        # calls through typed variables:  var.f(...) / var->f(...)
        vars_ = {}
        for rx in (re_var1, re_var2):
            for m in rx.finditer(body):
                v = m.group(2)
                if v not in ("const", "override", "final", "noexcept"):
                    vars_[v] = m.group(1)
        for v, cls_name in vars_.items():
            n_calls = len(re.findall(r"(?<![\w.>])" + re.escape(v) + r"\s*(?:\.|->)\s*[A-Za-z_]\w*\s*\(", body))
            if n_calls:
                for q, share in resolve(cls_name, src, simple_index):
                    if q != src:
                        edges[(index[src], index[q])]["call"] += n_calls * share

    nodes = []
    for q in names:
        loc = sum(1 for t in classes[q]["texts"] for ln in t.split("\n") if ln.strip())
        node = {"id": index[q], "name": q, "file": classes[q]["file"],
                "line": classes[q]["line"], "loc": loc}
        if cppwcet is not None:
            node.update(cppwcet.class_costs(classes[q]["inclass"], classes[q]["ooc"], LOOP_BOUND))
        nodes.append(node)
    out_edges = []
    for (i, j), kinds in sorted(edges.items()):
        w = sum(weights[k] * kinds.get(k, 0.0) for k in weights)
        if w > 0:
            out_edges.append({"src": i, "dst": j, "weight": round(w, 4),
                              **{k: round(kinds.get(k, 0.0), 4) for k in weights}})
    return {"nodes": nodes, "edges": out_edges}


def write_graph(g, outdir):
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "graph.json"), "w") as f:
        json.dump(g, f, indent=1)
    with open(os.path.join(outdir, "edges.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["src", "dst", "weight", "call", "type", "new", "inherit"])
        nm = {n["id"]: n["name"] for n in g["nodes"]}
        for e in g["edges"]:
            w.writerow([nm[e["src"]], nm[e["dst"]], e["weight"], e["call"], e["type"], e["new"], e["inherit"]])
    if len(g["nodes"]) <= 300:
        with open(os.path.join(outdir, "graph.dot"), "w") as f:
            f.write("digraph G {\n  rankdir=LR; node [shape=box,fontsize=10];\n")
            for n in g["nodes"]:
                f.write(f'  n{n["id"]} [label="{n["name"]}"];\n')
            for e in g["edges"]:
                f.write(f'  n{e["src"]} -> n{e["dst"]} [penwidth={min(1 + e["weight"] / 3, 6):.2f}];\n')
            f.write("}\n")
    print(f"[graph] {len(g['nodes'])} classes, {len(g['edges'])} edges -> {outdir}/")


# --------------------------------------------------------------------------
# Step 5 & 6: Markov chain, stationary distribution, SCCs
# --------------------------------------------------------------------------
def transition_matrix(g):
    n = len(g["nodes"])
    rows = [dict() for _ in range(n)]
    for e in g["edges"]:
        rows[e["src"]][e["dst"]] = rows[e["src"]].get(e["dst"], 0.0) + e["weight"]
    P = []
    for r in rows:
        s = sum(r.values())
        P.append({j: w / s for j, w in r.items()} if s > 0 else {})
    return P  # empty dict = dangling node


def stationary(P, alpha=0.85, dangling="uniform", tol=1e-12, max_iter=2000):
    """pi = pi * P' with P' = alpha*P (+dangling rule) + (1-alpha)*uniform."""
    n = len(P)
    pi = [1.0 / n] * n
    dang = [i for i in range(n) if not P[i]]
    for it in range(max_iter):
        new = [(1 - alpha) / n] * n
        dm = sum(pi[i] for i in dang)
        if dangling == "uniform":
            add = alpha * dm / n
            new = [x + add for x in new]
        else:  # self-loop
            for i in dang:
                new[i] += alpha * pi[i]
        for i, row in enumerate(P):
            if row:
                a = alpha * pi[i]
                for j, p in row.items():
                    new[j] += a * p
        s = sum(new)
        new = [x / s for x in new]
        diff = sum(abs(a - b) for a, b in zip(new, pi))
        pi = new
        if diff < tol:
            break
    return pi, it + 1


def sccs(P):
    """Iterative Tarjan. Returns component id per node."""
    n = len(P)
    idx, low, onst, comp = [-1] * n, [0] * n, [False] * n, [-1] * n
    st, c, counter = [], 0, 0
    for s0 in range(n):
        if idx[s0] != -1:
            continue
        work = [(s0, iter(P[s0]))]
        idx[s0] = low[s0] = counter
        counter += 1
        st.append(s0)
        onst[s0] = True
        while work:
            v, it = work[-1]
            adv = False
            for w in it:
                if idx[w] == -1:
                    idx[w] = low[w] = counter
                    counter += 1
                    st.append(w)
                    onst[w] = True
                    work.append((w, iter(P[w])))
                    adv = True
                    break
                elif onst[w]:
                    low[v] = min(low[v], idx[w])
            if adv:
                continue
            work.pop()
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
            if low[v] == idx[v]:
                while True:
                    w = st.pop()
                    onst[w] = False
                    comp[w] = c
                    if w == v:
                        break
                c += 1
    return comp, c


def run_markov(g, outdir, alpha=0.85, dangling="uniform"):
    os.makedirs(outdir, exist_ok=True)
    nodes = g["nodes"]
    if not nodes:
        print("[markov] empty graph")
        return
    P = transition_matrix(g)
    pi, iters = stationary(P, alpha, dangling)
    comp, ncomp = sccs(P)
    sizes = defaultdict(int)
    for c in comp:
        sizes[c] += 1
    out_w = defaultdict(float)
    in_w = defaultdict(float)
    for e in g["edges"]:
        out_w[e["src"]] += e["weight"]
        in_w[e["dst"]] += e["weight"]

    with open(os.path.join(outdir, "markov_P.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["src", "dst", "p"])
        for i, row in enumerate(P):
            for j, p in sorted(row.items()):
                w.writerow([nodes[i]["name"], nodes[j]["name"], f"{p:.6f}"])
    with open(os.path.join(outdir, "stationary.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["class", "pi", "out_weight", "in_weight", "dangling", "scc", "scc_size", "loc", "file"])
        for i in sorted(range(len(nodes)), key=lambda k: -pi[k]):
            w.writerow([nodes[i]["name"], f"{pi[i]:.6f}", round(out_w[i], 3), round(in_w[i], 3),
                        int(not P[i]), comp[i], sizes[comp[i]], nodes[i]["loc"], nodes[i]["file"]])
    if len(nodes) <= 2000:  # dense P' (with teleport) for downstream math
        n = len(nodes)
        with open(os.path.join(outdir, "markov_P_dense.csv"), "w", newline="") as f:
            w = csv.writer(f)
            for i in range(n):
                if P[i]:
                    row = [(1 - alpha) / n] * n
                    for j, p in P[i].items():
                        row[j] += alpha * p
                else:
                    row = [1.0 / n] * n if dangling == "uniform" else [(1 - alpha) / n] * n
                    if dangling != "uniform":
                        row[i] += alpha
                w.writerow([f"{x:.8g}" for x in row])
    big = max(sizes.values())
    print(f"[markov] n={len(nodes)}  dangling={sum(1 for r in P if not r)}  "
          f"alpha={alpha}  power-iter={iters}")
    print(f"[markov] SCCs={ncomp}  largest SCC={big} classes (cycles => must live in one module)")
    print("[markov] top classes by stationary mass:")
    for i in sorted(range(len(nodes)), key=lambda k: -pi[k])[:10]:
        print(f"   {pi[i]:.4f}  {nodes[i]['name']}")
    print(f"[markov] files -> {outdir}/")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def parse_weights(s):
    w = dict(DEFAULT_WEIGHTS)
    if s:
        for kv in s.split(","):
            k, v = kv.split("=")
            if k not in w:
                sys.exit(f"unknown weight kind {k}; use {list(w)}")
            w[k] = float(v)
    return w


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("-o", "--out", default="out")
        p.add_argument("--exclude", default="", help="extra dir names to skip, comma separated")
        p.add_argument("--no-default-exclude", action="store_true")
        p.add_argument("--weights", default="", help="e.g. call=1,type=1,new=1,inherit=1")
        p.add_argument("--loop-bound", type=int, default=10,
                       help="assumed iterations for loops without a literal bound (time estimates)")
        p.add_argument("--loose-names", action="store_true",
                       help="resolve unqualified names across namespaces (catches using-directives, more false positives)")

    p = sub.add_parser("fetch")
    p.add_argument("src")
    p.add_argument("dest", nargs="?", default="repo")
    p = sub.add_parser("graph")
    p.add_argument("repo")
    common(p)
    p = sub.add_parser("markov")
    p.add_argument("graph_json")
    p.add_argument("-o", "--out", default="out")
    p.add_argument("--alpha", type=float, default=0.85)
    p.add_argument("--dangling", choices=["uniform", "self"], default="uniform")
    p = sub.add_parser("run")
    p.add_argument("src")
    p.add_argument("--dest", default="repo")
    p.add_argument("--alpha", type=float, default=0.85)
    p.add_argument("--dangling", choices=["uniform", "self"], default="uniform")
    common(p)

    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        print(fetch(a.src, a.dest))
        return
    if a.cmd == "markov":
        run_markov(json.load(open(a.graph_json)), a.out, a.alpha, a.dangling)
        return
    excl = set() if a.no_default_exclude else set(DEFAULT_EXCLUDE)
    excl |= {x for x in a.exclude.split(",") if x}
    w = parse_weights(a.weights)
    global STRICT_VISIBILITY
    STRICT_VISIBILITY = not a.loose_names
    global LOOP_BOUND
    LOOP_BOUND = a.loop_bound
    root = a.repo if a.cmd == "graph" else fetch(a.src, a.dest)
    g = build_graph(root, excl, w)
    write_graph(g, a.out)
    if a.cmd == "run":
        run_markov(g, a.out, a.alpha, a.dangling)


if __name__ == "__main__":
    main()
