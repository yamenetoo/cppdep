# cppdep (first draft)

C++ repo -> class dependency graph (i -> j = "class i uses class j") -> Markov transition matrix.
Only needs Python 3 (standard library).

```bash
python3 cppdep.py run https://github.com/user/repo.git -o out      # fetch + graph + markov
python3 cppdep.py run /path/to/local/repo -o out
python3 cppdep.py fetch URL [dest]
python3 cppdep.py graph repo_dir -o out
python3 cppdep.py markov out/graph.json -o out --alpha 0.85
```

Options: `--exclude a,b` (extra dirs to skip; `test`, `third_party`, `build`, ... are skipped by default),
`--weights call=1,type=1,new=1,inherit=1`, `--loose-names`, `--dangling uniform|self`.

## Outputs (in `-o` dir)
| file | content |
|---|---|
| `graph.json`, `edges.csv`, `graph.dot` | nodes (class, file, LOC) and weighted edges split by kind (call / type / new / inherit) |
| `markov_P.csv` | sparse P: `P_ij = w_ij / sum_k w_ik` |
| `markov_P_dense.csv` | dense P' = alpha*P + (1-alpha)/n (dangling rows uniform), n <= 2000 |
| `stationary.csv` | stationary distribution pi, in/out weight, dangling flag, SCC id and size |

## What counts as an edge i -> j
- `type`: j appears as a member, parameter, local variable type, template argument
- `new`: `new j(...)` or temporary `j(...)`
- `call`: `j::f(...)` or `var.f(...)` / `var->f(...)` where `var` was declared with type j (also through `unique_ptr<j>`, `vector<j>`, ...)
- `inherit`: j is a base class of i

Out-of-class definitions `Foo::bar() {...}` in .cpp files are attributed to `Foo`.

## Limitations (draft)
- Regex/brace scanner, not a real compiler front end. Planned: libclang for resolved calls.
- Free functions, typedef/using aliases and macros are ignored (a function-style code base such as FTXUI gives a sparse graph).
- Virtual dispatch, function pointers and templates are not resolved; variable typing is by name inside a class (same var name with two types: last wins).
- Weights are static counts, not runtime frequencies. Planned: perf/Callgrind weights.
- Unqualified names resolve only to classes visible from the user's namespace (use `--loose-names` to relax).

## cppdist: distributability analysis and GA modularization

`cppdist.py` implements the DTMC + genetic-algorithm methodology on top of cppdep's graph
(standard library only; needs `cppdep.py` next to it for repo directories).

```
python cppdist.py /path/to/repo -o out --entry Main --gap 0.6 --comm 2 --kmax 5
python cppdist.py out/graph.json -o out2 --k 3 --together A,B --balance 0.5
python tests/test_cppdist.py
```

Pipeline: CDG (call+new counts) -> absorbing DTMC (P = calls / fan-out; expected visits and
variance from F = (I-Q)^-1) -> DET per class bottom-up over the SCC-condensed DAG
(sync: DET(B); async: init + max(DET(B) + 2C - t1, 0)) -> optimistic and partition speedup ->
GA over module labels (max n/3 modules) maximising MQ, soft constraints as piecewise-quadratic
penalties -> the same GA with an MCC (min cut) fitness as a baseline.

Outputs: `classes.csv` (visits, variance, DET, influence), `modules.csv`, `report.json`, `summary.txt`.

Limits: times are lines of code x `--tau` unless `--times` gives measured values; instruction
re-ordering (Algorithm 2) is only represented by `--gap`; calls from one class to several
async callees are costed independently (no overlap between them); the penalty curve and the MQ
weighting are my reading of equations that are images in the proposal.
