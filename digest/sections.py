"""Section selectors: the COLLECT stage.

One selector per digest section. A selector owns its data source (SQL query,
API call, file read, queue poll) and returns a list of plain dicts. The
formatter renders whatever keys the items carry — keep them flat and
template-friendly.
"""
from typing import Any, Dict, List


class SectionSelector:
    """Contract for one digest section."""

    section_id = "base"        # key in the digest dict
    section_title = "Section"  # human title in the email

    def select(self) -> List[Dict[str, Any]]:
        """Return the section's items, most important first."""
        raise NotImplementedError


class ExampleSection(SectionSelector):
    section_id = "highlights"
    section_title = "Highlights"

    def select(self) -> List[Dict[str, Any]]:
        # Replace with your data source: DB query, API call, file read.
        return [
            {
                "headline": "Your first section is working",
                "summary": "Subclass SectionSelector, implement select(), and "
                           "register it in get_selectors() in pipeline.py.",
                "link": "https://example.com/docs",
            },
            {
                "headline": "Items are flat dicts",
                "summary": "The template loops them. Add keys, then use them "
                           "in templates/digest_email.html.",
                "link": "https://example.com/templates",
            },
        ]
