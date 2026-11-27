"""Turn positioned text into lines and phrases.

Both sources of text produce the same thing: a list of `Phrase` boxes with
coordinates. The text layer gives single words (we merge them into phrases);
OCR already gives phrases. After this step the parser no longer cares where
the text came from, which is why one parser handles both.

Coordinates are in whatever unit the source uses (PDF points or image
pixels). Every tolerance below is relative to the text height, so the same
code works for both.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Phrase:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    conf: float = 1.0  # OCR confidence; 1.0 for the text layer

    @property
    def height(self) -> float:
        return max(self.bottom - self.top, 1e-6)

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass
class Line:
    phrases: list[Phrase] = field(default_factory=list)

    @property
    def top(self) -> float:
        return min(p.top for p in self.phrases)

    @property
    def bottom(self) -> float:
        return max(p.bottom for p in self.phrases)

    @property
    def height(self) -> float:
        return sorted(p.height for p in self.phrases)[len(self.phrases) // 2]

    @property
    def text(self) -> str:
        return "  ".join(p.text for p in self.phrases)


def group_lines(boxes: list[Phrase]) -> list[Line]:
    """Group boxes whose vertical centres are close into one visual line."""
    lines: list[Line] = []
    for b in sorted(boxes, key=lambda b: (b.cy, b.x0)):
        if lines:
            last = lines[-1]
            last_cy = sum(p.cy for p in last.phrases) / len(last.phrases)
            if abs(b.cy - last_cy) < 0.5 * min(b.height, last.height):
                last.phrases.append(b)
                continue
        lines.append(Line([b]))
    for ln in lines:
        ln.phrases.sort(key=lambda p: p.x0)
    return lines


def merge_words(line: Line, gap_factor: float = 1.5) -> Line:
    """Join words separated by a normal space into phrases.

    Words in the same table cell are ~0.3 text-heights apart; neighbouring
    columns are several text-heights apart. A gap under 1.5 heights means
    "same phrase". In sample 1 the widest in-phrase gap is 11pt
    ("Vendor     :") at 10pt text, the narrowest column gap 28pt.
    """
    out: list[Phrase] = []
    for w in line.phrases:
        if out and w.x0 - out[-1].x1 < gap_factor * min(w.height, out[-1].height):
            p = out[-1]
            out[-1] = Phrase(
                f"{p.text} {w.text}", p.x0, max(p.x1, w.x1),
                min(p.top, w.top), max(p.bottom, w.bottom), min(p.conf, w.conf),
            )
        else:
            out.append(w)
    return Line(out)
