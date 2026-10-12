"""Deterministic clean-up of generated page illustrations.

The image model sometimes ignores "full-bleed, no margin" instructions and hands back a scene
letterboxed inside the portrait canvas — paper-white bands across the top and bottom (confirmed on
"Callum's Curious Zoo Expedition" page 38, where ~12% of the height at each end was blank, and the
user couldn't get rid of it by asking: edit-mode just preserves the bands and prompt wording is
unreliable). KDP flags such bands as insufficient bleed, and they look like an unfinished page.

Prompts can't guarantee this, so it is fixed in code: trim the blank bands, then — rather than
cropping the scene's sides, which would slice off the characters when the real artwork is close to
square — rebuild the missing top/bottom (or left/right) by mirroring the scene's own edge and fading
into a blur, so the extension reads as soft sky / ground instead of a repeated picture.
"""

from PIL import Image, ImageChops, ImageFilter, ImageOps

# A row/column counts as blank paper only if it is near-white AND nearly uniform. Measured on the
# real letterboxed page: blank rows were brightness ~253.9 with std < 1, real artwork rows (even
# pale snow) were < 235 with std > 3 — a wide gap, so this threshold is not delicate.
BLANK_MIN_BRIGHTNESS = 247
BLANK_MAX_STD = 2.5

# Ignore thin white edges (a scan line, a hairline of margin): only strips this thick, as a
# fraction of the image dimension, are treated as letterbox bands.
MIN_BAND_FRACTION = 0.015

# The band's boundary rows are anti-aliased blends of paper and artwork; drop a few extra pixels
# inside so no pale fringe survives.
BAND_FRINGE_PX = 3

# Never trim more than this share of one dimension (an almost-entirely-white image is not a
# letterboxed scene — leave it alone rather than shrink it to a sliver).
MAX_TRIM_FRACTION = 0.45

# After trimming, rebuild missing area only when the aspect ratio is off by more than this, and
# only up to this much of the content's size — beyond that the mirrored area would dominate the
# page, so fall back to the normal crop instead.
ASPECT_TOLERANCE = 0.10
MAX_EXTEND_FRACTION = 0.5


def _line_is_blank(values):
    """values: per-pixel min-channel brightness along one row/column (a list/bytes)."""
    n = len(values)
    mean = sum(values) / n
    if mean < BLANK_MIN_BRIGHTNESS:
        return False
    variance = sum((v - mean) ** 2 for v in values) / n
    return variance ** 0.5 <= BLANK_MAX_STD


def _blank_run_from_start(lines):
    count = 0
    for line in lines:
        if not _line_is_blank(line):
            break
        count += 1
    return count


def trim_blank_bands(img):
    """Crops off paper-white letterbox/pillarbox bands on any side."""
    w, h = img.size
    # Min-channel brightness, so a tinted-but-bright pixel still counts as non-blank.
    r, g, b = img.convert("RGB").split()
    data = ImageChops.darker(ImageChops.darker(r, g), b).load()

    def row(y):
        return [data[x, y] for x in range(w)]

    def col(x):
        return [data[x, y] for y in range(h)]

    top = _blank_run_from_start(row(y) for y in range(h))
    bottom = _blank_run_from_start(row(y) for y in range(h - 1, -1, -1))
    left = _blank_run_from_start(col(x) for x in range(w))
    right = _blank_run_from_start(col(x) for x in range(w - 1, -1, -1))

    # Fully blank image: nothing sensible to trim to.
    if top >= h or left >= w:
        return img

    def significant(run, dim):
        if run < dim * MIN_BAND_FRACTION:
            return 0
        return run + BAND_FRINGE_PX

    top_t, bottom_t = significant(top, h), significant(bottom, h)
    left_t, right_t = significant(left, w), significant(right, w)

    if top_t + bottom_t > h * MAX_TRIM_FRACTION or left_t + right_t > w * MAX_TRIM_FRACTION:
        return img
    if not (top_t or bottom_t or left_t or right_t):
        return img

    return img.crop((left_t, top_t, w - right_t, h - bottom_t))


