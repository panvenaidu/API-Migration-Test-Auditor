"""Find removed response fields by comparing two versions of an API's own description files.

compare.py     lists what the newer file no longer has, and how that fits the change notes
draft_rule.py  turns one removed field into a draft rule, and records a person's approval

Nothing here uses AI, and no draft is used by the other modules before a person approves it.
"""
