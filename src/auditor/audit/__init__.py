"""The one path from a project to a report. Joins the other modules and decides nothing.

imports.py    finds the file that an import means
names.py      works out what each name in a test file stands for, by reading only
suggest.py    finds the tests that may use a fake answer, by reading only
draft.py      turns a candidate into a draft case, and an approved draft into a case
workspace.py  keeps the files of one audit, and says what each candidate is waiting for
run.py        the audit and approve commands

    project -> candidates -> drafts -> a person's approval -> replay -> findings -> report

No code from the project runs before a person approves the exact draft that will run.
"""
