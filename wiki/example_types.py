"""Opt-in example. Add wiki.example_types to PROJECTWIKI_ENTRY_TYPES to enable."""

from .entry_types import Attribute, EntryType

ENTRY_TYPES = (
    EntryType(
        "archive.document",
        1,
        "馆藏文献",
        (
            Attribute("collection", "馆藏机构", required=True),
            Attribute("reference", "索书号", max_length=80),
        ),
    ),
)
