"""Title casing for posts."""

# Words title casing must not change (UCFPD, McCulloch), from the database's title_words table
# (ucfcrimes_db). main() loads them with the reports; see set_title_words.
_title_words: dict[str, str] = {}


def set_title_words(words: dict[str, str]) -> None:
    global _title_words
    _title_words = dict(words)


def titlize(title: str) -> str:
    return " ".join(_title_words.get(token.upper(), token.title()) for token in title.split())
