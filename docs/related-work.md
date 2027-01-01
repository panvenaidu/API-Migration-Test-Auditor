# Other tools and research

**How this was compared:** from each tool's own documentation and each paper's abstract or text, read in December 2026. **None of these tools was installed or run,** so this compares what they say they do, not how well. They may have changed since.

## What this project does

> We take one documented API change, find an existing test whose fake response still has the old field, and run that test with and without the field. This shows if the passing test hides a failure.

None of the parts is new. Comparing API descriptions, finding old fake responses, changing a response to see what breaks and running tests in containers all exist. We found no tool that joins them for a test that **passes**, which does not mean there is none.

## Tools

| Tool | What it does | Runs the app's tests? | Needs | Difference |
|---|---|---|---|---|
| [Pact](https://docs.pact.io/getting_started/how_pact_works) | The app's test writes a contract: the requests it sends, and the fields it needs back. The API's side then checks its real answers against it | Yes | The API's owner has to run that check | We need nothing from the API's owner. If the contract holds this request and this field, and the owner runs the check for the new version, the check should fail and warn them. A field that is not in the contract is not checked |
| [MockServer, drift detection](https://www.mock-server.com/mock_server/drift_detection.html) | Compares its fake responses with real ones, and reports added, removed and changed fields | Not by itself. It compares while requests pass through it | Real answers for the same requests | It can notice a removed field without knowing the change. We need no real answer: we start from GitHub's published change, and show what it does to a test |
| [MockDoctor](https://github.com/kumarsourav12/MockDoctor) | Compares ReadyAPI fakes with an API file or a contract in JSON | No | ReadyAPI files, and an API file or a contract in JSON | We read fakes inside Python tests, and run the test |
| [MockGuard](https://github.com/AvivnOS/mockguard) | Compares Python mocks with the real function: its name, arguments and return type | Not needed. It reads the code, and can also watch a pytest run | The real Python function | It looks for the same kind of problem, inside Python code. We compare with the answer of a web API |
| [Patchwright](https://github.com/AdityaJaiswal440/Self-Maintaining-APIs) | Moves Python code to a new OpenAI or Stripe version, then runs the tests before and after | Yes, in a container | A description of the change | The closest one we found. Its page names the same problem: tests with old mocks can pass on broken code. It repairs the app's code, checks the result against the API's description, and has its own step that says if an old mock is behind a failing test. Its page calls it an early version. We change no app code. We take the field out of the fake response and look if the test notices |
| [oasdiff](https://github.com/oasdiff/oasdiff/blob/main/docs/BREAKING-CHANGES.md) | Lists breaking changes between two API files | No | Two API files | It does this for far more kinds of change than we do. It does not look at an app |
| [OpenAPI-Pact-Comparator](https://github.com/pactflow/openapi-pact-comparator) | Checks if a Pact contract fits an API file | No | Both files | We need no contract. If a project has one, this check needs no help from the API's owner, as long as the API file is public |

**When another tool is the better choice**

- Both sides belong to you: contract tests, such as Pact, are made for this. They help if each important request and field is in the contract, and if the API's side runs the check before each release.
- You can call the real API while testing: compare your fakes with real answers, as MockServer does.
- You own the API, and want to know what you break: use oasdiff.

## Research

| Work | What it found | Why it matters here |
|---|---|---|
| Espinha, Zaidman and Gross, [Web API Fragility](https://arxiv.org/abs/1407.4266), 2014 | They changed the API answers of 48 Android apps. When fields were removed, 10 apps crashed. Others failed without a message, but the paper is not clear about how many: its text says 6 of 48, its table IV says 42 | A similar idea to our replay, for running apps instead of tests. Removed fields can do harm, sometimes without a message |
| Yasmin, Tian and Yang, [Deprecation of RESTful APIs](https://arxiv.org/abs/2008.12808), 2020 | Studied 2,224 API files of 1,368 APIs, and found several severe problems in how old parts are marked and removed | The announcement of a change can have gaps. We compare the file with the notes |
| Lercher and others, [Microservice API Evolution in Practice](https://arxiv.org/abs/2311.08175), 2023 | 17 interviews in 11 companies. Finding out what a change affects is one of six challenges, and the authors suggest to automate it | This is the question that we try to answer for tests |
| Spadini and others, [Mock objects for testing Java systems](https://doi.org/10.1007/s10664-018-9663-0), 2018 | Looked at more than 2,000 dependencies of tests in 4 systems, some mocked and some not. Developers say that it is hard to keep a mock behaving like the real thing | This is the cause of the problem that we look for |
| Hora and Robbes, [Over-mocked tests by coding agents](https://arxiv.org/abs/2602.00409), 2026 | 36% of the test commits by coding agents add mocks, against 26% for others | Our guess, not their finding: more mocks can mean more outdated ones |
| Monce and others, [Compatibility testing with snapshots](https://arxiv.org/abs/2507.20814), 2025 | Records how an app talks to a library, and compares the records after an update. Tried on a few pairs, with made-up breaking changes | Near to our idea, for Java libraries instead of web APIs |
| Raj, Baudry and Costa, [BreakGuard](https://arxiv.org/abs/2608.20167), 2026 | AI writes new tests to notice breaking library updates. With the best of the settings they tried, it noticed 27 of 89 real ones | We use the tests that exist, and no AI for the answer |

**The gap we work in:** the studies suggest that a removed field can fail without a message, and that a fake is hard to keep true. The tools above check contracts, fakes or code. We found none that takes a passing test and shows if it would notice one published change. That is the question here. Our answer is small so far: one API, removed fields, Python, and known bugs about one field.
