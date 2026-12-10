#!/usr/bin/env python3
"""cppwcet - source-level timing-schema estimate of execution time for C++ classes.

This is NOT a hardware-level WCET analysis (that needs the binary and a processor
model: aiT, OTAWA, Chronos). It is the classic structural "timing schema" applied to
comment-free C++ source, in abstract time units:

    statement            1 + CALL_COST * (function-call tokens in it)
    A ; B                cost(A) + cost(B)
    if (c) A else B      1 + cost(c) + max(cost(A), cost(B))            [WCET]
                         1 + cost(c) + (cost(A) + cost(B)) / 2           [mean]
    for/while            1 + bound * (1 + cost(body)) + 1
    do-while             bound * (1 + cost(body))
    switch               1 + max (or mean) over the case bodies
    try / catch          cost(body) + max (or mean) over handlers

Loop bounds are read from simple counted loops (`for (int i = 0; i < 100; ++i)`);
anything else (range-for, while, data-dependent bounds) uses `default_bound` and is
counted in `defaulted_loops`, so the user knows which numbers are assumptions.

A class's time is the sum over its methods (one activation of every method), which
matches cppdep's class-level call counts used by cppdist.  Standard library only.
"""
import re

CALL_COST = 2.0
DEFAULT_LOOP_BOUND = 10
NOT_CALLS = {"if", "for", "while", "switch", "catch", "return", "sizeof", "alignof", "decltype",
             "static_cast", "dynamic_cast", "reinterpret_cast", "const_cast", "typeid", "noexcept", "defined"}
RE_CALL = re.compile(r"(?<![\w.>])([A-Za-z_]\w*)\s*(?:<[^;(){}]*>)?\s*\(|(?:\.|->)\s*([A-Za-z_]\w*)\s*\(")
RE_KW = re.compile(r"(if|for|while|do|switch|try)\b")
RE_ELSE = re.compile(r"\s*else\b")
RE_CATCH = re.compile(r"\s*catch\s*\(")
RE_CASE = re.compile(r"\b(?:case\b[^:;{}]*:(?!:)|default\s*:)")
RE_METHOD_END = re.compile(r"\)\s*(?:const|noexcept|override|final|volatile|&&|&|\s|->\s*[\w:<>*&\s]+)*$")
RE_NOT_METHOD = re.compile(r"^\s*(?:template\s*<[^>]*>\s*)?(?:class|struct|union|enum|namespace)\b")
RE_FOR_UP = re.compile(r"\w[\w\s]*?\b(\w+)\s*=\s*(-?\d+)\s*;\s*\1\s*(<|<=)\s*(-?\d+)\s*;")
RE_FOR_DOWN = re.compile(r"\w[\w\s]*?\b(\w+)\s*=\s*(-?\d+)\s*;\s*\1\s*(>|>=)\s*(-?\d+)\s*;")


def _match(s, i, o, c):
    """s[i] == o; return the index just after the matching c (end of string if unbalanced)."""
    d, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == o:
            d += 1
        elif ch == c:
            d -= 1
            if d == 0:
                return i + 1
        i += 1
    return n


def _skip_ws(s, i):
    while i < len(s) and s[i].isspace():
        i += 1
    return i


# --------------------------------------------------------------------- parser
def parse_seq(s):
    nodes, i = [], 0
    while True:
        i = _skip_ws(s, i)
        if i >= len(s):
            return nodes
        node, j = parse_stmt(s, i)
        nodes.append(node)
        i = max(j, i + 1)


def parse_body(s, i):
    i = _skip_ws(s, i)
    return parse_stmt(s, i)


def parse_stmt(s, i):
    if i >= len(s):
        return ("stmt", ""), i
    if s[i] == "{":
        j = _match(s, i, "{", "}")
        return ("block", parse_seq(s[i + 1:j - 1])), j
    m = RE_KW.match(s, i)
    if m:
        kw, j = m.group(1), m.end()
        if kw in ("if", "for", "while", "switch"):
            k = _skip_ws(s, j)
            if k < len(s) and s[k] == "(":
                e = _match(s, k, "(", ")")
                head = s[k + 1:e - 1]
                if kw == "if":
                    then, p = parse_body(s, e)
                    els = None
                    me = RE_ELSE.match(s, p)
                    if me:
                        els, p = parse_body(s, me.end())
                    return ("if", head, then, els), p
                if kw == "switch":
                    b = _skip_ws(s, e)
                    if b < len(s) and s[b] == "{":
                        q = _match(s, b, "{", "}")
                        inner = s[b + 1:q - 1]
                        parts = RE_CASE.split(inner)
                        return ("switch", head, [parse_seq(x) for x in parts if x.strip()]), q
                body, p = parse_body(s, e)
                return ("loop", head, body, kw), p
        elif kw == "do":
            body, p = parse_body(s, j)
            mw = re.compile(r"\s*while\s*\(").match(s, p)
            if mw:
                e = _match(s, mw.end() - 1, "(", ")")
                p2 = _skip_ws(s, e)
                if p2 < len(s) and s[p2] == ";":
                    p2 += 1
                return ("loop", s[mw.end():e - 1], body, "do"), p2
            return ("block", [body]), p
        elif kw == "try":
            body, p = parse_body(s, j)
            handlers = []
            while True:
                mc = RE_CATCH.match(s, p)
                if not mc:
                    break
                e = _match(s, mc.end() - 1, "(", ")")
                h, p = parse_body(s, e)
                handlers.append(h)
            return ("try", body, handlers), p
    # simple statement up to ';' at nesting depth 0
    d, k, n = 0, i, len(s)
    while k < n:
        ch = s[k]
        if ch in "({[":
            d += 1
        elif ch in ")}]":
            d -= 1
            if d < 0:
                break
        elif ch == ";" and d == 0:
            k += 1
            break
        k += 1
    return ("stmt", s[i:k]), max(k, i + 1)


