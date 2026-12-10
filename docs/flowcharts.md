# Flowcharts

Each diagram is a PNG image (always visible); the Mermaid source is folded under it.

1. [Pipeline overview](#1-pipeline-overview)
2. [Files and data flow](#2-files-and-data-flow)
3. [cppdep: building the class graph](#3-cppdep-building-the-class-graph)
4. [cppdep: resolving a name to a class](#4-cppdep-resolving-a-name-to-a-class)
5. [cppwcet: timing schema](#5-cppwcet-timing-schema)
6. [cppdist: absorbing Markov chain](#6-cppdist-absorbing-markov-chain)
7. [cppdist: distributed execution time (DET)](#7-cppdist-distributed-execution-time-det)
8. [cppdist: genetic algorithm](#8-cppdist-genetic-algorithm)
9. [cppdist: constraints and penalty](#9-cppdist-constraints-and-penalty)
10. [Choosing the time model](#10-choosing-the-time-model)
11. [From result to parallel code](#11-from-result-to-parallel-code)

## 1. Pipeline overview

![overview](img/01-overview.png)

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

## 2. Files and data flow

![files data flow](img/02-files-data-flow.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart LR
    R[("C++ repository")] --> P["cppdep.py graph"]
    P --> GJ["graph.json<br/>nodes with loc and wcet, edges by kind"]
    P --> ED["edges.csv, graph.dot"]
    W["cppwcet.py"] -. "class_costs" .-> P
    GJ --> MK["cppdep.py markov"]
    MK --> MP["markov_P.csv, markov_P_dense.csv, stationary.csv"]
    GJ --> DS["cppdist.py"]
    T["times.json<br/>measured, optional"] -.-> DS
    DS --> CL["classes.csv<br/>visits, variance, DET, influence"]
    DS --> MD["modules.csv<br/>GA and MCC partitions"]
    DS --> RP["report.json, summary.txt"]
```

</details>

## 3. cppdep: building the class graph

![cppdep graph building](img/03-cppdep-graph-building.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["List sources<br/>.h .hpp .cpp ..., skip test, build, third_party"] --> B["Strip comments, strings and preprocessor lines"]
    B --> C["Walk braces with a stack"]
    C --> D{"Block kind"}
    D -- namespace --> E["Push namespace name"]
    D -- "class or struct" --> F["Record qualified name, bases, body slice"]
    D -- "out-of-class method Foo::bar" --> G["Record owner and body"]
    D -- other --> H["Skip"]
    F --> I["Remove nested class bodies from the slice"]
    G --> J["Attach body to its class by namespace search"]
    I --> K["Per class: inheritance, type mentions, new, static calls"]
    J --> K
    K --> L["Find typed variables: T x, unique_ptr of T, vector of T"]
    L --> M["Count var.f and var->f calls"]
    M --> N["Resolve every name to a class (diagram 4)"]
    N --> O["Edges by kind: call, type, new, inherit"]
    O --> P["Weights, loc, WCET per node"]
    P --> Q["graph.json, edges.csv, graph.dot"]
```

</details>

## 4. cppdep: resolving a name to a class

![cppdep name resolution](img/04-cppdep-name-resolution.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Token seen inside class X"] --> B{"Qualified with ::?"}
    B -- yes --> C["Match the longest qualified suffix among known classes"]
    B -- no --> D["Collect all classes with that simple name"]
    D --> E{"Strict visibility on?"}
    E -- yes --> F["Keep candidates whose parent namespace is global, X's own scope or an enclosing scope of X"]
    E -- no --> G["Keep all candidates, shared weight"]
    F --> H{"Any candidate left?"}
    G --> H
    C --> H
    H -- no --> I["Ignore the token"]
    H -- one --> J["Add edge X to that class"]
    H -- several --> K["Split the weight equally"]
    K --> J
    J --> L{"Same class as X?"}
    L -- yes --> I
    L -- no --> M["Count it in the edge kind"]
```

</details>

## 5. cppwcet: timing schema

![cppwcet timing schema](img/05-cppwcet-timing-schema.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Class bodies and out-of-class method bodies"] --> B["Split in-class text into method bodies"]
    B --> C["Parse each body into statements and blocks"]
    C --> D{"Node type"}
    D -- statement --> E["1 + 2 per call token"]
    D -- sequence --> F["Sum of the parts"]
    D -- "if / else" --> G["1 + max of branches<br/>mean variant: average"]
    D -- "for / while / do" --> H{"Literal bound?"}
    D -- switch --> I["1 + worst case body"]
    D -- try --> J["Body + worst handler"]
    H -- yes --> K["bound x body"]
    H -- no --> L["Use --loop-bound<br/>count as defaulted"]
    E --> M["Method cost"]
    F --> M
    G --> M
    K --> M
    L --> M
    I --> M
    J --> M
    M --> N["Class time = sum over methods"]
    N --> O{"Class has method bodies?"}
    O -- yes --> P["wcet and wcet_mean in graph.json"]
    O -- no --> Q["cppdist falls back to lines of code"]
```

</details>

## 6. cppdist: absorbing Markov chain

![cppdist markov chain](img/06-cppdist-markov-chain.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Call and new counts n_xy"] --> B["Keep classes reachable from the entry"]
    B --> C["P_xy = n_xy / fan-out of x"]
    C --> D{"Row empty?"}
    D -- yes --> E["Absorbing state"]
    D -- no --> F["Transient state"]
    F --> G{"Can it reach an absorbing state?"}
    G -- no --> H["Add virtual exit, probability eps"]
    G -- yes --> I["Keep row"]
    H --> J["Q = transient to transient block"]
    I --> J
    J --> K["F = inverse of I minus Q"]
    K --> L{"Transient states up to 250?"}
    L -- yes --> M["Visits m and variance from F"]
    L -- no --> N["Visits only, solve one linear system"]
    E --> O["Visits of absorbing state = absorption probability"]
    M --> P["classes.csv"]
    N --> P
    O --> P
```

</details>

## 7. cppdist: distributed execution time (DET)

![cppdist det](img/07-cppdist-det.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Tarjan SCC on the class graph"] --> B["Merge every cycle into one node, run sequentially"]
    B --> C["Component order: callees first"]
    C --> D["Take next component X"]
    D --> E["t_X = sum of its class times<br/>t1 = gap x t_X / number of calls"]
    E --> F["For each callee Y of X with count n"]
    F --> G["sync = DET(Y)"]
    F --> H["async = init + max of DET(Y) + 2C - t1, 0"]
    G --> I{"Mode"}
    H --> I
    I -- seq --> J["use sync"]
    I -- opt --> K["use the smaller"]
    I -- part --> L{"Same module?"}
    L -- yes --> J
    L -- no --> M["use async"]
    J --> N["DET(X) = t_X + sum of n x cost"]
    K --> N
    M --> N
    N --> O{"More components?"}
    O -- yes --> D
    O -- no --> P["Speedup = DET_seq(entry) / DET_mode(entry)"]
```

</details>

## 8. cppdist: genetic algorithm

![cppdist genetic algorithm](img/08-cppdist-genetic-algorithm.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Genes = reachable SCC nodes<br/>k_max = max of 2 and n/3"] --> B["Random population of module labels"]
    B --> D["Evaluate each individual<br/>MQ: sum over module pairs of weighted mean call speedup<br/>MCC: minus cut weight"]
    D --> E["Penalties from constraint distances (diagram 9)<br/>fitness = objective minus penalties"]
    E --> H["Keep the two best individuals"]
    H --> I["Fill the population<br/>tournament of 3, one-point crossover 0.8,<br/>mutation: random relabel or merge two modules"]
    I --> M{"Generations done?"}
    M -- no --> D
    M -- yes --> N["Best individual<br/>feasible flag, distances, speedup from DET"]
```

</details>

## 9. cppdist: constraints and penalty

![cppdist constraints penalty](img/09-cppdist-constraints-penalty.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Partition S"] --> B["Modules: distance outside k_min..k_max"]
    A --> C["Balance: module time deviation above the allowed fraction"]
    A --> D["Together: moves needed to put listed classes in one module"]
    A --> E["Max classes or max time per module: excess"]
    B --> F["Distance d per constraint"]
    C --> F
    D --> F
    E --> F
    F --> G["sigma = standard deviation of d over the population"]
    G --> H["u = d / 3 sigma, capped at 1"]
    H --> I{"u up to 0.5?"}
    I -- yes --> J["penalty = 2 u squared"]
    I -- no --> K["penalty = 1 - 2 (1-u) squared"]
    J --> L["Scaled by the best objective value, subtracted from fitness"]
    K --> L
```

</details>

## 10. Choosing the time model

![choosing time model](img/10-choosing-time-model.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["Need class times t_A"] --> B{"Can you run the program on representative input?"}
    B -- yes --> C["Profile with perf or Callgrind"]
    C --> D["Sum self time per class"]
    D --> E["Pass as --times times.json"]
    B -- no --> F{"Are method bodies available?"}
    F -- yes --> G["--time-model wcet<br/>set --loop-bound for data-dependent loops"]
    F -- no --> H["--time-model loc, a rough proxy"]
    G --> I{"Need an average instead of worst case?"}
    I -- yes --> J["--time-model wcet-mean"]
    I -- no --> K["Keep wcet"]
    E --> L["Measure C and init on the target system"]
    J --> L
    K --> L
    H --> L
    L --> M["Run cppdist"]
```

</details>

## 11. From result to parallel code

![result to parallel code](img/11-result-to-parallel-code.png)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TD
    A["modules.csv and report.json"] --> B{"Optimistic speedup high enough?"}
    B -- no --> Z["Do not distribute"]
    B -- yes --> C["Check the partition: feasible flag, speedup, cut calls"]
    C --> D["Compare with the MCC baseline"]
    D --> E["Inspect classes.csv: high influence classes first"]
    E --> F["Shared state or data races between modules?"]
    F -- yes --> G["Merge those classes with --together or redesign"]
    G --> M["Run cppdist again"]
    F -- no --> H["Make calls between modules asynchronous"]
    H --> I["Move call earlier and use later where dependencies allow"]
    I --> J["Measure the real speedup"]
    J --> K{"Matches the estimate?"}
    K -- yes --> L["Done"]
    K -- no --> N["Replace estimates by measured times"]
    N --> M
```

</details>
