<p align="center"><img src="docs/logo-wordmark.svg" alt="cppdep logo" width="220"></p>

# cppdep, cppwcet, cppdist

From a C++ repository to a **class dependency graph**, a **Markov model of a typical run**, an
**estimate of the execution time that parallel modules could save**, and a **module partition** found by a
genetic algorithm. The objective is a shorter *run time* of the program, not a shorter build time.

Three small tools, Python 3 standard library only:

| tool | job |
|---|---|
| `cppdep.py` | fetch a repo, build the class dependency graph (edge i -> j = class i uses class j), Markov matrix and stationary distribution |
| `cppwcet.py` | source-level execution-time estimate per class (timing schema, WCET style); used by `cppdep` and `cppdist` |
| `cppdist.py` | absorbing Markov chain, distributed execution time (DET), speedup estimate, GA modularization, minimum-cut baseline |

## Methodology

Eleven more diagrams (graph building, name resolution, timing schema, Markov chain, DET, genetic algorithm, constraints, time-model choice, from result to code) are in [docs/flowcharts.md](docs/flowcharts.md).

```mermaid
flowchart TD
    A[1. Fetch repository] --> B[2. Scan C++ sources]
    B --> C[3. Class dependency graph<br/>edge i to j, call counts]
    C --> D[4. Class time t_A<br/>LOC, WCET schema or measured]
    M[Measured times<br/>perf via --times] -.-> D
    D --> E[5. Absorbing Markov chain<br/>P, expected visits, variance]
    E --> F[6. SCC merge and DET<br/>sync or async per call]
    F --> G[7. Optimistic speedup<br/>T_seq / DET_opt]
    G --> H{Worth distributing?}
    H -- no --> S[Keep sequential]
    H -- yes --> I[8. GA modularization<br/>max-concurrency fitness MQ]
    U[User constraints<br/>k, balance, together] -.-> I
    I --> J[9. Minimum-cut baseline<br/>same GA, MCC fitness]
    J --> K[10. Compare and report]
```

1. **Fetch** a git URL or use a local folder (`test`, `third_party`, `build`, ... are skipped by default).
2. **Scan** sources with a brace/regex scanner after removing comments and strings: classes, namespaces, method bodies.
3. **Graph**: edge i -> j when class i uses class j, with kinds `call`, `new`, `type`, `inherit` and weights.
4. **Class time** t_A: lines of code, the source-level WCET schema of `cppwcet`, or measured times (`--times`).
5. **Absorbing DTMC**: `P(x->y) = calls(x,y) / fan-out(x)`; classes without outgoing calls are absorbing. With
   `F = (I-Q)^-1`, the entry row gives the expected number of visits of every class and its variance, i.e. the
   class's influence on a typical run.
6. **DET**: strongly connected components are merged and run sequentially; the condensed DAG is solved bottom-up.
   For a call from A to B: synchronous cost `DET(B)`; asynchronous cost `init + max(DET(B) + 2C - t1, 0)`, where
   `t1` is the time between the call and the first use of its result and `C` the one-way communication time.
   `DET(A) = t_A + sum_B n_AB * cost(A -> B)`.
7. **Speedup**: optimistic `T_seq / DET_opt` (each call picks its better mode, any number of processors) and, for a
   given partition, `T_seq / DET_partition` (a call between different modules is asynchronous).
8. **GA modularization**: a chromosome holds a module label per SCC node (at most `n/3` modules by default).
   Fitness MQ = sum over module pairs of the mean call speedup, weighted by expected calls. User constraints
   (module count, balanced module times, classes that must share a module, module size) are soft: violations become
   a piecewise-quadratic penalty whose sigma is recomputed each generation.
9. **Baseline**: the same GA with a minimum-communication-cost fitness (smallest cut), to test whether maximum
   concurrency beats MCC.
10. **Report**: modules, estimated speedups and CSV/JSON files.

## Usage

```bash
# graph + Markov only
python3 cppdep.py run https://github.com/user/repo.git -o out          # fetch + graph + markov
python3 cppdep.py graph /path/to/repo -o out --loop-bound 10           # graph.json with class times
python3 cppdep.py markov out/graph.json -o out --alpha 0.85

# distributability analysis and modularization
python3 cppdist.py /path/to/repo -o dist --entry Main --time-model wcet --gap 0.6 --comm 2 --kmax 5
python3 cppdist.py out/graph.json -o dist2 --k 3 --together A,B --balance 0.5
python3 cppdist.py out/graph.json -o dist3 --times measured_times.json   # {"Class": time, ...}
```

