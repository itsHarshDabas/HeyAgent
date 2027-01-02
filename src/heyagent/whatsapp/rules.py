"""What may be answered, and what may be said. Plain code on purpose: whatever a message talks the model into,
it still has to get past this."""

from __future__ import annotations

import re
import unicodedata

AWAY, DECLINE, OFF = "away", "decline", "off"
MODES = (AWAY, DECLINE, OFF)
LONGEST = 320
LONGEST_DECLINE = 140


def _words(text: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{text})(?!\w)", re.IGNORECASE)


# ------------------------------------------------------------------ what comes in
# Found without a model, so these reach you at once and cost nothing. Too many is fine: it only means a ping.
URGENT = _words(
    r"urgent\w*|emergency|asap|a\.s\.a\.p|sos|help me|right now|immediately|call me(?: back)?|pick up|accident|"
    r"ambulance|hospital\w*|icu|police|fire|died|passed away|death|dying|"
    r"jaldi|turant|abhi ke abhi|foran|phone utha\w*|call kar\w*|madad|bachao|expire ho ga\w*|guzar ga\w*"
    r"|अर्जेंट|जल्दी|तुरंत|इमरजेंसी|एक्सीडेंट|मदद|अस्पताल|हॉस्पिटल")
SENSITIVE = _words(
    r"otp|o\.t\.p|passwords?|passcode|pin(?: code| number)?|cvv|upi|aadha?ar|pan card|passport|"
    r"(?:verification|security|login|one.time) code|bank|account (?:number|details)|ifsc|credit card|debit card|"
    r"(?:your|ur|his|her|home|tera|tumhara|aapka) (?:address|location|number|adress)|address|"
    r"loan|payment|pay me|send (?:me )?(?:money|cash)|transfer|refund|paise|paisa|rupees|rs\.?|udhaa?r|"
    r"legal|lawyer|court|lawsuit|salary|diagnos\w+|cancer|pregnan\w+|depress\w+|suicid\w+|kill myself|self.harm|"
    r"want to die|marna chaht\w+|abuse|assault|blackmail|nudes?"
    r"|ओटीपी|पासवर्ड|पैसे|पैसा|पता|बैंक|आधार")
AUTOMATIC = re.compile(
    r"(?:this is an? |an? )?(?:auto(?:mated|matic)?[ -]?(?:reply|response|message)|do not reply|don't reply|no-?reply)"
    r"|\bI(?:'| a)m .{1,40}\b(?:'s|s') (?:ai )?(?:assistant|bot)\b|reply stop to|unsubscribe", re.IGNORECASE)
WHO = _words(
    r"who(?:'s| is| are|s| r)? (?:this|that|u|you|replying|there|typing)|(?:are|r) (?:you|u) (?:a )?(?:bot|ai|real|human|robot)|"
    r"(?:is this|is it) (?:a )?(?:bot|ai|really you|automated)|what are you|assistant|bot|"
    r"kaun (?:ho|hai|h|bol)\b.*|kon (?:ho|hai|h|bol)\b.*|ye kaun|tu kaun|aap kaun|कौन")
CLASS_GROUP = re.compile(
    r"(?<![a-z])(?:class(?:es|mates?|room)?|section|sec|batch|college|clg|universit\w*|uni|school|sem(?:ester)?s?|"
    r"exams?|assignments?|lectures?|facult\w+|professors?|prof|teachers?|sir|ma'?am|dep(?:artmen)?t|academ\w+|"
    r"courses?|tuitions?|coaching|stud(?:y|ies|ents?)|syllabus|notes|labs?|placements?|campus|hostel|"
    r"b\.?\s?tech|m\.?\s?tech|b\.?\s?sc|m\.?\s?sc|bca|mca|bba|mba|cse|ece|eee|aiml|engineering|"
    r"jee|neet|gate|cbse|nptel|(?:1st|2nd|3rd|4th|first|second|third|final) year)(?![a-z])", re.IGNORECASE)


def urgent(text: str) -> str:
    """"urgent", "sensitive", or nothing."""
    text = unicodedata.normalize("NFKC", text)
    return "urgent" if URGENT.search(text) else "sensitive" if SENSITIVE.search(text) else ""


