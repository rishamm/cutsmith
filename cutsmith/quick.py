"""Instant edits: simple instructions applied straight to the current plan, with no AI call.

"make the text red", "vertical", "black and white", "2x speed", "mute", "title 'Day 1' at the start",
"warmer and brighter", "move the text to the top"... are understood here in milliseconds.

It is deliberately strict: the request is split into parts ("make the text red and cut the pauses"
has two), and it only answers if it understood EVERY part. Anything it doesn't fully understand
returns None, and the caller asks the AI planner instead.
"""
from __future__ import annotations

import re
from typing import Callable

from .plan import COLOR_NAMES, EditPlan, TextOverlay, to_hex

COLOR = r"(?P<color>#[0-9a-f]{6}\b|#[0-9a-f]{3}\b|" + "|".join(sorted(COLOR_NAMES, key=len, reverse=True)) + r")"
TEXTWORD = r"(?:text|texts|title|titles|caption|captions|font|words?|letters?|subtitles?|overlay)"
QUOTED = r"[\"'“”‘’](?P<q>[^\"'“”‘’]{1,80})[\"'“”‘’]"
FILLER = re.compile(r"\b(?:please|pls|can you|could you|i want|i'd like|i would like|now|also|just|the|a|an|"
                    r"make|it|its|it's|this|video|clip|to|be|set|change|turn|into|in|all|my|more|bit|little|"
                    r"slightly|much|lot|of|so|that|is|look|looks|color|colour|for me|kindly|add|give|apply|use|put|some|with|"
                    r"get|have|let's|lets|go|go for)\b")

LOOKS = [
    (r"teal(?: and | ?& ?| ?)orange|blockbuster", "teal_orange"), (r"warm film|film look|filmic", "warm_film"),
    (r"cool cinematic|cold cinematic", "cool_cinematic"), (r"bleach(?:ed)? bypass", "bleach_bypass"),
    (r"\bnoir\b", "noir"), (r"moody green|matrix", "moody_green"), (r"pastel|dreamy", "pastel_dream"),
    (r"vibrant|pop(?:py)? colou?rs", "vibrant_pop"), (r"vintage|retro|old film", "vintage_fade"),
    (r"golden hour|sunset look", "golden_hour"), (r"\bnatural\b", "natural"),
]
ASPECTS = [(r"9[:x/]16|vertical|portrait|tiktok|reels?|shorts|story format|stories", "9:16"),
           (r"1[:x/]1|square", "1:1"), (r"4[:x/]5", "4:5"),
           (r"16[:x/]9|horizontal|landscape|widescreen|youtube format", "16:9"),
           (r"original (?:size|format|aspect|shape)|no crop|uncrop", "original")]
POSITIONS = [(r"\btop\b|\bup\b|upper", "top"), (r"center|centre|middle", "center"),
             (r"lower third", "lower_third"), (r"\bbottom\b|\bdown\b", "bottom")]
WORDS_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "half": 0.5}


def _num(s: str) -> float:
    return WORDS_NUM.get(s, None) or float(s)


