"""
Viewer annotations: checks on the annotated key image the viewer uploads, and the image filed in the patient's
record (the key image with a caption band: patient, study, series and slice, author, measurements and note).
"""
import io
import textwrap

from django.utils import timezone

MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_SIDE = 6000
MAX_ANNOTATIONS = 500
MAX_ANNOTATIONS_JSON = 2 * 1024 * 1024
MAX_MEASUREMENTS = 500

CAPTION_MIN_WIDTH = 720
PADDING = 18


class SnapshotError(ValueError):
    pass


def check_snapshot(data):
    """The uploaded key image must be a real PNG of reasonable size. Returns (width, height)."""
    from PIL import Image, UnidentifiedImageError

    if len(data) > MAX_SNAPSHOT_BYTES:
        raise SnapshotError(f"The annotated image is larger than {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MB.")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG":
                raise SnapshotError("The annotated image must be a PNG.")
            width, height = image.size
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise SnapshotError("The annotated image could not be read.") from exc
    if not (0 < width <= MAX_SNAPSHOT_SIDE and 0 < height <= MAX_SNAPSHOT_SIDE):
        raise SnapshotError("The annotated image has an invalid size.")
    return width, height


def _font(size):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except (TypeError, OSError):  # Pillow built without FreeType
        return ImageFont.load_default()


def _wrap(draw, text, font, width):
    """Lines of `text` that fit in `width` pixels (paragraphs kept)."""
    lines = []
    for paragraph in (text or "").splitlines() or [""]:
        if not paragraph.strip():
            lines.append("")
            continue
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}".strip()
            if draw.textlength(candidate, font=font) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            # A single word wider than the line is cut into pieces.
            while draw.textlength(word, font=font) > width and len(word) > 1:
                cut = max(1, int(len(word) * width / draw.textlength(word, font=font)))
                lines.append(word[:cut])
                word = word[cut:]
            current = word
        lines.append(current)
    return lines


def caption_lines(annotation):
    """(heading, [(label, text)], measurements, note) for the record image."""
    study = annotation.study
    patient = study.patient
    author = annotation.created_by
    author_name = (author.get_full_name() or author.get_username()) if author else ""
    instance = annotation.instance
    series = (instance.series_description if instance else "") or "Series"
    slice_label = f"image {instance.instance_number}" if instance and instance.instance_number else ""
    rows = [
        ("Patient", f"{patient.full_name} · MRN {patient.mrn}" if patient else "Not linked to a patient"),
        ("Study", " · ".join(filter(None, [study.study_description, study.modality, study.study_date])) or "—"),
        ("Series", " · ".join(filter(None, [series, slice_label]))),
        ("Annotated by", f"{author_name} · {timezone.localtime(annotation.created_at):%Y-%m-%d %H:%M}"),
    ]
    measurements = [
        f"{m.get('label') or m.get('tool') or 'Measurement'}: {m.get('text', '')}".strip()
        for m in annotation.measurements if isinstance(m, dict)
    ]
    return annotation.title, rows, measurements, annotation.note


def record_image(annotation):
    """PNG bytes: the annotated key image with its caption band below, for the patient's record."""
    from PIL import Image, ImageDraw

    with annotation.snapshot.open("rb") as handle:
        snapshot = Image.open(io.BytesIO(handle.read())).convert("RGB")

    width = max(snapshot.width, CAPTION_MIN_WIDTH)
    text_width = width - 2 * PADDING
    title_font, label_font, body_font = _font(22), _font(15), _font(15)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    title, rows, measurements, note = caption_lines(annotation)

    blocks = [("title", line) for line in _wrap(probe, title, title_font, text_width)]
    for label, value in rows:
        blocks += [("row", (label if k == 0 else "", line))
                   for k, line in enumerate(_wrap(probe, value, body_font, text_width - 130))]
    if measurements:
        blocks.append(("heading", "Measurements"))
        for item in measurements:
            blocks += [("body", ("• " if k == 0 else "  ") + line)
                       for k, line in enumerate(_wrap(probe, item, body_font, text_width - 20))]
    if note.strip():
        blocks.append(("heading", "Note"))
        blocks += [("body", line) for line in _wrap(probe, note, body_font, text_width)]

    line_height = {"title": 30, "row": 22, "heading": 30, "body": 22}
    caption_height = PADDING * 2 + sum(line_height[kind] for kind, _ in blocks)
    canvas = Image.new("RGB", (width, snapshot.height + caption_height), "white")
    canvas.paste(snapshot, ((width - snapshot.width) // 2, 0))
    draw = ImageDraw.Draw(canvas)
    y = snapshot.height + PADDING
    for kind, value in blocks:
        if kind == "title":
            draw.text((PADDING, y), value, fill="#111827", font=title_font)
        elif kind == "row":
            label, text = value
            draw.text((PADDING, y), label, fill="#6b7280", font=label_font)
            draw.text((PADDING + 130, y), text, fill="#111827", font=body_font)
        elif kind == "heading":
            draw.text((PADDING, y + 8), value, fill="#374151", font=label_font)
        else:
            draw.text((PADDING, y), value, fill="#111827", font=body_font)
        y += line_height[kind]

    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    return output.getvalue()


def short(text, limit):
    return textwrap.shorten(text, width=limit, placeholder="…") if len(text) > limit else text
