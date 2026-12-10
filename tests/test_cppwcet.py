import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cppwcet as W
ok = 0
def check(n, c):
    global ok
    assert c, n
    ok += 1
    print("ok  ", n)

f = lambda body, mode="max", b=10: W.body_cost(body, mode, b)
check("straight line = number of statements", f("a=1; b=2; c=3;") == 3)
check("call adds overhead", f("foo(1);") == 1 + W.CALL_COST)
check("if: 1 + max(then, else)", f("if (a) { x=1; x=2; } else { x=3; }") == 1 + 2)
check("if mean: 1 + avg", f("if (a) { x=1; x=2; } else { x=3; }", "mean") == 1 + 1.5)
check("if without else", f("if (a) { x=1; x=2; }") == 3)
# for: 1 + bound*(1+body) + 1
check("counted for loop", f("for (int i = 0; i < 10; ++i) { x++; }") == 1 + 10 * (1 + 1) + 1)
check("<= bound is inclusive", f("for (int i = 1; i <= 5; i++) { x++; }") == 1 + 5 * 2 + 1)
check("descending loop", f("for (int i = 8; i > 0; i--) { x++; }") == 1 + 8 * 2 + 1)
check("nested loops multiply", f("for (int i=0;i<3;i++){ for (int j=0;j<4;j++){ x++; } }") == 1 + 3 * (1 + (1 + 4 * 2 + 1)) + 1)
check("unknown while uses default bound", f("while (more()) { x++; }", b=7) == 1 + 7 * ((1 + W.CALL_COST) + 1) + (1 + W.CALL_COST))
st = {"defaulted": 0, "loops": 0}
W.body_cost("for (auto& v : xs) { x++; } for (int i=0;i<2;i++){x++;}", "max", 5, st)
check("defaulted loops are counted", st == {"defaulted": 1, "loops": 2})
check("switch takes the worst case", f("switch (k) { case 1: a=1; b=2; break; case 2: a=3; break; default: break; }") == 1 + 3)
check("try/catch adds the worst handler", f("try { x=1; } catch (E& e) { y=1; y=2; }") == 1 + 2)
check("else-if chain", f("if (a) x=1; else if (b) { x=2; x=3; } else x=4;") == 1 + max(1, 1 + max(2, 1)))
check("do-while", f("do { x++; } while (c < 3);", b=4) == 4 * (1 + 1))

cls = """
  void run() { for (int i=0;i<10;i++) { step(); } }
  int get() const { return v; }
  Foo() : a{1}, b(2) { init(); }
  int a; std::vector<int> table = {1,2,3};
"""
ms = W.split_methods(cls)
check("three method bodies found, initialisers ignored", len(ms) == 3)
c = W.class_costs([cls], [])
check("class time is the sum of its methods", abs(c["wcet"] - sum(W.body_cost(m) for m in ms)) < 1e-9 and c["methods"] == 3)
c2 = W.class_costs([""], ["x=1; y=2;"])
check("out-of-class bodies are included", c2["methods"] == 1 and c2["wcet"] == 2)
print(f"\n{ok} checks passed")
