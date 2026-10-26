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
        # Map every accepted mention token (lowercased) to its member's display
        # name, then highlight all mentions in a single pass. A single pass
        # avoids re-matching inside already inserted <span> markup, and a
        # callable replacement avoids re.sub interpreting backslashes or group
        # references contained in user names.
        tokens: dict[str, str] = {}
        for member in members:
            name = member.get("name") or ""
            email_key = (member.get("email") or "").split("@")[0]
            for token in (name.replace(" ", ""), email_key, name):
                if token:
                    # Match against the escaped form, as the text is escaped.
                    tokens.setdefault(str(escape(token)).lower(), name)
        if tokens:
            alternatives = "|".join(
                re.escape(t) for t in sorted(tokens, key=len, reverse=True)
            )
            pattern = re.compile(
                r"@(" + alternatives + r")(?=\s|$|[.,!?])", re.IGNORECASE
            )

            def _highlight(match: re.Match) -> str:
                name = tokens[match.group(1).lower()]
                return f'<span class="text-primary font-medium">@{escape(name)}</span>'

            text = pattern.sub(_highlight, text)
    return Markup(text.replace("\n", "<br>\n"))
