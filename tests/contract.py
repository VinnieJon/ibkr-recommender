"""Reading a data-model contract: the SQL a schema version must contain, statement for statement.

Shared by the contract tests of Iter 4 and Iter 6, so the two cannot read a contract differently.
"""

from __future__ import annotations

import re
from pathlib import Path


def normalised(sql: str) -> list[str]:
    """Statements without comments, whitespace collapsed: what must match, and nothing else."""
    without_comments = re.sub(r"--[^\n]*", "", sql)
    statements = (" ".join(s.split()) for s in without_comments.split(";"))
    return [s for s in statements if s]


def contract_sql(contract: Path, heading: str) -> str:
    """Every ```sql block of one ``## `` section of a contract, in order."""
    text = contract.read_text(encoding="utf-8")
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    section = text[start : end if end != -1 else len(text)]
    return "\n".join(re.findall(r"```sql\n(.*?)```", section, re.S))