# --------------------------------------------------------------------- cost
def n_calls(text):
    c = 0
    for m in RE_CALL.finditer(text or ""):
        name = m.group(1) or m.group(2)
        if name not in NOT_CALLS:
            c += 1
    return c


def loop_bound(head, default):
    m = RE_FOR_UP.search(head)
    if m:
        a, op, b = int(m.group(2)), m.group(3), int(m.group(4))
        return max(0, b - a + (1 if op == "<=" else 0)), True
    m = RE_FOR_DOWN.search(head)
    if m:
        a, op, b = int(m.group(2)), m.group(3), int(m.group(4))
        return max(0, a - b + (1 if op == ">=" else 0)), True
    if re.fullmatch(r"\s*(false|0)\s*", head or ""):
        return 0, True
    return default, False


def cost(node, mode="max", default_bound=None, stats=None):
    default_bound = DEFAULT_LOOP_BOUND if default_bound is None else default_bound
    stats = stats if stats is not None else {"defaulted": 0, "loops": 0}
    pick = max if mode == "max" else (lambda xs: sum(xs) / len(xs))

    def c(nd):
        if nd is None:
            return 0.0
        t = nd[0]
        if t == "stmt":
            return (1.0 + CALL_COST * n_calls(nd[1])) if nd[1].strip() else 0.0
        if t == "block":
            return sum(c(x) for x in nd[1])
        if t == "if":
            alts = [c(nd[2]), c(nd[3])] if nd[3] is not None else [c(nd[2]), 0.0]
            return 1.0 + CALL_COST * n_calls(nd[1]) + pick(alts)
        if t == "loop":
            head, body, kind = nd[1], nd[2], nd[3]
            b, known = loop_bound(head, default_bound)
            stats["loops"] += 1
            if not known:
                stats["defaulted"] += 1
            cc = 1.0 + CALL_COST * n_calls(head)
            if kind == "do":
                return b * (cc + c(body))
            return 1.0 + b * (cc + c(body)) + cc
        if t == "switch":
            alts = [sum(c(x) for x in seq) for seq in nd[2]] or [0.0]
            return 1.0 + CALL_COST * n_calls(nd[1]) + pick(alts)
        if t == "try":
            alts = [c(h) for h in nd[2]] or [0.0]
            return c(nd[1]) + pick(alts)
        return 0.0
    return c


def body_cost(body_text, mode="max", default_bound=None, stats=None):
    f = cost(None, mode, default_bound, stats)
    return sum(f(n) for n in parse_seq(body_text))


# --------------------------------------------------------------------- classes
def split_methods(text):
    """Bodies of method definitions written inside a class body (top level only)."""
    res, i, seg, n = [], 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch == ";":
            seg = i + 1
        elif ch == "{":
            header = text[seg:i]
            end = _match(text, i, "{", "}")
            if "(" in header and not RE_NOT_METHOD.match(header) and RE_METHOD_END.search(header.rstrip()):
                res.append(text[i + 1:end - 1])
                seg = end
            elif header.strip() == "" or not header.strip().endswith(("=", ",")):
                seg = end if not header.strip() else seg
            i = end
            continue
        i += 1
    return res


def class_costs(inclass_texts, ooc_bodies, default_bound=None):
    """Sum over the methods of one class: WCET-style (max) and mean-style times."""
    bodies = []
    for t in inclass_texts:
        bodies += split_methods(t)
    bodies += list(ooc_bodies)
    st = {"defaulted": 0, "loops": 0}
    w = sum(body_cost(b, "max", default_bound, st) for b in bodies)
    mean = sum(body_cost(b, "mean", default_bound, {"defaulted": 0, "loops": 0}) for b in bodies)
    return {"wcet": round(w, 3), "wcet_mean": round(mean, 3), "methods": len(bodies),
            "loops": st["loops"], "defaulted_loops": st["defaulted"]}
