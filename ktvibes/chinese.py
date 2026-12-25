"""Show Chinese lyrics in simplified or traditional characters, whichever LRCLIB happened to have.

Only what is sent to the screens changes: cached LRC and word timing stay as they were downloaded.
"""
import functools

from .lyrics import cantonese, script

CONFIGS = {"simplified": "t2s", "traditional": "s2t"}

@functools.cache
def converter(config: str):
    from opencc import OpenCC
    return OpenCC(config)

def convert(lines: list[dict], mode: str) -> list[dict]:
    """A converted copy of timed lyrics. Japanese, Korean and Cantonese songs come back as they are."""
    if mode not in CONFIGS or not lines or cantonese(lines) or script(" ".join(line["text"] for line in lines)) != "zh":
        return lines
    to = converter(CONFIGS[mode]).convert
    return [_line(line, to) for line in lines]

def _line(line: dict, to) -> dict:
    text = to(line["text"])
    out = {**line, "text": text}
    units = line.get("units")
    if units:
        # Convert the whole line, so words settle one-to-many characters (头发 -> 頭髮, 出发 -> 出發),
        # then cut it back into the timed units. Pronunciation guides and times stay where they are.
        whole = "".join(unit[0] for unit in units)
        converted = to(whole)
        if len(converted) == len(whole):
            pieces, at = [], 0
            for unit in units:
                pieces.append(converted[at:at + len(unit[0])])
                at += len(unit[0])
        else:
            pieces = [to(unit[0]) for unit in units]
        out["units"] = [[piece, *unit[1:]] for piece, unit in zip(pieces, units)]
    return out
