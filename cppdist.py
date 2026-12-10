#!/usr/bin/env python3
"""cppdist - distributability analysis and GA modularization for C++ projects.

Implements the methodology of the proposal "code parallelization with DTMC +
genetic algorithm" on top of cppdep's class dependency graph (CDG):

  1. CDG            class i -> class j, weight = number of invocations (call+new)
  2. Absorbing DTMC P_xy = calls(x,y) / fan_out(x); sink classes are absorbing;
                    F = (I-Q)^-1 gives expected visits m_1i and their variance
  3. DET            Distributive Execution Time per class, bottom-up over the
                    condensed DAG (each SCC is one node, run sequentially):
                      sync  call : DET(B)
                      async call : init + max(DET(B) + 2C - t1, 0)
                      DET(A) = t_A + sum_B n_AB * cost(A->B)
  4. Speedup        T_S / DET(root): optimistic (every call picks its best mode)
                    and for a concrete partition (cross-module call = async)
  5. GA             chromosome = module label per (SCC) node, at most n/3 modules,
                    fitness MQ = sum over module pairs of mean call speedup,
                    soft constraints turned into penalties (piecewise quadratic,
                    sigma recomputed every generation)
  6. Baseline       the same GA with an MCC fitness (minimum cut weight), so the
                    proposal's hypothesis "max-concurrency beats MCC" can be tested

Not implemented (needs a real C++ front end): instruction re-ordering
(Algorithm 2). Its effect is represented by the --gap parameter (fraction of a
class's own time that lies between a call and the first use of its result).

Standard library only.   Usage:
    python cppdist.py REPO_OR_GRAPH_JSON -o out [--entry Cls] [--kmax 4] ...
"""
import argparse
import csv
import json
import math
import os
import random
import sys
from collections import defaultdict

try:
    import cppdep
except ImportError:  # pragma: no cover
    cppdep = None


