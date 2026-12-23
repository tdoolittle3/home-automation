#!/usr/bin/env python3
"""Does a render read as its subject? CLIP zero-shot over contact sheets.

Each PNG is a preview contact sheet (render_obj: 3/4, front, side tiles in
one row). Every tile is cropped (labels trimmed), embedded with the same
CLIP the vision pipeline uses, and the tiles' mean image vector is compared
with "a low poly 3D model of a <label>" for the subject list plus
distractors. Reports, per file: the subject's probability, its rank, and the
top guess. File names carry the subject: <mode>_<subject>_<n>.png.

Runs where open_clip lives (snibbly: /opt/vision/venv/bin/python), on CPU so
it never competes with the GPU models:

    python objects_score.py --tiles 3 --tile 384 DIR [DIR ...] > scores.json
"""
import argparse
import json
import os
import re
import sys

SUBJECTS = ["house", "cat", "fence", "tree", "person", "car",
            "horse", "chair", "bicycle", "boat", "windmill", "dragon"]
DISTRACTORS = ["dog", "cow", "bird", "table", "bench", "truck", "bus", "tower", "lamp post", "robot", "rock",
               "bridge", "flower", "barn", "train", "airplane", "box", "tent", "wall", "statue", "mushroom",
               "motorcycle", "dinosaur", "lighthouse", "giraffe"]
TEMPLATE = "a low poly 3D model of a {}"
GAP = 4  # px between tiles in renderSheet
TRIM = 44  # px label strip top/bottom


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--tiles", type=int, default=3)
    ap.add_argument("--tile", type=int, default=384)
    ap.add_argument("--model", default="ViT-B-16-quickgelu")
    ap.add_argument("--pretrained", default="openai")
    args = ap.parse_args(argv)

    import open_clip
    import torch
    from PIL import Image

    torch.set_num_threads(max(1, (os.cpu_count() or 2) // 2))
    model, _, pre = open_clip.create_model_and_transforms(args.model, pretrained=args.pretrained, device="cpu")
    model.eval()
    tok = open_clip.get_tokenizer(args.model)
    labels = SUBJECTS + DISTRACTORS
    with torch.no_grad():
        tv = model.encode_text(tok([TEMPLATE.format(x) for x in labels]))
        tv = tv / tv.norm(dim=-1, keepdim=True)
    out = []
    for d in args.dirs:
        for f in sorted(os.listdir(d)):
            m = re.match(r"(\w+?)_([a-z]+)_(\d+)\.png$", f)
            if not m or m.group(2) not in labels:
                continue
            img = Image.open(os.path.join(d, f)).convert("RGB")
            tiles = []
            for i in range(args.tiles):
                x0 = i * (args.tile + GAP)
                tiles.append(pre(img.crop((x0, TRIM, x0 + args.tile, args.tile - TRIM))))
            with torch.no_grad():
                iv = model.encode_image(torch.stack(tiles))
                iv = iv / iv.norm(dim=-1, keepdim=True)
                iv = iv.mean(0, keepdim=True)
                iv = iv / iv.norm(dim=-1, keepdim=True)
                probs = (100.0 * iv @ tv.T).softmax(-1)[0]
            subj = m.group(2)
            order = probs.argsort(descending=True).tolist()
            out.append({"file": f, "dir": os.path.basename(os.path.normpath(d)), "mode": m.group(1), "subject": subj,
                        "p": round(float(probs[labels.index(subj)]), 3), "rank": order.index(labels.index(subj)) + 1,
                        "top": labels[order[0]], "top_p": round(float(probs[order[0]]), 3)})
    json.dump(out, sys.stdout, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
