# Architecture

## Data flow

Blue steps follow fixed rules in code. Yellow steps need a person. The green step is optional AI.

```mermaid
flowchart TD
    subgraph R["Rules: once per API version"]
        S["GitHub's API descriptions<br>old and new version"] --> C["Which response<br>fields are gone?"]
        N["GitHub's change notes"] --> D
        C --> D["Draft a rule"]
        D --> DP{"A person approves<br>the rule"}
    end
    subgraph F["Detection: nothing runs"]
        P["Project at one commit"] --> A["Read Python and JSON files"]
        A --> M["Find version, field read,<br>route and fake responses"]
        M --> K["Candidates:<br>tests to look at"]
    end
    DP --> M
    K --> H{"A person completes the draft<br>and approves one test"}
    subgraph X["Isolated container, 3 runs each"]
        O["Original"]
        CO["Control:<br>nothing removed"]
        CH["Change:<br>field removed"]
    end
    H --> O & CO & CH
    O & CO & CH --> V["Fixed rules compare the runs<br>and write the finding"]
    V --> E["Look up evidence:<br>note, code lines, runs"]
    E --> T["Fixed sentences"]
    E -.-> L["Local AI: what does the app<br>do with the field?"]
    L -.-> Q["Automatic check"]
    T --> W["HTML report"]
    Q -.-> W
    W --> J{"A person reviews"}

    classDef code fill:#dbeafe,stroke:#1d4ed8,color:#111
    classDef person fill:#fef3c7,stroke:#b45309,color:#111
    classDef ai fill:#dcfce7,stroke:#15803d,color:#111
    class S,N,C,D,P,A,M,K,O,CO,CH,V,E,T,Q,W code
    class DP,H,J person
    class L ai
```

| Question | Answered by | How |
|---|---|---|
| Which fields did the API remove? | Code, then a person | Compares two API descriptions. A person approves each rule |
| Which tests may be affected? | Code | [Static detection](detector-spec.md) |
| May this test run? | A person | `auditor approve` |
| What did the runs show? | Code | Fixed rules, below |
| Is it a bug? | A person | `auditor review` |

## The replay

The question is only: **what changes when the old field is gone?** Everything else stays the same.

| Run | Fake response | Why it is needed |
|---|---|---|
| Original | Untouched | Shows that the test works at all |
| Control | Passes through the tool, nothing removed | Shows that the tool does not break the test |
| Change | Passes through the tool, field removed | The answer |

Each runs three times. The tool counts how often the field was found: if it was never removed, a passing test proves nothing.

### Verdict rules

The first matching line wins ([`finding.py`](../src/auditor/replay/finding.py)).

| What the runs show | Answer |
|---|---|
| Runs of one step disagree | Inconclusive |
| The tool cannot replay a step | Not supported |
| A step is missing, stopped or ran fewer times | Inconclusive |
| The field was never found, or not equally often in control and change | Inconclusive |
| Original or control did not pass | Inconclusive |
| Without the field, the app made a new request that the fake refused | Inconclusive |
| The app received a response the tool could not check, or a copy of the field remained | Inconclusive |
| Change passed | No problem seen |
| Change failed for another reason than the accepted one | Inconclusive |
| Change failed for the accepted reason | Failure shown |

### Two kinds of fake response

- **HTTPX fakes.** A pytest plugin changes the response on its way to the app. It logs each request, so it can tell when the app asks for something new. A response that it cannot check (a stream, non-JSON text, a second transport) makes the result inconclusive.
- **Dictionary fakes.** The tool copies the test file and wraps that one dictionary. Control and change use the same altered file, and the altered line is saved as `wrapped.diff`. The wrapper cannot see requests.

Before running, the tool must find a path in the code from the fake response to the chosen test: imports, fixtures, setup methods and base classes. It reads code only, and refuses a test it cannot connect.

## Execution safety

Only a replay runs code from the audited project.

- No network, credentials, capabilities or writable input. One CPU, 1 GB of memory, 128 processes, and a small scratch space (plus Docker's usual `/dev/shm` and `/dev/mqueue`, which vanish with the container).
- A probe checks the network, user, file access, CPU, memory and process limits before every step. Nothing runs if the check fails.
- A run stops after two minutes or 20 MB of output. Ctrl-C removes the container.
- The container image, source archive and packages are pinned by digest. Only wheels with exact versions and hashes are installed, so no package setup code runs on the host.
- Archives are unpacked within limits on size, file count, header data and time. Links that point outside the project are left out; other unsafe entries stop the audit.

This suits code that a person has read. **It is not a sandbox for hostile code.** See [SECURITY.md](../SECURITY.md).

### Approval

An approval holds the digests of the draft, the candidate, the project archive and the package list. The replay works on a frozen copy of exactly those. One audit folder is used by one audit at a time (this lock does not exist on Windows).

## Records

Each stage passes a small JSON record to the next, so every step can be checked and repeated alone. The format is in [`records.py`](../src/auditor/records.py), with [examples](../examples/plotroom-483).

| Record | Holds |
|---|---|
| Rule | One removed field, the endpoints it left, and a citation of GitHub's note with its digest |
| Candidate | One test, the code lines behind the suspicion, and what is unknown |
| Run | One execution: outcome and how often the field was found |
| Finding | The answer, its evidence and limits. A person's review is kept separately. A finding never says "bug" |

## Code map

| `src/auditor/` | Role |
|---|---|
| `apifiles/` | Compares API descriptions and drafts rules |
| `discover/` | Static detection. Never runs the project |
| `audit/` | `audit`, `approve` and `review` |
| `replay/` | Containers, fake response adapters, verdict rules |
| `evidence/` | Evidence lookup, explanations, optional AI, search experiment |
| `reports/` | HTML report. Copies the verdict, never computes it |
| `archives.py` | Bounded download and unpacking |
| `cli.py`, `records.py`, `shipped.py` | Commands, record formats, bundled data |

No command uses `discover/rules.py`, `discover/sorter.py` or the search part of `evidence/search.py`; they serve tests and experiments.

## Design choices

| Choice | Instead of | Why, and the price |
|---|---|---|
| Deterministic verdicts | A model judging results | The same runs give the same answer. Some real bugs end as "inconclusive" |
| Human approval per test | Running everything found | Running unknown code is risky. It costs a person's time |
| Wrapping one dictionary | Editing each test by hand | Works across projects. The wrapper cannot check the request |
| Exact lookup of the change note | Search | The rule already names its note; search could only add errors |
| Static HTML report | A web app | No server, no scripts, no new dependency. Not interactive |
| Comparing API descriptions | A model reading change notes | Exact and repeatable. Depends on GitHub's files being right |

To see what was measured, read [results](results.md).
