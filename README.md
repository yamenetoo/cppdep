<p align="center"><img src="docs/logo-wordmark.svg" alt="cppdep logo" width="220"></p>

# cppdep

**Find the parts of a C++ program that can run in parallel, and estimate what that would save.**

cppdep turns a C++ repository into a class dependency graph, models a typical run as a Markov chain, estimates the
execution time with and without distribution, and searches for a module partition with a genetic algorithm. The goal
is a shorter **run time** of the program, not a shorter build time.

Three small tools, Python 3 standard library only:

| tool | what it does |
|---|---|
| `cppdep.py` | fetches a repo, builds the class graph (edge i -> j means class i uses class j), Markov matrix and stationary distribution |
| `cppwcet.py` | estimates the execution time of each class from its source (timing schema, WCET style) |
| `cppdist.py` | absorbing Markov chain, distributed execution time (DET), speedup, GA modularization, minimum-cut baseline |

## Quick start

```bash
git clone https://github.com/yamenetoo/cppdep && cd cppdep

# 1. class graph and Markov model of any C++ repo (URL or folder)
python3 cppdep.py run https://github.com/leethomason/tinyxml2.git -o out

# 2. is it worth distributing, and how? (reads the repo or out/graph.json)
python3 cppdist.py out/graph.json -o dist --entry tinyxml2::XMLDocument --time-model wcet --gap 0.6

# 3. read the answer
cat dist/summary.txt
```

Try it first on the bundled project: `python3 cppdist.py sample/src -o dist_sample`.

## Validate on the bundled example

From the repository root, run the included assertion-based checks:

```bash
python3 tests/test_cppdist.py
python3 tests/test_cppwcet.py
```

The [sample C++ project](sample/src/) is a local starting point that avoids fetching an external repository. Inspect the generated graph and report before interpreting the speedup estimate. Static timing estimates are not measured runtime or certified worst-case execution-time bounds.

## How it works

