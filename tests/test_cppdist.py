import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cppdist as cd

def graph(names, edges, loc=None):
    loc = loc or {}
    return {"nodes": [{"id": i, "name": n, "loc": loc.get(n, 10)} for i, n in enumerate(names)],
            "edges": [{"src": names.index(a), "dst": names.index(b), "call": c} for a, b, c in edges]}

ok = 0
def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print("ok  ", name)

# 1. paper example: fan-out probabilities of class A
g = graph(list("ABDEF"), [("A","B",1),("A","D",20),("A","E",1),("A","F",60)])
M = cd.Model(g, entry="A")
tot = sum(M.N[(0,j)] for j in M.adj[0])
p = {M.names[j]: M.N[(0,j)]/tot for j in M.adj[0]}
check("P(A->B)=0.012", abs(p["B"]-1/82) < 1e-9)
check("P(A->D)=0.24", abs(p["D"]-20/82) < 1e-9)
check("P(A->F)=0.73", abs(p["F"]-60/82) < 1e-9)

# 2. expected visits, chain with a loop: A->B 1, B->B excluded; A->B->C, C->A? cycle makes SCC
g = graph(["A","B","C"], [("A","B",1),("B","C",1)])
dt = cd.Model(g, entry="A").dtmc()
check("visits on a chain are all 1", all(abs(dt["visits"][i]-1) < 1e-9 for i in range(3)))
# geometric return: A->B (1) ; B->A (1) and B->C (1): B returns to A w.p. .5 -> visits(A)=2? (A visited 1/(1-.5))
g = graph(["A","B","C"], [("A","B",1),("B","A",1),("B","C",1)])
M = cd.Model(g, entry="A"); dt = M.dtmc()
check("visits(A)=2 with return prob .5", abs(dt["visits"][0]-2) < 1e-9)
check("visits(C)=1 absorption", abs(dt["visits"][2]-1) < 1e-9)
check("variance computed", dt["variance_computed"] and dt["var"][0] > 0)
check("A,B form one SCC", M.comp_of[0] == M.comp_of[1] and M.comp_of[0] != M.comp_of[2])

# 3. DET by hand: A (t=10) calls B (t=100) once; gap .5 -> t1=5; comm 2, init .5
g = graph(["A","B"], [("A","B",1)], {"A":10, "B":100})
M = cd.Model(g, entry="A", comm=2, init=0.5, gap=0.5)
D = M.det("seq"); check("DET seq = 110", abs(D[M.centry]-110) < 1e-9)
Do = M.det("opt"); check("DET opt = 10 + .5 + max(100+4-5,0) = 109.5", abs(Do[M.centry]-109.5) < 1e-9)
# with a slow caller, long gap -> real saving
g = graph(["A","B"], [("A","B",1)], {"A":200, "B":100})
M = cd.Model(g, entry="A", comm=2, init=0.5, gap=0.9)   # t1=180 > 104 -> wait 0
check("async hides callee completely", abs(M.det("opt")[M.centry]-(200+0.5)) < 1e-9)
same = M.det("part", [0,0]); diff = M.det("part", [0,1])
check("same module = sequential, different = async", abs(same[M.centry]-300) < 1e-9 and abs(diff[M.centry]-200.5) < 1e-9)

# 4. GA: constraints respected
names = [f"C{i}" for i in range(12)]
edges = [(names[i], names[j], 3) for i in range(0, 4) for j in range(4, 12) if (i+j) % 3 == 0]
edges += [(names[0], names[i], 1) for i in range(1, 4)]
g = graph(names, edges, {n: 60 for n in names})
M = cd.Model(g, entry="C0", gap=0.9); dt = M.dtmc()
ga = cd.GA(M, dt, kmin=2, kmax=3, gens=60, seed=3); r = ga.run()
check("GA: module count within [2,3]", 2 <= len(set(r["S"])) <= 3)
ga = cd.GA(M, dt, exact=3, gens=80, seed=3); r = ga.run()
check("GA: exact k=3", len(set(r["S"])) == 3 and r["feasible"])
ga = cd.GA(M, dt, kmin=2, kmax=4, together=[["C1","C5"]], gens=80, seed=5); r = ga.run()
i1, i5 = ga.gidx[M.comp_of[1]], ga.gidx[M.comp_of[5]]
check("GA: together constraint honoured", r["S"][i1] == r["S"][i5])
r1 = cd.GA(M, dt, gens=40, seed=7).run(); r2 = cd.GA(M, dt, gens=40, seed=7).run()
check("GA deterministic for a seed", r1["S"] == r2["S"])

# 5. end-to-end on the sample project
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with tempfile.TemporaryDirectory() as td:
    rep = cd.main([os.path.join(here, "sample", "src"), "-o", td, "--gens", "30", "--pop", "30"])
    check("end-to-end report written", os.path.exists(os.path.join(td, "report.json")))
    check("sample: entry found, speedups finite", rep["optimistic_speedup"] >= 1.0)
print(f"\n{ok} checks passed")