def automatic(text: str) -> bool:
    return bool(AUTOMATIC.search(text))


def asks_who(text: str, assistant: str = "") -> bool:
    return bool(WHO.search(text)) or bool(assistant and _words(re.escape(assistant)).search(text))


def class_group(name: str) -> bool:
    return bool(CLASS_GROUP.search(unicodedata.normalize("NFKC", name).replace("_", " ")))


# ------------------------------------------------------------------ what goes out
_NUMBER = (r"zero|one|two|three|four|five|six|seven|eight|nine|double|triple|ek|do|teen|ch?aar|paa?nch|che|chhe|saat|"
           r"aath|nau|shunya")
_LINK = re.compile(r"https?:|www\.|://|\b[\w-]+\.(?:com|in|org|net|io|me|co|app|ly|gl|link|xyz|info|dev|ai|gg|site|"
                   r"online|shop|top|tk|ru)\b", re.IGNORECASE)
_DIGITS = re.compile(r"\d(?:[\s().+_*/-]*\d){2,}")
_SPELLED = re.compile(rf"\b(?:{_NUMBER})(?:[\s,.-]+(?:{_NUMBER})){{2,}}\b", re.IGNORECASE)
_SECRET = _words(r"otp|password|passcode|pin|cvv|upi|(?:his|my|the) (?:number|address|location|email) is|"
                 r"lives (?:at|in|on|near)|rehta hai|rehte hain")
_PROMISE = _words(
    r"i (?:promise|agree|accept|confirm|swear)|promise|deal|agreed|confirmed|guaranteed?|i'?ll (?:pay|send|transfer|buy|be there)|"
    r"(?:he|she|they)(?:'ll| will) (?:definitely|surely|pay|come|be there|send|transfer|buy|do it|agree|accept|join|attend)|"
    r"pakka|waada|vaada|paise (?:bhej|de) \w+|de dega|aa jayega|kar dega|bhej dega")
_HUMAN = _words(
    r"(?:i'?m|i am|this is|its|it's) (?:a |an )?(?:real )?(?:human|person|man|guy|girl|woman)|not (?:a |an )?(?:ai|bot|robot|machine|assistant)|"
    r"main (?:insaan|aadmi|ladka|ladki)|(?:bot|ai) nahi|insaan h[uo]\w*")
_ASSISTANT = _words(r"assistant|ai|bot|असिस्टेंट")


def clean(text: str) -> str:
    """One line, without characters that hide something or turn the text around."""
    text = unicodedata.normalize("NFC", text)
    text = "".join(" " if c.isspace() else c for c in text
                   if c.isspace() or c == "\u200d" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))
    return re.sub(r" {2,}", " ", text).strip().strip('"“”').strip()


def refuse(text: str, mode: str, owner: str = "", assistant: str = "") -> str:
    """Why this must not be sent, or nothing when it may."""
    plain = unicodedata.normalize("NFKC", text).replace("’", "'")
    if not plain.strip():
        return "it is empty"
    if len(text) > (LONGEST_DECLINE if mode == DECLINE else LONGEST):
        return "it is too long"
    if _LINK.search(plain):
        return "it has a link in it"
    if "@" in plain:
        return "it has an address or a tag in it"
    if _DIGITS.search(plain) or _SPELLED.search(plain):
        return "it has a number or a code in it"
    if _SECRET.search(plain):
        return "it is about something private"
    if _PROMISE.search(plain):
        return "it promises or agrees to something"
    if _HUMAN.search(plain):
        return "it claims to be a human"
    if mode == DECLINE:
        return ""
    if owner and re.search(rf"\b(?:i'?m|i am|this is|main|mai|it's|its) {re.escape(owner)}\b(?!\s*(?:'s|s'|ka\b|ki\b|ke\b))",
                           plain, re.IGNORECASE):
        return "it claims to be you"
    if not _ASSISTANT.search(plain) and not (assistant and _words(re.escape(assistant)).search(plain)):
        return "it doesn't say that it is your assistant"
    return ""
