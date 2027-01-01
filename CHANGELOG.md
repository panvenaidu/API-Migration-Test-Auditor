# Changelog

## 0.1.0 (unreleased)

### Changed

- `audit` and `discover` say when a scan is incomplete: they name the files and folders that could not be read and end with exit code 4 instead of 0.
- `discover --summary` saves how much was read and what was skipped.
- Downloading, unpacking and scanning stop after a time limit.
- MIT license.

### Fixed

- A specially made folder name in a project could make the replay container mount a folder of your computer.
- Requests to the local AI service ignore proxy settings.
- Control characters from a project or a test are written out instead of being sent to the terminal.
- A project download that ends on an address without https is refused.
- A damaged candidate file is reported in one sentence.
- The detector avoids repeated work when a project has many mock responses.
