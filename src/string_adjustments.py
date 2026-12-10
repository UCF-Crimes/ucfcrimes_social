"""Report title and emoji formatting from the UCF Crimes monorepo."""

import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=2)
def read_lookup(name: str):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def titlize(title: str) -> str:
    exceptions = read_lookup("title_exceptions.json")
    return " ".join(exceptions.get(token, token.title()) for token in title.split())
