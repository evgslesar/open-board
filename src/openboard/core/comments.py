from __future__ import annotations

import re

from markupsafe import Markup, escape


def render_comment_body(body: str, members: list[dict] | None = None) -> Markup:
    if not body:
        return Markup("")
    text = str(escape(body))
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(
        r"`(.+?)`",
        r'<code class="px-1 py-0.5 bg-slate-100 rounded text-xs font-mono">\1</code>',
        text,
    )
    if members:
        for member in members:
            name = member["name"]
            email_key = member["email"].split("@")[0]
            name_key = name.replace(" ", "")
            for token in (name_key, email_key, name):
                pattern = re.compile(re.escape("@" + token) + r"(?=\s|$|[.,!?])", re.IGNORECASE)
                replacement = f'<span class="text-primary font-medium">@{escape(name)}</span>'
                text = pattern.sub(replacement, text)
    return Markup(text.replace("\n", "<br>\n"))