`cppdep` options: `--exclude a,b`, `--no-default-exclude`, `--weights call=1,type=1,new=1,inherit=1`,
`--loose-names`, `--loop-bound N`, `--dangling uniform|self`.

`cppdist` options: `--entry`, `--time-model loc|wcet|wcet-mean`, `--times`, `--tau`, `--comm`, `--init`, `--gap`,
`--kmin/--kmax/--k`, `--balance`, `--together A,B` (repeatable), `--max-classes`, `--max-time`, `--mq net|paper`,
`--unweighted`, `--pop`, `--gens`, `--seed`, `--no-ga`, `--no-baseline`.

## Outputs

| file | content |
|---|---|
| `graph.json`, `edges.csv`, `graph.dot` | classes (file, LOC, `wcet`, `wcet_mean`, loops) and weighted edges by kind |
| `markov_P.csv`, `markov_P_dense.csv`, `stationary.csv` | transition matrix (sparse and dense), stationary distribution, SCC ids |
| `classes.csv` | expected visits, variance, DET (sequential and optimistic), influence = visits x DET |
| `modules.csv` | module of each class, for the GA and the MCC baseline |
| `report.json`, `summary.txt` | entry class, T_seq, speedups, constraints distances, run parameters |

## What counts as an edge i -> j

- `type`: j appears as a member, parameter, local variable type or template argument
- `new`: `new j(...)` or a temporary `j(...)`
- `call`: `j::f(...)` or `var.f(...)` / `var->f(...)` where `var` has type j (also through `unique_ptr<j>`, `vector<j>`, ...)
- `inherit`: j is a base class of i

`cppdist` counts `call` and `new` as invocations. Out-of-class definitions `Foo::bar() {...}` are attributed to `Foo`.

## Source-level WCET (`cppwcet.py`)

A structural timing schema in abstract units: statement 1 (+2 per call token); sequence = sum; `if` = 1 + max of the
branches (mean variant: average); counted `for` = 1 + bound x (1 + body) + 1; `switch` = worst case; `try` = body +
worst handler. A class's time is the sum over its methods. Loops whose bound is not a literal use `--loop-bound`
(default 10) and are counted in `defaulted_loops`; on tinyxml2 and leveldb nearly all loops are data-dependent, so
that parameter matters. Classes without method bodies fall back to lines of code.

This is not hardware WCET (no binary, cache or pipeline model). For hardware bounds use aiT, OTAWA or Chronos and
pass the numbers with `--times`.

## Tests

```bash
python3 tests/test_cppdist.py     # DTMC, DET, GA constraints, end-to-end on sample/
python3 tests/test_cppwcet.py     # timing schema against hand-computed values
```

A Colab notebook that runs the unit tests and the real repositories (tinyxml2, leveldb, FTXUI) accompanies the repo
in the author's Drive.

## Observed behaviour (not a validation)

On tinyxml2 and leveldb with lines of code or the WCET schema as time, the optimistic speedup is only about 1.05 to
1.2, and the GA beats the minimum-cut baseline on leveldb but ties on the other repositories. Times are static
estimates, so these numbers show that the pipeline works, not the true speedup of those projects. Timing on
synthetic graphs: about 1 s for 1000 classes, 31 s for 3000, 191 s for 6000 (30 generations only).

## Limitations

- Regex/brace scanner, not a compiler front end. Planned: libclang for resolved calls.
- Free functions, `typedef`/`using` aliases and macros are ignored; virtual dispatch, function pointers and templates are not resolved.
- Weights and times are static estimates. Planned: perf/Callgrind import.
- The gap `t1` between a call and the first use of its result is a parameter (`--gap`); instruction re-ordering is not implemented.
- Several asynchronous calls from one class are costed independently (no overlap between them).
- Scale: dense linear algebra and an unseeded GA limit practical size to a few thousand classes; larger programs need sparse solvers and a coarse pre-clustering.
- The penalty curve and the MQ weighting are the author's reading of the method description.
