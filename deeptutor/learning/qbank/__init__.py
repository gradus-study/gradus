"""Question bank: storage and the in-process select API.

``store`` owns ``<admin workspace>/question_bank/qb.sqlite3``; ``service`` selects visible, answer-free items and maps
one to a ``PendingQuestion``. Table names are ``qb_*``; the upstream ``notebook_entries`` / ``question_bank`` tool
(personal mistake book) is unrelated and untouched.
"""
# MIT-licensed project file (not derived from DeepTutor sources).
