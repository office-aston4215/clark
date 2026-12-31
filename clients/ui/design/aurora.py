"""Writes the approved aurora (board W-20 of the "Clark UI mockups" canvas, design/mockups/AgentsWin.dc.html) as the
compact text the app draws (shared/src/commonMain/composeResources/files/aurora.txt; Aurora.kt reads it).

One line per item, in drawing order; numbers in the board's 948 x 5112 coordinates (one page is 852 high):
  X <cx> <cy> <r> <op>           a still speck;  W <cx> <cy> <r> <dur> <delay>  a twinkling speck
  S <name> <clipTop> <clipBot>   a piece (h = Home, then a m d c s); clip -1 -1 = none; aurora_free.py sets each
                                 to its page, where the app fades its strands out at an edge shared with a page
  A <k> <dur> <delay> <ox> <oy>  a drifting group of the piece (keyframes aurK<k>, alternate, ease-in-out; k - = still)
  P <width> <op> <d>             a strand of the group;  D/T like X/W inside the group
  E                              end of the group
  F <dur> <delay> <op> <d>       a streak running along a strand (pieces' soft layer)
Then aurora_free.py re-draws the page pieces' strands. Run: python clients/ui/design/aurora.py"""

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE.parent / "shared/src/commonMain/composeResources/files/aurora.txt"


def num(v: str) -> str:
    f = float(v)
    return str(int(f)) if f == int(f) else f"{f:.2f}".rstrip("0")


def anim(style: str) -> tuple[str, str, str] | None:
    m = re.search(r"animation:\s*(\w+)\s+([\d.]+)s\s+[\w-]+\s+(-?[\d.]+)s", style or "")
    return m.groups() if m else None


def main() -> None:
    s = (HERE / "mockups/AgentsWin.dc.html").read_text(encoding="utf-8")
    a = s.find('<svg class="aur"')
    root = ET.fromstring(s[a : s.find("</svg>", a) + 6])
    clips = {c.get("id"): c[0] for c in root.iter("clipPath")}
    out: list[str] = []

    def dot(c: ET.Element, inside: bool) -> None:
        cx, cy, r = num(c.get("cx")), num(c.get("cy")), num(c.get("r"))
        an = anim(c.get("style", ""))
        if c.get("class") == "mg-tw":  # .mg-tw{animation:aurTwinkle 4.5s}, its delay in its style
            d = re.search(r"animation-delay:(-?[\d.]+)s", c.get("style", ""))
            out.append(f"{'T' if inside else 'W'} {cx} {cy} {r} 4.5 {d.group(1) if d else 0}")
        elif an:
            out.append(f"{'T' if inside else 'W'} {cx} {cy} {r} {an[1]} {an[2]}")
        else:
            out.append(f"{'D' if inside else 'X'} {cx} {cy} {r} {num(c.get('opacity', '1'))}")

    def group(g: ET.Element) -> None:  # an animated group, or the mg-dust group inside one
        for e in g:
            if e.tag == "path":
                out.append(f"P {num(e.get('stroke-width'))} {num(e.get('stroke-opacity'))} {e.get('d')}")
            elif e.tag == "circle":
                dot(e, True)
            elif e.tag == "g":
                group(e)

    def piece(name: str, wrapper: ET.Element, clip: ET.Element | None) -> None:
        top = num(clip.get("y")) if clip is not None else "-1"
        bot = num(str(float(clip.get("y")) + float(clip.get("height")))) if clip is not None else "-1"
        out.append(f"S {name} {top} {bot}")
        for layer in wrapper:
            f = layer.get("filter", "")
            for e in layer:
                an = anim(e.get("style", ""))
                if "bloom" in f and e.tag == "g" and an:
                    ox, oy = re.search(r"transform-origin:\s*([\d.]+)px\s+([\d.]+)px", e.get("style")).groups()
                    out.append(f"A {an[0][-1]} {an[1]} {an[2]} {ox} {oy}")
                    group(e)
                    out.append("E")
                elif "bloom" in f and e.tag == "g":  # dust outside the drifting groups: a still group
                    out.append("A - 1 0 0 0")
                    group(e)
                    out.append("E")
                elif "soft" in f and e.tag == "path":
                    out.append(f"F {an[1]} {an[2]} {num(e.get('stroke-opacity'))} {e.get('d')}")
                else:
                    sys.exit(f"unexpected {e.tag} {e.attrib} in {f}")

    home: list[ET.Element] = []
    for e in root:
        if e.tag == "rect" and "ha-grid" in e.get("fill", ""):
            continue  # the board's dot grid: no page draws it (owner, 2026-12-22)
        elif e.tag == "circle":
            dot(e, False)
        elif e.tag == "g" and e.get("clip-path"):
            cid = re.search(r"#([\w-]+)", e.get("clip-path")).group(1)
            piece(cid[-1], e, clips[cid])
        elif e.tag == "g" and e.get("class") == "sh":
            home.append(e)
        elif e.tag != "defs":
            sys.exit(f"unexpected {e.tag} {e.attrib}")
    # Home's two layers (bloom, soft) are separate top-level groups: one piece, drawn last as on the board
    wrapper = ET.Element("g")
    wrapper.extend(home)
    piece("h", wrapper, None)
    OUT.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{OUT}: {len(out)} lines, {OUT.stat().st_size // 1024} KB")
    import aurora_free  # noqa: F401  the page pieces' strands, re-drawn in place


main()
