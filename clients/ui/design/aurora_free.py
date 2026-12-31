"""Re-draws the page pieces' strands (a m d c s) of aurora.txt so each wanders on its own, as Home's do (owner,
2026-12-21: the board's page strands were parallel copies that bent hard and swung one way). Keeps each bundle's path
and width (its mean, smoothed, and its spread), gives every strand its own slow waves, and moves each piece's drift
origin into its own page as Home's is, and keeps every piece (Home's too) to its own page (owner, 2026-12-21: the next
page's strands showed cut off at the bottom of the one before). Deterministic (seeded per piece). aurora.py runs
it; alone: python clients/ui/design/aurora_free.py"""

import itertools
import math
import random
import re
from pathlib import Path

SRC = OUT = Path(__file__).parent.parent / "shared/src/commonMain/composeResources/files/aurora.txt"
PAGES = "amdcs"
N = 64  # resampled points per strand
# Devices' own centre line: the board's turns back on itself at the right edge, tighter than the bundle is wide, and
# its strands curl into a knot there (owner, 2026-12-22). One wide arc from the top right to the bottom left.
SPINES = {"d": [(1010, 2306), (985, 2556), (870, 2790), (650, 2990), (400, 3140), (200, 3320), (90, 3556)]}


def points(d):
    n = [float(x) for x in re.findall(r"-?[\d.]+", d)]
    p = [(n[0], n[1])]
    for i in range(2, len(n), 6):
        (x0, y0), (x1, y1, x2, y2, x3, y3) = p[-1], n[i : i + 6]
        for k in range(1, 5):
            t = k / 4
            u = 1 - t
            p.append(
                (
                    u**3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3,
                    u**3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3,
                )
            )
    return p


def resample(p, n=N):
    acc = [0.0]
    for a, b in itertools.pairwise(p):
        acc.append(acc[-1] + math.dist(a, b))
    out, j = [], 0
    for i in range(n):
        s = acc[-1] * i / (n - 1)
        while j < len(acc) - 2 and acc[j + 1] < s:
            j += 1
        f = (s - acc[j]) / max(1e-9, acc[j + 1] - acc[j])
        out.append((p[j][0] + (p[j + 1][0] - p[j][0]) * f, p[j][1] + (p[j + 1][1] - p[j][1]) * f))
    return out


def smooth(v, w):
    out = []
    for i in range(len(v)):
        lo, hi = max(0, i - w), min(len(v), i + w + 1)
        ws = [math.exp(-(((k - i) / (w / 2 + 1e-9)) ** 2)) for k in range(lo, hi)]
        out.append(tuple(sum(wk * v[k][c] for wk, k in zip(ws, range(lo, hi))) / sum(ws) for c in range(len(v[0]))))
    return out


def normals(p):
    tang = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(p[:1] + p[:-1], p[1:] + p[-1:])]
    return [(-ty / math.hypot(tx, ty), tx / math.hypot(tx, ty)) for tx, ty in tang]


def path(p):
    """Catmull-Rom through p as absolute cubics."""
    r = lambda v: str(round(v))
    s = f"M {r(p[0][0])} {r(p[0][1])}"
    for i in range(len(p) - 1):
        a, b, c, d = p[max(0, i - 1)], p[i], p[i + 1], p[min(len(p) - 1, i + 2)]
        c1 = (b[0] + (c[0] - a[0]) / 6, b[1] + (c[1] - a[1]) / 6)
        c2 = (c[0] - (d[0] - b[0]) / 6, c[1] - (d[1] - b[1]) / 6)
        s += f" C {r(c1[0])} {r(c1[1])}, {r(c2[0])} {r(c2[1])}, {r(c[0])} {r(c[1])}"
    return s


lines = SRC.read_text(encoding="utf-8").split("\n")
# gather each page piece's strands
strands, cur = {}, None
for l in lines:
    if l.startswith("S "):
        cur = l.split()[1]
    elif l.startswith("P ") and cur in PAGES:
        strands.setdefault(cur, []).append(resample(points(l.split(" ", 3)[3])))

new = {}
for k, ss in strands.items():
    rnd = random.Random("aurora-" + k)
    # orient every strand the same way as the first before averaging
    ref = ss[0]
    ss = [s if math.dist(s[0], ref[0]) < math.dist(s[-1], ref[0]) else s[::-1] for s in ss]
    spine = [(sum(s[i][0] for s in ss) / len(ss), sum(s[i][1] for s in ss) / len(ss)) for i in range(N)]
    spine = smooth(spine, 9)  # takes the hard bend out of the bundle
    # the bundle's half-width along the spine (fan, pinch), smoothed
    nrm = normals(spine)
    off = [[(s[i][0] - spine[i][0]) * nrm[i][0] + (s[i][1] - spine[i][1]) * nrm[i][1] for i in range(N)] for s in ss]
    env = [(sum(o[i] ** 2 for o in off) / len(off)) ** 0.5 for i in range(N)]
    env = [e[0] for e in smooth([(e,) for e in env], 5)]
    if k in SPINES:
        spine = resample(points(path(SPINES[k])))
        nrm = normals(spine)
    out = []
    for j in range(len(ss)):
        base = rnd.uniform(-1.6, 1.6)
        waves = [
            (rnd.uniform(0.35, 0.6), rnd.uniform(0.6, 1.4), rnd.uniform(0, 6.3)),
            (rnd.uniform(0.15, 0.3), rnd.uniform(1.8, 3.0), rnd.uniform(0, 6.3)),
        ]
        wob = rnd.uniform(8, 22)  # Home's few-tens-of-units wiggle, felt where the bundle is thin
        ph = rnd.uniform(0, 6.3)
        p = []
        for i in range(N):
            s = i / (N - 1)
            u = base * 0.6 + sum(a * math.sin(2 * math.pi * f * s + q) for a, f, q in waves)
            o = env[i] * u + wob * math.sin(2 * math.pi * 3.5 * s + ph)
            p.append((spine[i][0] + nrm[i][0] * o, spine[i][1] + nrm[i][1] * o))
        out.append(path(p))
    new[k] = out

res, cur, idx = [], "", 0
for l in lines:
    if l.startswith("S "):
        cur = l.split()[1]
        idx = 0
        # each piece shows in its own page only (the app fades it out at the page's edges): Home is layer 0
        layer = ("h" + PAGES).index(cur) * 852
        l = f"S {cur} {layer} {layer + 852 if cur != PAGES[-1] else 99999}"  # nothing below the last page
    if cur in PAGES and l.startswith("A ") and not l.startswith("A -"):
        a = l.split()
        layer = {"a": 852, "m": 1704, "d": 2556, "c": 3408, "s": 4260}[cur]
        a[4], a[5] = "560", str(layer + 400)  # Home's origin, in this page's layer
        l = " ".join(a)
    elif cur in PAGES and l.startswith("P "):
        w, op = l.split(" ", 3)[1:3]
        l = f"P {w} {op} {new[cur][idx]}"
        idx += 1
    elif cur in PAGES and l.startswith("F "):
        h = l.split(" ", 4)
        l = " ".join(h[:4]) + " " + new[cur][(idx * 7 + len(res)) % len(new[cur])]
    res.append(l)
OUT.write_text("\n".join(res), encoding="utf-8", newline="\n")
print(f"{OUT}: page strands re-drawn")
