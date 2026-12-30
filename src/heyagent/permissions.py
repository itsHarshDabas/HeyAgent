"""What an agent may do without asking: the three modes you can pick, for every place that shows them."""

from __future__ import annotations

ASK, READ_ONLY, APPROVE_ALL = "ask", "read-only", "approve-all"
OWN = ""  # nothing picked, and the agent goes by its own settings

LABELS = {ASK: "Ask for approval", READ_ONLY: "Read-only", APPROVE_ALL: "Approve all", OWN: "Its own settings"}
ABOUT = {
    ASK: "Asks you before it changes files or runs commands",
    READ_ONLY: "Looks at your files and changes nothing",
    APPROVE_ALL: "Does everything without asking. In your apps it still asks before something big, like sending",
}
# What an agent hears when it tries.
READ_ONLY_REASON = ("The user has put you in read-only mode: you can look at things, not change them. Don't try another "
                    "way. Tell them what you would do, and that they can change the permission in HeyAgent.")
_OTHER_NAMES = {
    "readonly": READ_ONLY, "read": READ_ONLY, "approve": APPROVE_ALL, "all": APPROVE_ALL, "approveall": APPROVE_ALL,
    "ask-for-approval": ASK, "default": OWN, "own": OWN,
}


def clean_mode(value: object) -> str:
    """The mode somebody means with "Read only" or "approve_all". A wrong one is never guessed."""
    text = "-".join(str(value or "").lower().replace("_", " ").replace("-", " ").split())
    mode = _OTHER_NAMES.get(text, text)
    if mode not in LABELS:
        raise ValueError(f"'{value}' is not a permission mode. Pick ask, read-only or approve-all")
    return mode
