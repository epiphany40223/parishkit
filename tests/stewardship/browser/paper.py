"""What a reader finds on the sheets of a PDF that Chromium printed.

Only what these tests need of the format, as no PDF reader is installed with
them: Chromium's own drawing commands, one to a line.
"""

import re
import zlib

NUMBER = re.compile(r"-?\d*\.?\d+$")
# A font's name, letters as hexadecimal codes, a number, any other word.
TOKEN = re.compile(r"/[^\s/<>\[\]()]+|<[0-9A-Fa-f]*>|[^\s/<>\[\]()]+")


def _objects(pdf):
    """Each object's dictionary and its unpacked stream, by number."""
    found = {}
    for number, body in re.findall(rb"(\d+) 0 obj(.*?)endobj", pdf, re.S):
        head, _, data = body.partition(b"stream")
        if b"FlateDecode" in head and data:
            data = zlib.decompressobj().decompress(data.lstrip(b"\r\n"))
        found[int(number)] = (head, data)
    return found


def _fonts(objects):
    """Each font's code length and letters: its /ToUnicode table says which
    letters its glyph numbers draw."""
    fonts = {}
    for head, _ in list(objects.values()):
        for name, number in re.findall(rb"/(F\d+) (\d+) 0 R", head):
            table = re.search(rb"/ToUnicode (\d+) 0 R", objects[int(number)][0])
            letters = {}
            source = objects[int(table[1])][1] if table else b""
            for part in re.findall(rb"beginbfchar(.*?)endbfchar", source, re.S):
                for code, text in re.findall(rb"<(\w+)>\s*<(\w+)>", part):
                    letters[int(code, 16)] = bytes.fromhex(text.decode()).decode(
                        "utf-16-be"
                    )
            for part in re.findall(rb"beginbfrange(.*?)endbfrange", source, re.S):
                row = rb"<(\w+)>\s*<(\w+)>\s*<(\w+)>"
                for first, last, text in re.findall(row, part):
                    for step in range(int(last, 16) - int(first, 16) + 1):
                        letters[int(first, 16) + step] = chr(int(text, 16) + step)
            wide = b"/Type0" in objects[int(number)][0]
            fonts[name.decode()] = (4 if wide else 2, letters)
    return fonts


def _drawings(objects):
    """Every stream that draws text: a page's, or a part's drawn apart."""
    return [
        data.decode("latin-1")
        for head, data in objects.values()
        if b"/Font" not in head and re.search(rb"\bT[jJ]\b", data)
    ]


def printed(pdf):
    """All the letters in ``pdf``, without spaces, hidden or not."""
    objects = _objects(pdf)
    fonts, out = _fonts(objects), []
    for data in _drawings(objects):
        size, letters = 4, {}
        for font, code in re.findall(r"/(F\d+) [\d.]+ Tf|<([0-9A-Fa-f]+)>", data):
            if font:
                size, letters = fonts[font]
                continue
            out += _letters(code, size, letters)
    return re.sub(r"\s", "", "".join(out))


def _letters(code, size, letters):
    """What each code of a drawn text stands for."""
    return [
        letters.get(int(code[at : at + size], 16), "")
        for at in range(0, len(code), size)
    ]


def _times(new, old):
    """The two transformations one after the other, as PDF's cm does."""
    a, b, c, d, e, f = new
    g, h, i, j, k, m = old
    return (
        a * g + b * i,
        a * h + b * j,
        c * g + d * i,
        c * h + d * j,
        e * g + f * i + k,
        e * h + f * j + m,
    )


def _box(points):
    """The box round some points: left, bottom, right, top."""
    across, up = zip(*points, strict=True)
    return min(across), min(up), max(across), max(up)


def _inside(point, box):
    """Whether a point lies in a box."""
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def seen(pdf):
    """What can be read on each page of ``pdf``, without spaces.

    Left out is a letter not wholly inside what shows (a column cut off, a
    text scrolled out of its box, a line cut through at the foot of a sheet)
    and one that something filled was drawn over. A letter's place within its
    text is an estimate, a little short.
    """
    objects = _objects(pdf)
    fonts = _fonts(objects)
    return [_seen(data, fonts) for data in _drawings(objects)]


def _seen(data, fonts):
    """``seen`` for one page's drawing commands."""
    place, clip, saved = (1, 0, 0, 1, 0, 0), None, []
    path, clipping, stack, letters = [], False, [], []
    font, scale, line = (4, {}), 0, place
    for token in TOKEN.findall(data):
        if NUMBER.match(token):
            stack.append(float(token))
            continue
        if token[0] in "/<":
            stack.append(token)
            continue
        if token == "q":
            saved.append((place, clip))
        elif token == "Q":
            place, clip = saved.pop()
        elif token == "cm":
            place = _times(stack[-6:], place)
        elif token in ("m", "l", "c", "re"):
            if token == "re":
                x, y, wide, high = stack[-4:]
                corners = [(x, y), (x + wide, y + high)]
            else:
                corners = [stack[-2:]]
            path += [_times((1, 0, 0, 1, *each), place)[4:] for each in corners]
        elif token in ("W", "W*"):
            clipping = True
        elif token in ("n", "f", "f*", "S", "s", "B", "B*"):
            box = _box(path) if path else None
            if box and token in ("f", "f*", "B", "B*"):
                letters = [each for each in letters if not _inside(each[1], box)]
            if box and clipping:
                clip = box if clip is None else _within(clip, box)
            path, clipping = [], False
        elif token == "Tf":
            font, scale = fonts[stack[-2][1:]], stack[-1]
        elif token == "Tm":
            line = tuple(stack[-6:])
        elif token == "Td":
            line = _times((1, 0, 0, 1, *stack[-2:]), line)
        elif token == "Tj":
            for at, letter in enumerate(_letters(stack[-1][1:-1], *font)):
                # The foot, the middle and the head of a letter.
                foot, spot, head = (
                    _times(_times((1, 0, 0, 1, x, scale * up), line), place)[4:]
                    for x in ((at + 0.5) * scale / 2,)
                    for up in (0, 0.25, 0.7)
                )
                if clip is None or (_inside(foot, clip) and _inside(head, clip)):
                    letters.append((letter, spot))
        stack = []
    return re.sub(r"\s", "", "".join(letter for letter, _ in letters))


def _within(one, other):
    """What two boxes share."""
    return (
        max(one[0], other[0]),
        max(one[1], other[1]),
        min(one[2], other[2]),
        min(one[3], other[3]),
    )
