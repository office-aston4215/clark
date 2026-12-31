"""Build the Clark Sans UI fonts: Inter's glyphs first, Pretendard's for everything Inter lacks (Hangul etc.).

One file per weight, so Compose Desktop (Skia, no per-glyph custom fallback) and Android render Latin and Korean from
one FontFamily. Sources and licence: clients/NOTICE-UI.md.

    uv run --no-project --with fonttools python scripts/build_ui_fonts.py [--inter PATH]
"""

import argparse
import hashlib
import tempfile
from pathlib import Path

from fontTools import subset
from fontTools.merge import Merger
from fontTools.ttLib import TTFont
from fontTools.ttLib.scaleUpem import scale_upem
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "clients/ui/shared/src/commonMain/composeResources/font"
INTER = Path(r"D:\projects\clark-prototype\clients\android\app\src\main\res\font\inter_variable.ttf")

# output stem, family, subfamily, opsz, wght, Pretendard weight
BUILDS = [
    ("clark_sans_regular", "Clark Sans", "Regular", 14, 400, "regular"),
    ("clark_sans_medium", "Clark Sans", "Medium", 14, 500, "medium"),
    ("clark_sans_semibold", "Clark Sans", "SemiBold", 14, 600, "semibold"),
    ("clark_display_semibold", "Clark Sans Display", "SemiBold", 32, 600, "semibold"),
]
VERSION = "Version 1.000; Inter 4.1 + Pretendard 1.309"
COPYRIGHT = "Copyright 2016 The Inter Project Authors; Copyright 2023 Kil Hyung-jin (Pretendard)"
WIN = (3, 1, 0x409)
MAC = (1, 0, 0)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inter_instance(src: Path, opsz: int, wght: int) -> TTFont:
    font = instancer.instantiateVariableFont(TTFont(src), {"opsz": opsz, "wght": wght}, static=True)
    if "STAT" in font:
        del font["STAT"]
    return font


def pretendard_rest(path: Path, upem: int, have: set[int]) -> TTFont:
    """Pretendard scaled to Inter's em, cut to the characters Inter lacks, so no codepoint is mapped twice."""
    font = TTFont(path)
    if font["head"].unitsPerEm != upem:
        scale_upem(font, upem)
    keep = set(font.getBestCmap()) - have
    opts = subset.Options()
    opts.layout_features = ["*"]
    opts.name_IDs = ["*"]
    opts.name_languages = ["*"]
    opts.notdef_outline = True
    opts.glyph_names = True
    opts.drop_tables += ["vhea", "vmtx"]  # vertical metrics: Inter has none, so the merger cannot combine them
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=keep)
    sub.subset(font)
    return font


def rename(font: TTFont, family: str, style: str, wght: int) -> None:
    name = font["name"]
    old = {n.nameID: n.toUnicode() for n in name.names if (n.platformID, n.platEncID, n.langID) == WIN}
    name.names = []
    ps = f"{family.replace(' ', '')}-{style}"
    legacy_family = family if style == "Regular" else f"{family} {style}"  # RIBBI: weight in the family
    records = {
        0: COPYRIGHT,
        1: legacy_family,
        2: "Regular",
        3: f"1.000;CLARK;{ps}",
        4: f"{family} {style}" if style != "Regular" else family,
        5: VERSION,
        6: ps,
        13: old.get(13),  # licence records stay as Inter wrote them
        14: old.get(14),
        16: family,
        17: style,
    }
    for nid, text in records.items():
        if text:
            name.setName(text, nid, *WIN)
            name.setName(text, nid, *MAC)
    font["OS/2"].usWeightClass = wght
    font["OS/2"].fsSelection = (font["OS/2"].fsSelection & ~0b1100001) | (0b1000000 if style == "Regular" else 0)
    font["head"].macStyle = 0


def build(inter_src: Path, stem: str, family: str, style: str, opsz: int, wght: int, pw: str) -> None:
    inter = inter_instance(inter_src, opsz, wght)
    upem = inter["head"].unitsPerEm
    vertical = {
        t: {a: getattr(inter[t], a) for a in attrs}
        for t, attrs in {
            "hhea": ("ascent", "descent", "lineGap"),
            "OS/2": ("sTypoAscender", "sTypoDescender", "sTypoLineGap", "usWinAscent", "usWinDescent", "fsSelection"),
        }.items()
    }
    pret = pretendard_rest(FONTS / f"pretendard_{pw}.ttf", upem, set(inter.getBestCmap()))
    with tempfile.TemporaryDirectory() as tmp:
        a_path, b_path = Path(tmp, "inter.ttf"), Path(tmp, "pretendard.ttf")
        inter.save(a_path)
        pret.save(b_path)
        merged = Merger().merge([str(a_path), str(b_path)])  # Inter first: its glyphs, names and hinting win
    for t, attrs in vertical.items():
        for a, v in attrs.items():
            setattr(merged[t], a, v)
    rename(merged, family, style, wght)
    out = FONTS / f"{stem}.ttf"
    merged.save(out)
    verify(out, inter, pret)


def verify(out: Path, inter: TTFont, pret: TTFont) -> None:
    font = TTFont(out)
    cmap = font.getBestCmap()
    for ch in "A가힣0123456789":
        assert ord(ch) in cmap, f"{out.name}: no glyph for {ch!r}"
    n = font["maxp"].numGlyphs
    assert n < 65535, n
    adv = lambda f, ch: f["hmtx"][f.getBestCmap()[ord(ch)]][0]
    assert adv(font, "A") == adv(inter, "A"), "A advance differs from Inter"
    assert adv(font, "가") == adv(pret, "가"), "가 advance differs from Pretendard"
    assert font["hhea"].ascent == inter["hhea"].ascent and font["hhea"].descent == inter["hhea"].descent
    gsub = {r.FeatureTag for r in font["GSUB"].table.FeatureList.FeatureRecord}
    gpos = {r.FeatureTag for r in font["GPOS"].table.FeatureList.FeatureRecord}
    assert "tnum" in gsub and "kern" in gpos, (gsub, gpos)
    fam = font["name"].getDebugName(16)
    assert "Inter" not in fam and "Pretendard" not in fam
    print(
        f"{out.name}: {out.stat().st_size:,} bytes, upem {font['head'].unitsPerEm}, {n} glyphs, "
        f"{len(cmap)} chars, A={adv(font, 'A')} 가={adv(font, '가')}, family {fam!r} "
        f"{font['name'].getDebugName(17)!r}, wght {font['OS/2'].usWeightClass}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inter", type=Path, default=INTER, help="InterVariable.ttf (Inter 4.1)")
    args = ap.parse_args()
    print(f"inter {args.inter.name} sha256 {sha256(args.inter)}")
    for pw in ("regular", "medium", "semibold"):
        print(f"pretendard_{pw}.ttf sha256 {sha256(FONTS / f'pretendard_{pw}.ttf')}")
    for b in BUILDS:
        build(args.inter, *b)


if __name__ == "__main__":
    main()
