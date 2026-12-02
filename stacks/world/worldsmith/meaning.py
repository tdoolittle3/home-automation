"""Meaning -> numbers: a prompt's text embedding as material for the agent's
own parametric functions (docs/world.md "Meaning numbers").

worldsmith embeds the build's `intent` words with the CLIP text tower that
snibbly's vision-mcp already holds (POST /embed) and turns the vector into
two sets of numbers the formula language exposes as constants:

- six MOOD scores in -1..1 (`mood_energy` ...), each the prompt's position
  between two anchor phrases (calm .. violent, light .. heavy, ...). The
  anchors themselves map to -1 and +1, so the scale is the same for every
  prompt;
- a 16-number FINGERPRINT in -1..1 (`meaning(k)`, k = 0..15): how much more
  or less the prompt resembles each of 16 fixed concept words than it
  resembles them on average (z-scored similarities, tanh-squashed). Related
  words give nearby numbers, so related meanings give related shapes.

Calibration (2026-12-02, CLIP ViT-B-16 text tower on snibbly): "something
ominous and overwhelming" -> mood_bright -0.63, mood_weight +0.26; "a slow,
calm current" -> mood_energy -0.82; fingerprint distance ominous ~ "a
menacing dark presence" 0.10 vs ominous ~ "joy" 0.50; "a slow, calm
current" ~ "gentle drifting water" 0.21 vs ~ "a frantic electric storm"
0.66. (16 random projections of the centred vector were tried first: they
did not track meaning -- joy came out closer to grief than to laughter.)

Nothing here draws anything: the agent decides what the numbers drive.
Pure Python (worldsmith's image has no numpy); tests in test_worldsmith.py.
"""

import math

MOOD_AXES = (
    # name, -1 anchor, +1 anchor
    ("energy", "calm, still, gentle, slow, peaceful", "violent, frantic, explosive, fast, chaotic"),
    ("weight", "light, airy, floating, delicate, weightless", "heavy, massive, crushing, dense, ponderous"),
    ("rise", "sinking, falling, drooping, descending, collapsing", "rising, soaring, ascending, lifting, growing"),
    ("tangle", "smooth, simple, orderly, clean, straight", "tangled, twisted, intricate, knotted, convoluted"),
    ("warmth", "cold, icy, frozen, distant, bleak", "warm, fiery, glowing, tender, burning"),
    ("bright", "dark, ominous, gloomy, sinister, grim", "bright, joyful, cheerful, radiant, playful"),
)
CONCEPTS = ("water", "fire", "stone", "air and wind", "growth", "decay", "order", "chaos",
            "motion", "stillness", "love", "fear", "light", "night", "machine", "life")
FINGERPRINT_GAIN = 0.6      # z-score -> tanh: one standard deviation ~ 0.54
MAX_TEXT = 300


def reference_texts():
    """Every fixed phrase whose embedding compute() needs, in order: the
    mood anchors (negative, positive per axis), then the concepts."""
    return [t for _, neg, pos in MOOD_AXES for t in (neg, pos)] + list(CONCEPTS)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _unit(v):
    n = math.sqrt(_dot(v, v))
    return [x / n for x in v] if n > 1e-12 else [0.0] * len(v)


def _clamp(x):
    return max(-1.0, min(1.0, x))


def compute(vec, refs):
    """{mood: {axis: -1..1}, fingerprint: [16 x -1..1]} for one embedding
    `vec`, given the embeddings of reference_texts() in that order."""
    n_anchor = 2 * len(MOOD_AXES)
    if not vec or len(refs) != n_anchor + len(CONCEPTS):
        raise ValueError("need the prompt's vector and one vector per reference phrase")
    if any(len(r) != len(vec) for r in refs):
        raise ValueError("vectors differ in length")
    e = _unit(vec)
    mood = {}
    for j, (name, _, _) in enumerate(MOOD_AXES):
        neg, pos = _unit(refs[2 * j]), _unit(refs[2 * j + 1])
        d = _unit(_sub(pos, neg))
        lo, hi, s = _dot(neg, d), _dot(pos, d), _dot(e, d)
        mood[name] = round(_clamp((2 * s - lo - hi) / max(hi - lo, 1e-9)), 2)
    sims = [_dot(e, _unit(c)) for c in refs[n_anchor:]]
    m = sum(sims) / len(sims)
    sd = math.sqrt(sum((x - m) ** 2 for x in sims) / len(sims)) or 1.0
    fp = [round(math.tanh(FINGERPRINT_GAIN * (x - m) / sd), 2) for x in sims]
    return {"mood": mood, "fingerprint": fp}


def neutral():
    """What the language uses when no meaning could be computed."""
    return {"mood": {name: 0.0 for name, _, _ in MOOD_AXES}, "fingerprint": [0.0] * len(CONCEPTS)}


def summary(m, text=None):
    """Two lines for the tool result: the moods, and meaning(k) with labels."""
    mood = ", ".join(f"mood_{k} {v:+.2f}" for k, v in m["mood"].items())
    fp = ", ".join(f"{k} {c.split()[0]} {x:+.2f}" for k, (c, x) in enumerate(zip(CONCEPTS, m["fingerprint"])))
    head = f'meaning of "{text[:80]}": ' if text else "meaning: "
    return f"{head}{mood}\nmeaning(k): {fp}"
