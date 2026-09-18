"""The RENDER stage: fill HTML + text templates.

Templates live one directory up in templates/. Both support the same
placeholders:
    {{title}} {{date}} {{sections_html}} / {{sections_text}}
plus per-subscriber placeholders ({{email}}, {{name}}, {{subscriber_id}} ...)
which the sender substitutes per recipient — so render the shared body here,
and let the sender do the per-recipient pass.
"""
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"


class EmailFormatter:
    def __init__(self, template_dir: Path | None = None):
        self.template_dir = Path(template_dir or TEMPLATE_DIR)

    def _load(self, name: str) -> str:
        return (self.template_dir / name).read_text(encoding="utf-8")

    def format(self, title: str, sections: Dict[str, Any],
               date: datetime) -> Dict[str, str]:
        date_str = date.strftime("%A, %B %d, %Y")
        return {
            "html": self._render_html(title, sections, date_str),
            "text": self._render_text(title, sections, date_str),
        }

    # -- HTML -------------------------------------------------------------

    def _render_html(self, title, sections, date_str) -> str:
        section_blocks = []
        for section_id, section in sections.items():
            items = section.get("items", [])
            if section.get("error"):
                block = (f'<h2>{section["title"]}</h2>'
                         f'<p class="error">Section unavailable.</p>')
            else:
                rows = "\n".join(
                    f'<div class="item"><h3>{self._esc(i.get("headline", ""))}</h3>'
                    f'<p>{self._esc(i.get("summary", ""))}</p>'
                    + (f'<p><a href="{self._esc(i["link"])}">Read more</a></p>'
                       if i.get("link") else "")
                    + "</div>"
                    for i in items
                ) or '<p class="empty">Nothing today.</p>'
                block = f'<h2>{self._esc(section["title"])}</h2>\n{rows}'
            section_blocks.append(f'<div class="section">{block}</div>')

        return (self._load("digest_email.html")
                .replace("{{title}}", self._esc(title))
                .replace("{{date}}", date_str)
                .replace("{{sections_html}}", "\n".join(section_blocks)))

    # -- text -------------------------------------------------------------

    def _render_text(self, title, sections, date_str) -> str:
        lines = [title, date_str, "=" * 60, ""]
        for section in sections.values():
            lines.append(section["title"].upper())
            lines.append("-" * 40)
            if section.get("error"):
                lines.append("[section unavailable]")
            for i in section.get("items", []):
                lines.append(f"* {i.get('headline', '')}")
                if i.get("summary"):
                    lines.append(f"  {i['summary']}")
                if i.get("link"):
                    lines.append(f"  {i['link']}")
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _esc(text: str) -> str:
        return (text.replace("&", "&amp;").replace("<", "&lt;")
                    .replace(">", "&gt;").replace('"', "&quot;"))