class Quick:
    def __init__(self, plan: EditPlan, duration: float):
        self.p = plan.model_copy(deep=True)
        self.duration = max(duration, 0.5)
        self.changes: list[str] = []

    # each rule: (regex, handler). A part is understood if any rule matches and consumes its meaning.
    def rules(self) -> list[tuple[str, Callable]]:
        return [
            (rf"(?:add|put|insert|create|write|show)\b.*?(?:{TEXTWORD}|heading|caption)?.*?{QUOTED}", self.add_text),
            (rf"(?:{TEXTWORD})\b.*?\b(?:say|says|read|reads|to)\s+{QUOTED}", self.rename_text),
            (rf"(?:rename|retitle|replace)\b.*?{QUOTED}", self.rename_text),
            (rf"^(?:{TEXTWORD})\s+{QUOTED}", self.add_text),
            (rf"(?:remove|delete|clear|drop|hide|get rid of|no)\s+(?:all\s+)?(?:the\s+)?(?:{TEXTWORD})\b(?!\s*(?:box|background))",
             self.remove_text),
            (r"(?:remove|no|without|hide|drop|turn off|delete)\b.*\b(?:box|background|backdrop)", self.box_off),
            (r"(?:add|with|show|turn on|put)\b.*\b(?:box|background|backdrop)", self.box_on),
            (rf"{COLOR}\s+(?:{TEXTWORD})", self.text_color),
            (rf"(?:{TEXTWORD}).*?{COLOR}", self.text_color),
            (rf"(?:{TEXTWORD}).*?\b(?:bigger|larger|huge|large|big)\b|\b(?:bigger|larger|enlarge)\b.*(?:{TEXTWORD})",
             lambda m: self.text_size(1.35)),
            (r"^\s*(?:make (?:it )?)?(?:bigger|larger)\s*$", lambda m: self.text_size(1.35)),
            (r"^\s*(?:make (?:it )?)?smaller\s*$", lambda m: self.text_size(0.75)),
            (rf"(?:{TEXTWORD}).*?\b(?:smaller|tiny|small)\b|\b(?:smaller|shrink)\b.*(?:{TEXTWORD})",
             lambda m: self.text_size(0.75)),
            (rf"(?:{TEXTWORD}|move|put|place)\b.*\b(?P<pos>top|up|upper|center|centre|middle|lower third|bottom|down)\b",
             self.text_pos),
            (r"black (?:and|&|n) white|b ?& ?w\b|b/w|monochrome|gr[ae]yscale|desaturate[d]?|no colou?rs?",
             lambda m: self.look(saturation=0.0, label="Black and white")),
            (r"(?:original|normal|natural|real|no|remove(?: the)?|reset(?: the)?)\s+(?:colou?rs?|grade|grading|look|filter)",
             self.reset_look),
            ("|".join(p for p, _ in LOOKS), self.base_look),
            (r"\bwarm(?:er)?\b", lambda m: self.adjust("temperature", +0.25, -1, 1, "Warmer")),
            (r"\b(?:cool(?:er)?|cold(?:er)?|blu(?:e|er)\b)", lambda m: self.adjust("temperature", -0.25, -1, 1, "Cooler")),
            (r"\bbright(?:er|en)?\b|\blighter\b", lambda m: self.adjust("exposure", +0.3, -2, 2, "Brighter")),
            (r"\bdark(?:er|en)?\b", lambda m: self.adjust("exposure", -0.3, -2, 2, "Darker")),
            (r"(?:less|lower|reduce|soft(?:er)?)\s+contrast|flat(?:ter)?", lambda m: self.adjust("contrast", -0.15, 0.5, 1.6, "Less contrast")),
            (r"contrast|punch(?:y|ier)", lambda m: self.adjust("contrast", +0.15, 0.5, 1.6, "More contrast")),
            (r"(?:less|lower|reduce)\s+(?:saturat\w*|colou?rful)|muted colou?rs|desaturate slightly",
             lambda m: self.adjust("saturation", -0.25, 0, 2, "Less saturated")),
            (r"saturat\w*|colou?rful|vivid", lambda m: self.adjust("saturation", +0.25, 0, 2, "More saturated")),
            (r"(?:no|remove|without)\s+vignette", lambda m: self.set_look("vignette", 0.0, "Vignette off")),
            (r"vignette", lambda m: self.set_look("vignette", max(self.p.look.vignette, 0.35), "Vignette")),
            (r"(?:no|remove|without)\s+(?:film\s+)?grain", lambda m: self.set_look("grain", 0.0, "Grain off")),
            (r"\bgrain(?:y)?\b|film grain|noise", lambda m: self.set_look("grain", max(self.p.look.grain, 0.3), "Film grain")),
            ("|".join(p for p, _ in ASPECTS), self.aspect),
            (r"(?P<n>\d+(?:\.\d+)?|half|two|one)\s*(?:x|times)\s*(?:speed|faster|fast)?|speed\s*(?:to|=)?\s*(?P<n2>\d+(?:\.\d+)?)\s*x?",
             self.speed),
            (r"speed (?:it )?up|faster|quick(?:er)?", lambda m: self.speed_to(min(2.0, round(self.p.speed * 1.5, 2)))),
            (r"slow(?: it)?(?: down)?|slower|slow ?mo(?:tion)?", lambda m: self.speed_to(max(0.5, round(self.p.speed * 0.75, 2)))),
            (r"normal speed|real ?time|1x", lambda m: self.speed_to(1.0)),
            (r"unmute|(?:turn|bring) (?:the )?(?:sound|audio) (?:back )?on|(?:keep|restore) (?:the )?(?:sound|audio)",
             lambda m: self.audio("mute", False, "Sound on")),
            (r"\bmute\b|no (?:sound|audio)|silent|remove (?:the )?(?:sound|audio)", lambda m: self.audio("mute", True, "Muted")),
            (r"normali[sz]e|louder|loudness|even(?: out)? (?:the )?volume", lambda m: self.audio("normalize", True, "Loudness normalized")),
            (r"(?:cut|remove|trim|skip|delete|drop|tighten)\b.*\b(?:pauses?|silences?|silent parts|dead air|gaps)|jump ?cuts?",
             self.pauses_on),
            (r"(?:keep|don't cut|do not cut|no)\b.*\b(?:pauses?|silences?)", self.pauses_off),
            (r"fade(?:s)? in and out|fade (?:in|out) and (?:in|out)|fades?\b(?! in| out)", lambda m: self.fades(True, True)),
            (r"fade(?: from black)? in|fade-in", lambda m: self.fades(True, False)),
            (r"fade(?: to black)? out|fade-out", lambda m: self.fades(False, True)),
            (r"(?:under|max(?:imum)?|at most|no longer than|shorter than|limit(?: it)? to|cap(?: it)? at|"
             r"(?<!\w)(?:make it )?)\s*(?P<s>\d+(?:\.\d+)?)\s*(?P<u>s|sec|secs|seconds|second|min|mins|minutes?)\b(?:\s*long)?",
             self.max_len),
        ]

    # ---------------------------------------------------------- handlers
    def _texts(self):
        return self.p.text_overlays

    def add_text(self, m):
        text = m.group("q").strip()
        low = m.string
        out_dur = self._out_duration()
        if re.search(r"\bend\b|last|finish|outro", low):
            start, end = max(0.0, out_dur - 3), out_dur
        else:
            start, end = 0.3, min(out_dur, 3.3)
        pos = next((v for p, v in POSITIONS if re.search(p, low)), "center")
        color = to_hex(m2.group("color")) if (m2 := re.search(COLOR, low)) else "#ffffff"
        self.p.text_overlays.append(TextOverlay(text=text, start=round(start, 2), end=round(end, 2), position=pos,
                                                size=0.08, box=True, color=color))
        self.changes.append(f'Added text "{text}"')

    def rename_text(self, m):
        if not self._texts():
            return self.add_text(m)
        for t in self._texts():
            t.text = m.group("q").strip()
        self.changes.append(f'Text now says "{m.group("q").strip()}"')

    def remove_text(self, m):
        if not self._texts():
            return False
        self.p.text_overlays = []
        self.changes.append("Removed the text")

    def box_off(self, m):
        if not self._texts():
            return False
        for t in self._texts():
            t.box = False
        self.changes.append("Text background off")

    def box_on(self, m):
        if not self._texts():
            return False
        for t in self._texts():
            t.box = True
        self.changes.append("Text background on")

    def text_color(self, m):
        if not self._texts():
            return False
        color = to_hex(m.group("color"))
        for t in self._texts():
            t.color = color
        name = m.group("color") if not m.group("color").startswith("#") else color
        self.changes.append(f"Text color: {name}")

    def text_size(self, factor):
        if not self._texts():
            return False
        for t in self._texts():
            t.size = round(min(0.15, max(0.03, t.size * factor)), 3)
        self.changes.append("Bigger text" if factor > 1 else "Smaller text")

    def text_pos(self, m):
        if not self._texts():
            return False
        pos = next(v for p, v in POSITIONS if re.search(p, m.group("pos")))
        for t in self._texts():
            t.position = pos
        self.changes.append(f"Text moved to the {pos.replace('_', ' ')}")

    def look(self, label, **kw):
        for k, v in kw.items():
            setattr(self.p.look, k, v)
        self.p.color_script = []
        self.changes.append(label)

    def reset_look(self, m):
        self.p.look = type(self.p.look)()
        self.p.color_script = []
        self.changes.append("Original colors")

    def base_look(self, m):
        name = next(v for p, v in LOOKS if re.search(p, m.group(0)))
        self.p.look.base_look = name
        self.p.color_script = []
        self.changes.append(f"Look: {name.replace('_', ' ')}")

    def adjust(self, field, delta, lo, hi, label):
        setattr(self.p.look, field, round(min(hi, max(lo, getattr(self.p.look, field) + delta)), 3))
        self.changes.append(label)

    def set_look(self, field, value, label):
        setattr(self.p.look, field, value)
        self.changes.append(label)

    def aspect(self, m):
        a = next(v for p, v in ASPECTS if re.search(p, m.group(0)))
        self.p.reframe.aspect = a
        self.changes.append("Original format" if a == "original" else f"Format {a}")

    def speed(self, m):
        n = m.group("n") or m.group("n2")
        self.speed_to(_num(n))

    def speed_to(self, v):
        v = round(min(2.0, max(0.5, v)), 2)
        old = self.p.speed
        self.p.speed = v
        for t in self._texts():           # texts stay on the same moments of the footage
            t.start, t.end = round(t.start * old / v, 2), round(t.end * old / v, 2)
        self.changes.append(f"Speed {v:g}x")

    def audio(self, field, value, label):
        setattr(self.p.audio, field, value)
        self.changes.append(label)

    def pauses_on(self, m):
        self.p.silence_removal.enabled = True
        self.changes.append("Cut the pauses")

    def pauses_off(self, m):
        self.p.silence_removal.enabled = False
        self.changes.append("Keep the pauses")

    def fades(self, fin, fout):
        if fin:
            self.p.transitions.fade_in = max(self.p.transitions.fade_in, 0.8)
        if fout:
            self.p.transitions.fade_out = max(self.p.transitions.fade_out, 1.0)
        self.changes.append("Fade in and out" if fin and fout else "Fade in" if fin else "Fade out")

    def max_len(self, m):
        sec = float(m.group("s")) * (60 if m.group("u").startswith("m") else 1)
        if sec < 1 or sec > 3600:
            return False
        self.p.max_duration = sec
        self.changes.append(f"Max {sec:g}s long")

    def _out_duration(self) -> float:
        dur = self.duration
        if self.p.max_duration:
            dur = min(dur, self.p.max_duration)
        return dur

    # ---------------------------------------------------------- driver
    def apply_part(self, part: str) -> bool:
        for pattern, handler in self.rules():
            m = re.search(pattern, part)
            if m:
                before = len(self.changes)
                if handler(m) is False or len(self.changes) == before:
                    return False
                # whatever is left after removing the matched words and filler must be empty
                rest = FILLER.sub(" ", (part[:m.start()] + " " + part[m.end():]))
                rest = re.sub(r"[^a-z0-9#]+", " ", rest).strip()
                if rest and not re.fullmatch(r"(?:(?:and|with|but|then|too|as well|please|thanks?|thank you|"
                                             r"version|again|here|there|everything|everywhere|one|on|on screen|"
                                             r"at|start|beginning|end|text|title|[0-9.]+|s|x)\s*)+", rest):
                    return False
                return True
        return False


SPLIT = re.compile(r"\s*(?:,|;|\.(?!\d)|\band then\b|\bthen\b|\bplus\b|\balso\b|\band\b(?! (?:white|out|in|orange)\b))\s*")


def quick_edit(prompt: str, plan: EditPlan, duration: float) -> tuple[EditPlan, list[str]] | None:
    """Apply a simple instruction instantly, or return None if the AI should handle it."""
    text = prompt.strip()
    if not text or len(text) > 300:
        return None
    # keep quoted text intact while splitting into parts
    quotes: list[str] = []
    masked = re.sub(QUOTED, lambda m: (quotes.append(m.group(0)), f"\x00{len(quotes) - 1}\x00")[1], text)
    parts = [p for p in SPLIT.split(masked.lower()) if p and p.strip()]
    if not parts or len(parts) > 6:
        return None
    q = Quick(plan, duration)
    for part in parts:
        part = re.sub(r"\x00(\d+)\x00", lambda m: quotes[int(m.group(1))], part)
        if not q.apply_part(part):
            return None
    return q.p, q.changes
