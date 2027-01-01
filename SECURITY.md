# Security policy

## Reporting a vulnerability

Please do not open a public issue. Use **Security → Report a vulnerability** on this repository to send a private report. Include the version, the steps to reproduce and the effect. Use made-up projects and data in examples.

This is a personal project, so there is no guaranteed response time.

## Supported versions

Fixes go into the latest release.

## What the tool protects against

The auditor processes projects that other people control.

| Activity | Runs project code? | Protection |
|---|---|---|
| `discover`, and `audit` before approval | No | Files are only read and parsed. Downloads and archives have size, count and time limits; unsafe entries are refused or left out |
| Installing a replay's packages | No setup code | Only wheels with exact versions and hashes |
| `replay`, and `audit` after approval | **Yes** | A container with no network, credentials, capabilities or writable input, with CPU, memory and process limits, checked before each step. Time and output are limited while it runs |

## Limits

- **A container is not a security boundary for hostile code.** Approve a test only after reading the code it runs. Use a disposable machine if in doubt.
- There has been no external security audit.
- The test and the tool's helper run in the same Python process, so a hostile test could print false result lines.
- An audit folder from someone else can already hold an approval, and `auditor audit` then runs its test without asking. Only use audit folders you made.
- A specially made project can keep the tool busy for a while. The tool checks time limits between chunks of work. It allows 15 minutes for downloading, 2 for unpacking and 10 each for reading and finding candidates. Waiting for network headers or a blocking read can extend those times. Later steps may unpack the project again.
- `auditor replay` does not ask for approval. Run only case files you have read.
- Reports on your computer contain file paths, code lines and test names from the audited project, and the names and notes from approvals and reviews. Check before sharing them.
