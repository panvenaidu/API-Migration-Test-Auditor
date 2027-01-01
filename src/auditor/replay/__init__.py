"""Run one test with a controlled response change. Produces Run records.

case.py       reads a reviewed case and prepares its pinned inputs, with network access
container.py  runs one command in an isolated container, without network access
probe.py      runs inside the container and proves the isolation holds
runner.py     runs every step of a case and compares it with the expected result

A case changes the fake API answer in one of three ways:

replay.py        a pytest plugin in the case folder, for HTTPX fakes (Plotroom)
http_answers.py  a pytest plugin for any HTTPX mock transport, told what to match by the case
fake_answer.py   wraps one reviewed dictionary in the test file with auditor_wrap.py
"""
