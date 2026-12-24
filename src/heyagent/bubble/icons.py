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
    # Flying goggles.
    "copilot": ('<circle cx="7.4" cy="13" r="4.4" fill="none" stroke="{ink}" stroke-width="2.3"/><circle '
            'cx="16.6" cy="13" r="4.4" fill="none" stroke="{ink}" stroke-width="2.3"/><path d="M4 8.2C6 5.4 9 '
            '4.5 12 4.5s6 .9 8 3.7" fill="none" stroke="{ink}" stroke-width="2.3" stroke-linecap="round"/>'),
    # A Q.
    "qwen": ('<circle cx="11.5" cy="11.5" r="7.2" fill="none" stroke="{ink}" stroke-width="2.5"/><path '
            'd="M13.5 13.5l6 6" fill="none" stroke="{ink}" stroke-width="2.5" stroke-linecap="round"/>'),
    # A diamond with a core.
    "droid": ('<path d="M12 3.2l8.8 8.8-8.8 8.8L3.2 12z" fill="none" stroke="{ink}" stroke-width="2.3" '
            'stroke-linejoin="round"/><circle cx="12" cy="12" r="2.3" fill="{ink}"/>'),
    # The letter pi.
    "pi": ('<path d="M4 7h16M8.5 7v12M15.5 7v9.5c0 1.6.8 2.5 2.5 2.5" fill="none" stroke="{ink}" '
            'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>'),
    # Pi between brackets.
    "omp": ('<path d="M6 4.5H3.5v15H6M18 4.5h2.5v15H18M7.5 9.2h9M10 9.2v6.3M14 9.2v6.3" fill="none" '
            'stroke="{ink}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'),
    # A staff with wings.
    "hermes": ('<path d="M12 5v15.5M12 9.5C9.5 5.5 6.5 4.7 3 5c.8 3.6 4 5.5 9 4.5zM12 9.5c2.5-4 5.5-4.8 9-4.5-.8 '
            '3.6-4 5.5-9 4.5zM8.5 16h7" fill="none" stroke="{ink}" stroke-width="2.1" stroke-linecap="round" '
            'stroke-linejoin="round"/>'),
    # Three marks of a claw.
    "openclaw": ('<path d="M9 4c-.3 5.5-1.8 10.5-5 15M15 4c-.3 6-2 11-5 16M21 5c-.3 5.5-1.8 10-4.5 14.5" '
            'fill="none" stroke="{ink}" stroke-width="2.6" stroke-linecap="round"/>'),
    # Two waves.
    "dsh": ('<path d="M3 9.5c3-4 6-4 9 0s6 4 9 0M3 16c3-4 6-4 9 0s6 4 9 0" fill="none" stroke="{ink}" '
            'stroke-width="2.5" stroke-linecap="round"/>'),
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