![Pipeline overview](docs/img/01-overview.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["1. Fetch repository"] --> B["2. Scan C++ sources"]
    B --> C["3. Class dependency graph<br/>edge i to j, call counts"]
    C --> D["4. Class time t_A<br/>LOC, WCET schema or measured"]
    M["Measured times<br/>perf via --times"] -.-> D
    D --> E["5. Absorbing Markov chain<br/>P, expected visits, variance"]
    E --> F["6. SCC merge and DET<br/>sync or async per call"]
    F --> G["7. Optimistic speedup<br/>T_seq / DET_opt"]
    G --> H{"Worth distributing?"}
    H -- no --> S["Keep sequential"]
    H -- yes --> I["8. GA modularization<br/>max-concurrency fitness MQ"]
    U["User constraints<br/>k, balance, together"] -.-> I
    I --> J["9. Minimum-cut baseline<br/>same GA, MCC fitness"]
    J --> K["10. Compare and report"]
    classDef dep fill:#E1F5EE,stroke:#0F6E56,color:#04342C
    classDef wcet fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef dist fill:#FAECE7,stroke:#993C1D,color:#4A1B0C
    classDef side fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
    class A,B,C dep
    class D wcet
    class E,F,G,I,J dist
    class M,U,S,K,H side
```

</details>

1. **Fetch and scan.** A brace/regex scanner (comments and strings removed) finds classes, namespaces and method bodies.
2. **Graph.** Edge i -> j when class i uses class j. Kinds: `call`, `new`, `type`, `inherit`, each with a weight.
3. **Class time `t_A`.** Lines of code, the WCET timing schema of `cppwcet`, or measured times (`--times`).
4. **Absorbing Markov chain.** `P(x->y) = calls(x,y) / fan-out(x)`; classes without outgoing calls are absorbing. From
   `F = (I-Q)^-1` the entry row gives the expected visits of every class and their variance, which is the class's
   influence on a typical run.
5. **DET.** Cycles (SCCs) are merged and run sequentially; the condensed DAG is solved bottom-up. A call from A to B costs
   `DET(B)` if synchronous, or `init + max(DET(B) + 2C - t1, 0)` if asynchronous, where `t1` is the time between the call
   and the first use of its result and `C` the one-way communication time. `DET(A) = t_A + sum_B n_AB * cost(A -> B)`.
6. **Speedup.** Optimistic: `T_seq / DET_opt` (every call picks its better mode, any number of processors). For a
   partition: `T_seq / DET_partition` (a call between modules is asynchronous).
7. **GA modularization.** A chromosome holds one module label per SCC node (at most `n/3` modules by default). Fitness
   MQ is the sum over module pairs of the mean call speedup, weighted by expected calls. User constraints are soft and
   become a piecewise-quadratic penalty whose sigma is recomputed each generation.
8. **Baseline.** The same GA with a minimum-communication-cost fitness, to test whether maximum concurrency beats MCC.

More diagrams (graph building, name resolution, timing schema, Markov chain, DET, GA, constraints, choosing the time
model, from result to code): [docs/flowcharts.md](docs/flowcharts.md).

## Usage

```bash
# graph and Markov only
python3 cppdep.py run URL_OR_FOLDER -o out                  # fetch + graph + markov
python3 cppdep.py graph /path/to/repo -o out --loop-bound 10
python3 cppdep.py markov out/graph.json -o out --alpha 0.85

# distributability and modularization
python3 cppdist.py /path/to/repo -o dist --entry Main --time-model wcet --gap 0.6 --comm 2 --kmax 5
python3 cppdist.py out/graph.json -o dist2 --k 3 --together A,B --balance 0.5
python3 cppdist.py out/graph.json -o dist3 --times times.json      # {"Class": time, ...} from perf
```

`cppdep`: `--exclude a,b`, `--no-default-exclude`, `--weights call=1,type=1,new=1,inherit=1`, `--loose-names`,
`--loop-bound N`, `--dangling uniform|self`. The folders `test`, `third_party`, `build`, ... are skipped by default.

`cppdist`: `--entry`, `--time-model loc|wcet|wcet-mean`, `--times`, `--tau`, `--comm`, `--init`, `--gap`,
`--kmin/--kmax/--k`, `--balance`, `--together A,B` (repeatable), `--max-classes`, `--max-time`, `--mq net|paper`,
`--unweighted`, `--pop`, `--gens`, `--seed`, `--no-ga`, `--no-baseline`.

## Outputs

| file | content |
|---|---|
| `graph.json`, `edges.csv`, `graph.dot` | classes (file, LOC, `wcet`, `wcet_mean`, loops) and weighted edges by kind |
| `markov_P.csv`, `markov_P_dense.csv`, `stationary.csv` | transition matrix (sparse and dense), stationary distribution, SCC ids |
| `classes.csv` | expected visits, variance, DET (sequential and optimistic), influence = visits x DET |
| `modules.csv` | module of each class, for the GA and for the MCC baseline |
| `report.json`, `summary.txt` | entry class, T_seq, speedups, constraint distances, run parameters |

## Edges

- `type`: j appears as a member, parameter, local variable type or template argument
- `new`: `new j(...)` or a temporary `j(...)`
- `call`: `j::f(...)` or `var.f(...)` / `var->f(...)` where `var` has type j (also through `unique_ptr<j>`, `vector<j>`, ...)
- `inherit`: j is a base class of i

`cppdist` counts `call` and `new` as invocations. Out-of-class definitions `Foo::bar() {...}` belong to `Foo`.

## Execution-time estimates (`cppwcet.py`)

A structural timing schema in abstract units: statement 1 (+2 per call token); sequence = sum; `if` = 1 + max of the
branches (`wcet-mean`: average); counted `for` = 1 + bound x (1 + body) + 1; `switch` = worst case; `try` = body + worst
handler. A class's time is the sum over its methods. Loops whose bound is not a literal use `--loop-bound` (default 10)
and are counted in `defaulted_loops`; on tinyxml2 and leveldb nearly all loops are data-dependent, so that parameter
matters. Classes without method bodies fall back to lines of code.

This is not hardware WCET (no binary, cache or pipeline model). For hardware bounds use aiT, OTAWA or Chronos, or
measure with perf or Callgrind, and pass the numbers with `--times`.

## Tests

```bash
python3 tests/test_cppdist.py     # DTMC, DET, GA constraints, end-to-end on sample/
python3 tests/test_cppwcet.py     # timing schema against hand-computed values
```

A Colab notebook that runs these and the real repositories (tinyxml2, leveldb, FTXUI) is kept in the author's Drive.

## What to expect

With lines of code or the WCET schema as time, the optimistic speedup on tinyxml2 and leveldb is only about 1.05 to 1.2,
and the GA beats the minimum-cut baseline on leveldb but ties on the others. Times are static estimates, so these
numbers show that the pipeline works, not the true speedup of those projects; measured times are needed for that.
On synthetic graphs `cppdist` takes about 1 s for 1000 classes, 31 s for 3000 and 191 s for 6000 (30 generations).

## Limitations

- Regex/brace scanner, not a compiler front end. Planned: libclang for resolved calls.
- Free functions, `typedef`/`using` aliases and macros are ignored; virtual dispatch, function pointers and templates are not resolved.
- Weights and times are static estimates. Planned: perf/Callgrind import.
- The gap `t1` between a call and the first use of its result is a parameter (`--gap`); instruction re-ordering is not implemented.
- Several asynchronous calls from one class are costed independently (no overlap between them).
- Scale: dense linear algebra and an unseeded GA limit practical size to a few thousand classes; larger programs need sparse solvers and a coarse pre-clustering.
- The penalty curve and the MQ weighting are the author's reading of the method description.

## Related modularization research

- [sbmmod](https://github.com/yamenetoo/sbmmod) — Statistical module discovery with a degree-corrected stochastic block model.
- [CodeAnalyzer](https://github.com/yamenetoo/CodeAnalyzer) — C++ class scanning and timing experiments.
- [AEMT-OSCP](https://github.com/yamenetoo/AEMT-OSCP) — Proposed evolutionary modularization architecture.

If this software helps your research or teaching, consider starring the relevant repository and citing the applicable work.
