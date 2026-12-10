# SPDX-License-Identifier: GPL-3.0-or-later
"""Where a garment comes out through another, in the flat-colour pictures of the
Unity outfit test (OpenSewPruebaFase10.EjecutarConjuntos).

    <Blender's python> islands.py <Logs/fase10_conjuntos> <out folder>

A patch of one garment (or of skin) walled in by a garment that lies over it is
a suspect. Openings show as patches too (a slit, the gap over a belt): the
crops are there to be looked at. Writes one sheet of crops per outfit."""
import glob
import os
import sys

import numpy as np
import OpenImageIO as oiio
from scipy import ndimage

OUTFITS = {"Hanka": ["Ring", "Tops", "Pants", "Jacket", "Boots", "Belt", "Coat"],
           "Manuka": ["Stocking", "Shirt", "Tie", "Shorts", "Shoes", "Apron"]}
COLORS = [(0, 0, 0), (255, 255, 255), (255, 0, 0), (0, 0, 255), (255, 255, 0), (0, 255, 0),
          (0, 255, 255), (255, 0, 255), (128, 128, 128)]
WALLED = 0.9        # of the patch's edge is one garment over it
SMALL, BIG = 12, 20000      # px


def load(path):
    return np.asarray(oiio.ImageBuf(path).get_pixels(oiio.UINT8))[..., :3]


def save(a, path):
    oiio.ImageBuf(np.ascontiguousarray(a)).write(path)


src, out = sys.argv[1:3]
os.makedirs(out, exist_ok=True)
for outfit, parts in OUTFITS.items():
    names = ["", "piel"] + parts
    found = []
    for f in sorted(glob.glob(os.path.join(src, outfit + "_*_plano.png"))):
        im = load(f).astype(int)
        ids = np.argmin(np.stack([np.abs(im - c).sum(2) for c in COLORS]), 0)
        for g in range(1, len(names) - 1):
            lab, n = ndimage.label(ids == g, np.ones((3, 3)))
            for k, box in enumerate(ndimage.find_objects(lab), 1):
                y, x = (slice(max(s.start - 2, 0), s.stop + 2) for s in box)
                m = lab[y, x] == k
                area = int(m.sum())
                if not SMALL <= area <= BIG:
                    continue
                edge = ids[y, x][ndimage.binary_dilation(m, np.ones((3, 3))) & ~m]
                w = np.bincount(edge, minlength=len(names))
                over = int(w.argmax())
                if over > g and w[over] >= WALLED * w.sum():
                    found.append((area, os.path.basename(f)[:-len("_plano.png")], names[g], names[over], (box[1].start + box[1].stop) // 2, (box[0].start + box[0].stop) // 2))
    found.sort(reverse=True)
    print("== %s: %d" % (outfit, len(found)))
    pairs = {}
    for a, f, g, o, x, y in found:
        p = pairs.setdefault((g, o), [0, 0, 0])
        p[0] += 1; p[1] += a; p[2] = max(p[2], a)
    for (g, o), (n, a, big) in sorted(pairs.items(), key=lambda t: -t[1][1]):
        print("  %s por %s: %d manchas, %d px en total, la mayor %d" % (g, o, n, a, big))
    sheet = np.zeros((4 * 264, 5 * 264, 3), np.uint8)
    seen, i = {}, 0
    for a, f, g, o, x, y in found:
        # a few of each pair, not twenty of the same
        if seen.get((g, o), 0) >= 4 or i >= 20:
            continue
        seen[(g, o)] = seen.get((g, o), 0) + 1
        im = np.pad(load(os.path.join(src, f + "_plano.png")), ((130, 130), (130, 130), (0, 0)))[y:y + 260, x:x + 260]
        cx, cy = i % 5 * 264, i // 5 * 264
        sheet[cy:cy + 260, cx:cx + 260] = im
        print("  [%d,%d] %s: %s por %s, %d px" % (i // 5 + 1, i % 5 + 1, f, g, o, a))
        i += 1
    save(sheet, os.path.join(out, "islas_%s.png" % outfit))
