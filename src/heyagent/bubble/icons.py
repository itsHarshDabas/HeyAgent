"""The line icons drawn inside the bubble: one per agent type, and the buttons. Original artwork, plain SVG.

`{ink}` is replaced with the icon color before rendering.
"""

from __future__ import annotations

_HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'

_MIC = ('<rect x="9" y="3" width="6" height="11" rx="3" fill="none" stroke="{ink}" stroke-width="2"/>'
        '<path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" fill="none" stroke="{ink}" stroke-width="2" '
        'stroke-linecap="round"/>')

ICONS = {
    # A rounded spark.
    "claude": '<path d="M12 4v16M4 12h16M6.3 6.3l11.4 11.4M17.7 6.3L6.3 17.7" fill="none" stroke="{ink}" '
              'stroke-width="2.4" stroke-linecap="round"/>',
    # A terminal prompt.
    "codex": '<path d="M5 7l5 5-5 5M12.5 17.5H19" fill="none" stroke="{ink}" stroke-width="2.4" '
             'stroke-linecap="round" stroke-linejoin="round"/>',
    # A four-point sparkle.
    "gemini": '<path d="M12 2.5c.7 5 4.5 8.8 9.5 9.5-5 .7-8.8 4.5-9.5 9.5-.7-5-4.5-8.8-9.5-9.5 5-.7 8.8-4.5 '
              '9.5-9.5z" fill="{ink}"/>',
    # Code brackets.
    "opencode": '<path d="M8 7l-5 5 5 5M16 7l5 5-5 5M13.5 5l-3 14" fill="none" stroke="{ink}" '
                'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>',
    # A K.
    "kilo": '<path d="M6.5 4v16M17.5 4.5L7.5 12l10 7.5" fill="none" stroke="{ink}" stroke-width="2.6" '
            'stroke-linecap="round" stroke-linejoin="round"/>',
    # A small robot.
    "cline": '<rect x="4.5" y="8" width="15" height="11.5" rx="3.5" fill="none" stroke="{ink}" stroke-width="2.2"/>'
             '<path d="M12 4.5V8M9.5 16.2h5" fill="none" stroke="{ink}" stroke-width="2.2" stroke-linecap="round"/>'
             '<circle cx="9" cy="12.6" r="1.3" fill="{ink}"/><circle cx="15" cy="12.6" r="1.3" fill="{ink}"/>',
    # Buttons.
    "mic": _MIC,
    "mic-off": _MIC + '<path d="M4 4l16 16" fill="none" stroke="{ink}" stroke-width="2" stroke-linecap="round"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="3" fill="{ink}"/>',
    "hangup": '<path d="M2.6 14.2c5.2-5.6 13.6-5.6 18.8 0 .5.5.5 1.2.1 1.7l-1.3 1.5c-.4.5-1 .6-1.6.3l-2.6-1.2c-.5-.2-.8-.7'
              '-.8-1.2v-2a11 11 0 0 0-6.4 0v2c0 .5-.3 1-.8 1.2l-2.6 1.2c-.6.3-1.2.2-1.6-.3l-1.3-1.5c-.4-.5-.4-1.2.1-1.7z" '
              'fill="{ink}"/>',
    "check": '<path d="M5 12.8l4.4 4.4L19 7.6" fill="none" stroke="{ink}" stroke-width="2.6" stroke-linecap="round" '
             'stroke-linejoin="round"/>',
    "cross": '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11" fill="none" stroke="{ink}" stroke-width="2.6" '
             'stroke-linecap="round"/>',
}


def svg(name: str, ink: str = "#ffffff") -> bytes:
    body = ICONS.get(name, ICONS["claude"])
    return (_HEAD + body.replace("{ink}", ink) + "</svg>").encode()