# ---------------------------------------------------------------- linear algebra
def gauss_inverse(A):
    n = len(A)
    M = [list(map(float, row)) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12:
            raise ValueError("singular matrix")
        M[c], M[p] = M[p], M[c]
        pv = M[c][c]
        M[c] = [x / pv for x in M[c]]
        for r in range(n):
            if r != c and M[r][c] != 0.0:
                f, Mc = M[r][c], M[c]
                M[r] = [x - f * y for x, y in zip(M[r], Mc)]
    return [row[n:] for row in M]


def gauss_solve(A, b):
    n = len(A)
    M = [list(map(float, A[i])) + [float(b[i])] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12:
            raise ValueError("singular matrix")
        M[c], M[p] = M[p], M[c]
        pv = M[c][c]
        M[c] = [x / pv for x in M[c]]
        for r in range(n):
            if r != c and M[r][c] != 0.0:
                f, Mc = M[r][c], M[c]
                M[r] = [x - f * y for x, y in zip(M[r], Mc)]
    return [M[i][n] for i in range(n)]


def tarjan(n, adj):
    """Iterative Tarjan. Components come out in reverse topological order (sinks first)."""
    index, low, on, stack, comps = [-1] * n, [0] * n, [False] * n, [], []
    counter = 0
    for s in range(n):
        if index[s] != -1:
            continue
        work = [(s, 0)]
        while work:
            v, pi = work.pop()
            if pi == 0:
                index[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on[v] = True
            recurse = False
            nbrs = adj[v]
            for k in range(pi, len(nbrs)):
                w = nbrs[k]
                if index[w] == -1:
                    work.append((v, k + 1))
                    work.append((w, 0))
                    recurse = True
                    break
                elif on[w]:
                    low[v] = min(low[v], index[w])
            if recurse:
                continue
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on[w] = False
                    comp.append(w)
                    if w == v:
                        break
                comps.append(sorted(comp))
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
    return comps


# ---------------------------------------------------------------- the model
class Model:
    def __init__(self, g, kinds=("call", "new"), tau=1.0, comm=2.0, init=0.5, gap=0.5,
                 times=None, entry=None, exit_eps=0.05, time_model="loc"):
        self.names = [n["name"] for n in g["nodes"]]
        self.n = n = len(self.names)
        times = times or {}
        field = {"loc": "loc", "wcet": "wcet", "wcet-mean": "wcet_mean"}[time_model]
        self.time_fallbacks = 0
        self.t = []
        for nd in g["nodes"]:
            v = nd.get(field)
            if time_model != "loc" and not v:        # graph without wcet fields, or a class with no method bodies
                v = nd.get("loc", 1)
                self.time_fallbacks += 1
            self.t.append(max(float(times.get(nd["name"], (v or 1) * tau)), 1e-6))
        self.comm, self.init, self.gap, self.exit_eps = comm, init, gap, exit_eps
        self.N = defaultdict(float)
        for e in g["edges"]:
            c = sum(float(e.get(k, 0.0)) for k in kinds)
            if c > 0 and e["src"] != e["dst"]:
                self.N[(e["src"], e["dst"])] += c
        self.adj = [[] for _ in range(n)]
        for (i, j) in sorted(self.N):
            self.adj[i].append(j)
        self.entry = self._pick_entry(entry)
        self.reach = self._reach(self.entry)
        # SCC condensation (every SCC runs sequentially on one module)
        self.comps = tarjan(n, self.adj)
        self.comp_of = [0] * n
        for c, mem in enumerate(self.comps):
            for v in mem:
                self.comp_of[v] = c
        self.ct = [sum(self.t[v] for v in m) for m in self.comps]
        self.cedge = defaultdict(float)
        for (i, j), c in self.N.items():
            a, b = self.comp_of[i], self.comp_of[j]
            if a != b:
                self.cedge[(a, b)] += c
        self.cout = defaultdict(list)
        for (a, b), c in sorted(self.cedge.items()):
            self.cout[a].append((b, c))
        self.ntot = {a: sum(c for _, c in lst) for a, lst in self.cout.items()}
        self.centry = self.comp_of[self.entry]

    # -- entry / reachability
    def _reach(self, s):
        seen, st = {s}, [s]
        while st:
            v = st.pop()
            for w in self.adj[v]:
                if w not in seen:
                    seen.add(w)
                    st.append(w)
        return sorted(seen)

    def _pick_entry(self, entry):
        if entry is not None:
            if entry in self.names:
                return self.names.index(entry)
            m = [i for i, nm in enumerate(self.names) if nm.split("::")[-1] == entry]
            if len(m) == 1:
                return m[0]
            sys.exit(f"entry class '{entry}' not found or ambiguous")
        indeg = defaultdict(int)
        for (_, j) in self.N:
            indeg[j] += 1
        cand = [i for i in range(self.n) if indeg[i] == 0 and self.adj[i]] or list(range(self.n))
        return max(cand, key=lambda i: (len(self._reach(i)), sum(self.N[(i, j)] for j in self.adj[i]), self.names[i]))

    # -- step 2: absorbing DTMC
    def dtmc(self, var_limit=250):
        R = self.reach
        pos = {v: k for k, v in enumerate(R)}
        rows = {}
        for v in R:
            tot = sum(self.N[(v, w)] for w in self.adj[v])
            rows[v] = {w: self.N[(v, w)] / tot for w in self.adj[v]} if tot > 0 else {}
        absorbing = [v for v in R if not rows[v]]
        # states that cannot reach an absorbing state get a small virtual exit
        rev = defaultdict(list)
        for v in R:
            for w in rows[v]:
                rev[w].append(v)
        ok, st = set(absorbing), list(absorbing)
        while st:
            w = st.pop()
            for v in rev[w]:
                if v not in ok:
                    ok.add(v)
                    st.append(v)
        virtual = [v for v in R if v not in ok]
        for v in virtual:
            rows[v] = {w: p * (1 - self.exit_eps) for w, p in rows[v].items()}
        trans = [v for v in R if rows[v]]
        tpos = {v: k for k, v in enumerate(trans)}
        nt = len(trans)
        visits, var = {v: 0.0 for v in range(self.n)}, {v: 0.0 for v in range(self.n)}
        Q = [[0.0] * nt for _ in range(nt)]
        for v in trans:
            for w, p in rows[v].items():
                if w in tpos:
                    Q[tpos[v]][tpos[w]] += p
        IQ = [[(1.0 if i == j else 0.0) - Q[i][j] for j in range(nt)] for i in range(nt)]
        if self.entry in tpos and nt:
            e0 = tpos[self.entry]
            if nt <= var_limit:
                F = gauss_inverse(IQ)
                for v in trans:
                    f1j, fjj = F[e0][tpos[v]], F[tpos[v]][tpos[v]]
                    visits[v] = f1j
                    var[v] = max(f1j * (2 * fjj - 1) - f1j * f1j, 0.0)
            else:  # only the entry row, no variance
                m = gauss_solve([[IQ[j][i] for j in range(nt)] for i in range(nt)],
                                [1.0 if i == e0 else 0.0 for i in range(nt)])
                for v in trans:
                    visits[v] = m[tpos[v]]
        elif self.entry in absorbing:
            visits[self.entry] = 1.0
        for a in absorbing:  # expected visits of an absorbing state = absorption probability
            if a == self.entry:
                visits[a], var[a] = 1.0, 0.0
                continue
            p = sum(visits[v] * rows[v].get(a, 0.0) for v in trans)
            visits[a], var[a] = p, p * (1 - p)
        return {"visits": visits, "var": var, "absorbing": absorbing, "virtual_exit": virtual,
                "n_transient": nt, "variance_computed": nt <= var_limit}

    # -- step 3: DET
    def t1(self, a):
        n = self.ntot.get(a, 0.0)
        return self.gap * self.ct[a] / n if n > 0 else 0.0

    def async_cost(self, a, det_b):
        return self.init + max(det_b + 2 * self.comm - self.t1(a), 0.0)

    def det(self, mode="seq", modof=None):
        """mode: seq (all sync) | opt (best of sync/async per call) | part (by module of each SCC)."""
        D = {}
        for a in range(len(self.comps)):  # Tarjan order: callees first
            tot = self.ct[a]
            for b, cnt in self.cout.get(a, []):
                s, y = D[b], self.async_cost(a, D[b])
                if mode == "seq":
                    c = s
                elif mode == "opt":
                    c = min(s, y)
                else:
                    c = s if modof[a] == modof[b] else y
                tot += cnt * c
            D[a] = tot
        return D

    def speedups(self, mode_dets):
        Ts = mode_dets["seq"][self.centry]
        return {k: (Ts / v[self.centry] if v[self.centry] > 0 else float("inf"))
                for k, v in mode_dets.items() if k != "seq"}


# ---------------------------------------------------------------- GA
class GA:
    def __init__(self, model, dt, kmin=2, kmax=None, exact=None, balance=None, together=(),
                 max_classes=None, max_time=None, objective="mq", mq="net", weighted=True,
                 pop=80, gens=200, seed=1):
        self.M = model
        self.genes = [c for c in range(len(model.comps)) if any(v in set(model.reach) for v in model.comps[c])]
        self.gidx = {c: i for i, c in enumerate(self.genes)}
        ng = len(self.genes)
        self.exact = exact
        self.kmin = exact or kmin
        self.kmax = exact or (kmax or max(2, ng // 3))
        self.kmax = max(1, min(self.kmax, ng))
        self.kmin = max(1, min(self.kmin, self.kmax))
        self.balance, self.max_classes, self.max_time = balance, max_classes, max_time
        self.objective, self.pop, self.gens = objective, pop, gens
        self.rng = random.Random(seed)
        self.seq = model.det("seq")
        vis = dt["visits"]
        # call edges between genes with speed-up s and weight w
        self.E = []
        for (a, b), cnt in model.cedge.items():
            if a in self.gidx and b in self.gidx:
                s = self.seq[b] / model.async_cost(a, self.seq[b])
                m = max(vis.get(v, 0.0) for v in model.comps[a])
                w = cnt * m if weighted else 1.0
                self.E.append((self.gidx[a], self.gidx[b], (s - 1.0) if mq == "net" else s, w, cnt))
        self.together = []
        for grp in together:
            ids = set()
            for nm in grp:
                if nm in model.names:
                    ids.add(model.names.index(nm))
                else:
                    m = [i for i, x in enumerate(model.names) if x.split("::")[-1] == nm]
                    if len(m) == 1:
                        ids.add(m[0])
                    else:
                        sys.exit(f"--together: class '{nm}' not found or ambiguous")
            gs = {self.gidx[model.comp_of[v]] for v in ids if model.comp_of[v] in self.gidx}
            if len(gs) > 1:
                self.together.append(sorted(gs))
        self.gtime = [model.ct[c] for c in self.genes]
        self.gcls = [len(model.comps[c]) for c in self.genes]

    # fitness pieces
    @staticmethod
    def norm(S):
        mp, out = {}, []
        for x in S:
            if x not in mp:
                mp[x] = len(mp)
            out.append(mp[x])
        return out

    def objective_value(self, S):
        if self.objective == "mcc":  # minimum communication cost: maximise -(cut weight)
            return -sum(cnt for a, b, s, w, cnt in self.E if S[a] != S[b])
        acc, ws = defaultdict(float), defaultdict(float)
        for a, b, s, w, cnt in self.E:
            if S[a] != S[b]:
                key = (S[a], S[b]) if S[a] < S[b] else (S[b], S[a])
                acc[key] += s * w
                ws[key] += w
        return sum(acc[k] / ws[k] for k in acc if ws[k] > 0)

    def distances(self, S):
        d = {}
        k = len(set(S))
        d["modules"] = max(self.kmin - k, 0) + max(k - self.kmax, 0)
        tm, cm = defaultdict(float), defaultdict(int)
        for g, lab in enumerate(S):
            tm[lab] += self.gtime[g]
            cm[lab] += self.gcls[g]
        if self.balance is not None and len(tm) > 1:
            mean = sum(tm.values()) / len(tm)
            d["balance"] = max(0.0, max(abs(x - mean) for x in tm.values()) / mean - self.balance)
        if self.max_classes:
            d["max_classes"] = sum(max(0, c - self.max_classes) for c in cm.values())
        if self.max_time:
            d["max_time"] = sum(max(0.0, x - self.max_time) / self.max_time for x in tm.values())
        if self.together:
            mv = 0
            for gs in self.together:
                cnt = defaultdict(int)
                for g in gs:
                    cnt[S[g]] += 1
                mv += len(gs) - max(cnt.values())
            d["together"] = mv
        return d

    @staticmethod
    def penalty_curve(d, sigma):
        """Piecewise quadratic S-curve in [0,1]: 0 at d=0, 1 at d>=3*sigma."""
        if d <= 0:
            return 0.0
        u = min(d / (3.0 * max(sigma, 1e-9)), 1.0)
        return 2 * u * u if u <= 0.5 else 1 - 2 * (1 - u) ** 2

    def run(self):
        ng = len(self.genes)
        if ng < 2:
            return {"S": [0] * ng, "feasible": True, "history": []}
        rng = self.rng
        K = self.kmax

        def rand_ind():
            kr = rng.randint(self.kmin, K)
            return [rng.randrange(kr) for _ in range(ng)]
        P = [rand_ind() for _ in range(self.pop)]
        P[0] = [0] * ng if self.kmin <= 1 else P[0]
        hist, best, bestf = [], None, -1e18
        for gen in range(self.gens):
            raw = [self.objective_value(self.norm(S)) for S in P]
            dists = [self.distances(self.norm(S)) for S in P]
            keys = set().union(*[set(x) for x in dists])
            sig = {}
            for kx in keys:
                xs = [x.get(kx, 0.0) for x in dists]
                mu = sum(xs) / len(xs)
                sig[kx] = math.sqrt(sum((x - mu) ** 2 for x in xs) / len(xs))
            scale = max(1.0, max(abs(r) for r in raw))
            fit = []
            for r, dd in zip(raw, dists):
                pen = sum(scale * self.penalty_curve(v, sig[kx]) for kx, v in dd.items())
                fit.append(r - pen)
            order = sorted(range(len(P)), key=lambda i: -fit[i])
            if fit[order[0]] > bestf:
                bestf, best = fit[order[0]], self.norm(P[order[0]])
            hist.append(round(raw[order[0]], 6))
            nxt = [P[order[0]][:], P[order[1]][:]]
            while len(nxt) < self.pop:
                def tour():
                    c = rng.sample(range(len(P)), 3)
                    return P[max(c, key=lambda i: fit[i])]
                p1, p2 = tour(), tour()
                if rng.random() < 0.8 and ng > 1:
                    cut = rng.randrange(1, ng)
                    ch = p1[:cut] + p2[cut:]
                else:
                    ch = p1[:]
                for i in range(ng):
                    if rng.random() < 1.5 / ng:
                        ch[i] = rng.randrange(K)
                if rng.random() < 0.2:  # merge two modules
                    labs = sorted(set(ch))
                    if len(labs) > 1:
                        a, b = rng.sample(labs, 2)
                        ch = [a if x == b else x for x in ch]
                nxt.append([x % K for x in ch])
            P = nxt
        S = best
        d = self.distances(S)
        return {"S": S, "feasible": all(v == 0 for v in d.values()), "distances": d,
                "objective": self.objective_value(S), "history": hist}

    def partition(self, S):
        """module label for every component index (non-gene comps get -1 - comp)."""
        modof = [-1 - c for c in range(len(self.M.comps))]
        for g, c in enumerate(self.genes):
            modof[c] = S[g]
        return modof


# ---------------------------------------------------------------- driver
def load_graph(src, exclude, weights, loose):
    if os.path.isdir(src):
        if cppdep is None:
            sys.exit("cppdep.py must be next to cppdist.py to analyse a repo directory")
        cppdep.STRICT_VISIBILITY = not loose
        return cppdep.build_graph(src, exclude, weights)
    return json.load(open(src))


def describe(M, dt, ga, res, tag):
    modof = ga.partition(res["S"])
    D = {"seq": M.det("seq"), "opt": M.det("opt"), "part": M.det("part", modof)}
    sp = M.speedups(D)
    mods = defaultdict(list)
    for g, c in enumerate(ga.genes):
        for v in M.comps[c]:
            mods[res["S"][g]].append(M.names[v])
    return {"tag": tag, "n_modules": len(mods), "feasible": res["feasible"],
            "distances": res.get("distances", {}), "objective": res.get("objective"),
            "speedup_partition": sp["part"], "speedup_optimistic": sp["opt"],
            "T_seq": D["seq"][M.centry], "DET_partition": D["part"][M.centry],
            "cut_calls": sum(c for a, b, s, w, c in ga.E if res["S"][a] != res["S"][b]),
            "total_calls": sum(c for a, b, s, w, c in ga.E),
            "modules": {str(k): sorted(v) for k, v in sorted(mods.items())},
            "module_times": {str(k): sum(M.t[M.names.index(x)] for x in v) for k, v in sorted(mods.items())}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", help="repo directory (uses cppdep) or graph.json from cppdep")
    ap.add_argument("-o", "--out", default="out_dist")
    ap.add_argument("--entry", help="entry class (default: auto)")
    ap.add_argument("--kinds", default="call,new", help="edge kinds counted as invocations")
    ap.add_argument("--times", help="JSON {class: time}; default = lines of code * --tau")
    ap.add_argument("--time-model", choices=["loc", "wcet", "wcet-mean"], default="loc",
                    help="class time: lines of code | source-level WCET (timing schema) | its mean-path variant")
    ap.add_argument("--loop-bound", type=int, default=10, help="assumed iterations of loops without a literal bound")
    ap.add_argument("--tau", type=float, default=1.0, help="time per unit (line of code or abstract WCET unit)")
    ap.add_argument("--comm", type=float, default=2.0, help="one-way communication time C")
    ap.add_argument("--init", type=float, default=0.5, help="remote call preparation time")
    ap.add_argument("--gap", type=float, default=0.5, help="share of a class's time between call and first use")
    ap.add_argument("--kmin", type=int, default=2)
    ap.add_argument("--kmax", type=int, default=None, help="default max(2, n/3)")
    ap.add_argument("--k", type=int, default=None, help="exact number of modules")
    ap.add_argument("--balance", type=float, default=None, help="allowed relative deviation of module times")
    ap.add_argument("--together", action="append", default=[], help="Cls1,Cls2 must share a module (repeatable)")
    ap.add_argument("--max-classes", type=int, default=None)
    ap.add_argument("--max-time", type=float, default=None)
    ap.add_argument("--mq", choices=["net", "paper"], default="net",
                    help="net: sum of (speedup-1) (default); paper: sum of raw speedups")
    ap.add_argument("--unweighted", action="store_true", help="plain mean of speedups per module pair")
    ap.add_argument("--pop", type=int, default=80)
    ap.add_argument("--gens", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-ga", action="store_true")
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--exclude", default="")
    ap.add_argument("--no-default-exclude", action="store_true")
    ap.add_argument("--loose-names", action="store_true")
    a = ap.parse_args(argv)

    excl = set() if a.no_default_exclude or cppdep is None else set(cppdep.DEFAULT_EXCLUDE)
    excl |= {x for x in a.exclude.split(",") if x}
    if cppdep is not None:
        cppdep.LOOP_BOUND = a.loop_bound
    g = load_graph(a.src, excl, dict(cppdep.DEFAULT_WEIGHTS) if cppdep else {}, a.loose_names)
    times = json.load(open(a.times)) if a.times else None
    M = Model(g, tuple(a.kinds.split(",")), a.tau, a.comm, a.init, a.gap, times, a.entry, time_model=a.time_model)
    dt = M.dtmc()
    os.makedirs(a.out, exist_ok=True)

    Dseq, Dopt = M.det("seq"), M.det("opt")
    sp_opt = Dseq[M.centry] / Dopt[M.centry]
    rows = []
    for v in M.reach:
        c = M.comp_of[v]
        rows.append({"class": M.names[v], "time": round(M.t[v], 4), "scc_size": len(M.comps[c]),
                     "expected_visits": round(dt["visits"][v], 6), "var_visits": round(dt["var"][v], 6),
                     "DET_seq": Dseq[c], "DET_opt": Dopt[c],
                     "influence": dt["visits"][v] * Dseq[c]})
    rows.sort(key=lambda r: -r["influence"])
    with open(os.path.join(a.out, "classes.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    report = {"entry": M.names[M.entry], "classes_total": M.n, "classes_reachable": len(M.reach),
              "sccs_cyclic": sum(1 for m in M.comps if len(m) > 1),
              "absorbing": [M.names[v] for v in dt["absorbing"]],
              "virtual_exit": [M.names[v] for v in dt["virtual_exit"]],
              "variance_computed": dt["variance_computed"],
              "params": {k: getattr(a, k) for k in ("tau", "comm", "init", "gap", "kinds", "mq", "seed", "time_model", "loop_bound")},
              "time_fallbacks_to_loc": M.time_fallbacks,
              "defaulted_loops": sum(nd.get("defaulted_loops", 0) for nd in g["nodes"]),
              "loops": sum(nd.get("loops", 0) for nd in g["nodes"]),
              "T_seq": Dseq[M.centry], "DET_opt": Dopt[M.centry], "optimistic_speedup": sp_opt}

    lines = [f"entry class        : {report['entry']}",
             f"classes (reachable): {len(M.reach)} of {M.n}   cyclic SCCs: {report['sccs_cyclic']}",
             f"absorbing states   : {len(dt['absorbing'])}   virtual exits added: {len(dt['virtual_exit'])}",
             f"T_seq              : {Dseq[M.centry]:.4g}",
             f"optimistic speedup : {sp_opt:.4g}   (DET_opt = {Dopt[M.centry]:.4g})"]
    if sp_opt < 1.05:
        lines.append("=> not worth distributing under this cost model (optimistic speedup < 1.05)")

    if not a.no_ga:
        kw = dict(kmin=a.kmin, kmax=a.kmax, exact=a.k, balance=a.balance,
                  together=[x.split(",") for x in a.together], max_classes=a.max_classes,
                  max_time=a.max_time, mq=a.mq, weighted=not a.unweighted,
                  pop=a.pop, gens=a.gens, seed=a.seed)
        ga = GA(M, dt, objective="mq", **kw)
        res = ga.run()
        report["ga"] = describe(M, dt, ga, res, "max-concurrency (MQ)")
        report["ga"]["history"] = res["history"]
        lines.append(f"\n[GA MQ]  modules={report['ga']['n_modules']}  feasible={res['feasible']}  "
                     f"speedup={report['ga']['speedup_partition']:.4g}  cut calls="
                     f"{report['ga']['cut_calls']:.0f}/{report['ga']['total_calls']:.0f}")
        if not a.no_baseline:
            gb = GA(M, dt, objective="mcc", **kw)
            rb = gb.run()
            report["baseline_mcc"] = describe(M, dt, gb, rb, "minimum communication cost")
            lines.append(f"[GA MCC] modules={report['baseline_mcc']['n_modules']}  feasible={rb['feasible']}  "
                         f"speedup={report['baseline_mcc']['speedup_partition']:.4g}  cut calls="
                         f"{report['baseline_mcc']['cut_calls']:.0f}/{report['baseline_mcc']['total_calls']:.0f}")
        with open(os.path.join(a.out, "modules.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["module", "class", "approach"])
            for tag in ("ga", "baseline_mcc"):
                if tag in report:
                    for k, cl in report[tag]["modules"].items():
                        for c in cl:
                            w.writerow([k, c, report[tag]["tag"]])
        for k, cl in report["ga"]["modules"].items():
            lines.append(f"  module {k}: {', '.join(cl)}")
    json.dump(report, open(os.path.join(a.out, "report.json"), "w"), indent=2)
    open(os.path.join(a.out, "summary.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return report


if __name__ == "__main__":
    main()