# Rows (as a fraction of the artwork's height) copied from right at the seam to build the
# extension. Kept thin on purpose: a strip as tall as the whole gap reached back into the artwork's
# subjects and mirrored them (blurry ghosts of feet and a hat showed up on the first attempt),
# whereas the few rows hugging the edge are almost always plain sky or ground.
SEAM_STRIP_FRACTION = 0.04


def _soft_fill(img, gap, at_top):
    """Builds a gap-tall extension for the top or bottom edge of `img`: a thin edge strip tiled
    outward by alternating mirrors (so it stays continuous with the artwork and with itself), then
    faded from sharp at the seam to fully blurred at the far end so it reads as soft colour."""
    w, h = img.size
    s = max(4, min(gap, round(h * SEAM_STRIP_FRACTION)))
    strip = img.crop((0, 0, w, s)) if at_top else img.crop((0, h - s, w, h))
    mirrored = ImageOps.flip(strip)

    fill = Image.new("RGB", (w, gap))
    tiles = -(-gap // s)  # ceil
    for k in range(tiles):
        tile = mirrored if k % 2 == 0 else strip  # first tile (touching the seam) is the mirror
        y = gap - (k + 1) * s if at_top else k * s
        fill.paste(tile, (0, y))  # negative / overflowing y is clipped by paste

    blurred = fill.filter(ImageFilter.GaussianBlur(radius=max(8, gap * 0.15)))
    # Mask: 0 (sharp) at the seam -> 255 (blurred) at the far end, fully blurred by 60% of the way.
    ramp = Image.linear_gradient("L")  # black at top -> white at bottom
    if at_top:
        ramp = ImageOps.flip(ramp)  # far end is the top edge
    mask = ramp.resize(fill.size).point(lambda v: min(255, int(v / 0.6)))
    return Image.composite(blurred, fill, mask)


def _extend_vertical(img, new_h):
    w, h = img.size
    gap = new_h - h
    top_gap = gap // 2
    bottom_gap = gap - top_gap
    canvas = Image.new("RGB", (w, new_h))
    canvas.paste(img, (0, top_gap))
    if top_gap:
        canvas.paste(_soft_fill(img, top_gap, at_top=True), (0, 0))
    if bottom_gap:
        canvas.paste(_soft_fill(img, bottom_gap, at_top=False), (0, top_gap + h))
    return canvas


def _extend_horizontal(img, new_w):
    return _extend_vertical(img.transpose(Image.ROTATE_90), new_w).transpose(Image.ROTATE_270)


def fit_to_aspect(img, target_aspect):
    """Trims blank bands, then (if the remaining scene's shape is far from target_aspect, width /
    height) rebuilds the missing margin by soft mirroring instead of cropping the scene. Returns
    the original image object unchanged when nothing needed doing."""
    original = img
    img = trim_blank_bands(img.convert("RGB"))
    w, h = img.size
    aspect = w / h

    if aspect > target_aspect * (1 + ASPECT_TOLERANCE):
        new_h = round(w / target_aspect)
        if new_h - h <= h * MAX_EXTEND_FRACTION:
            return _extend_vertical(img, new_h)
    elif aspect < target_aspect * (1 - ASPECT_TOLERANCE):
        new_w = round(h * target_aspect)
        if new_w - w <= w * MAX_EXTEND_FRACTION:
            return _extend_horizontal(img, new_w)
    return original if img.size == original.size else img


def normalize_file(path, target_aspect, quality=95):
    """Rewrites an on-disk page image in place when (and only when) it needed fixing. Returns True
    if the file was changed. Never raises — a failed clean-up must not break generation."""
    try:
        original = Image.open(path).convert("RGB")
        fixed = fit_to_aspect(original, target_aspect)
        if fixed is original:
            return False
        fixed.save(path, format="JPEG", quality=quality)
        return True
    except Exception:
        return False
