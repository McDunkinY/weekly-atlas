"""Shared by build-places.py, check-places.py and anyone reading a places file in Python.

The rules here are the file's contract with apps (README, "Offline search"):
- coordinates are integers in millionths of a degree (COORD_SCALE);
- `cell` is a grid of 0.01 degrees (CELL_DEGREES), see cell();
- the search table's docid is row id * 8 + table code (TABLE_CODES);
- `range.geom` is a list of zigzag varints, see encode_line() / decode_line();
- every indexed text also holds the other spellings of its words (ALTERNATES), so a query needs no
  rewriting: "N Calispel St" and "North Calispel Street" both match.
"""
import re
import unicodedata

COORD_SCALE = 1_000_000
CELL_DEGREES = 0.01
CELL_COLUMNS = 36_000  # 360 / CELL_DEGREES
TABLE_CODES = {"addr": 1, "poi": 2, "place": 3, "street": 4}
CODE_TABLES = {v: k for k, v in TABLE_CODES.items()}

# Common short forms in US street names (USPS Publication 28) and place names. Each pair works both
# ways. A word can have more than one long form ("St" is Street or Saint).
_PAIRS = """
north n | south s | east e | west w | northeast ne | northwest nw | southeast se | southwest sw
street st | saint st | avenue ave | avenue av | boulevard blvd | road rd | drive dr | lane ln
court ct | place pl | terrace ter | highway hwy | parkway pkwy | circle cir | square sq
trail trl | expressway expy | freeway fwy | crescent cres | alley aly | point pt | mount mt
mountain mtn | fort ft | center ctr | centre ctr | heights hts | junction jct | route rte
lake lk | creek crk | ridge rdg | valley vly | springs spgs | spring spg | island is
causeway cswy | crossing xing | grove grv | harbor hbr | hollow holw | landing lndg | meadows mdws
plaza plz | station sta | turnpike tpke | village vlg | view vw | estates est | park pk
loop lp | way wy | bridge brg | canyon cyn | county co | national natl | memorial mem
university univ | hospital hosp | international intl | airport arpt | elementary elem
first 1st | second 2nd | third 3rd | fourth 4th | fifth 5th | sixth 6th | seventh 7th
eighth 8th | ninth 9th | tenth 10th
"""
ALTERNATES = {}
for _pair in _PAIRS.replace("\n", "|").split("|"):
    _words = _pair.split()
    if len(_words) == 2:
        a, b = _words
        ALTERNATES.setdefault(a, set()).add(b)
        ALTERNATES.setdefault(b, set()).add(a)

# Canonical form used only to match TIGER names to OpenStreetMap names (never stored).
_CANON = {}
for _pair in _PAIRS.replace("\n", "|").split("|"):
    _words = _pair.split()
    if len(_words) == 2:
        _CANON.setdefault(_words[0], _words[1])


def fold(text):
    """Lower case, accents removed: what SQLite's unicode61 tokenizer does to each word."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def tokens(text):
    """Words as the unicode61 tokenizer splits them (letters and digits; everything else separates)."""
    return re.findall(r"[^\W_]+", fold(text or ""))


def search_text(*parts):
    """The text indexed for one row: its own words, then the other spellings of those words."""
    words = []
    for p in parts:
        if p:
            words += tokens(str(p))
    extra = []
    seen = set(words)
    for w in words:
        for alt in sorted(ALTERNATES.get(w, ())):
            if alt not in seen:
                seen.add(alt)
                extra.append(alt)
    return " ".join(words + extra)


def name_key(name):
    """Street name reduced to a canonical form, to match "N Calispel St" to "North Calispel Street"."""
    return " ".join(_CANON.get(w, w) for w in tokens(name))


def cell(lat, lon):
    """Grid cell of a point (lat, lon in degrees): row * 36000 + column, each 0.01 degree."""
    return int((lat + 90) / CELL_DEGREES) * CELL_COLUMNS + int((lon + 180) / CELL_DEGREES)


def to_int(deg):
    return int(round(deg * COORD_SCALE))


def _zigzag(n):
    return (n << 1) ^ (n >> 63)


def _unzigzag(n):
    return (n >> 1) ^ -(n & 1)


def encode_line(coords):
    """[(lon, lat), ...] in degrees -> bytes: zigzag varints of lon, lat in millionths of a degree,
    the first point as it is and each later one as the difference from the one before."""
    out = bytearray()
    plon = plat = 0
    for lon, lat in coords:
        ilon, ilat = to_int(lon), to_int(lat)
        for v in (ilon - plon, ilat - plat):
            v = _zigzag(v)
            while v >= 0x80:
                out.append((v & 0x7F) | 0x80)
                v >>= 7
            out.append(v)
        plon, plat = ilon, ilat
    return bytes(out)


def decode_line(blob):
    """Inverse of encode_line: [(lon, lat), ...] in degrees."""
    values, v, shift = [], 0, 0
    for b in blob:
        v |= (b & 0x7F) << shift
        if b & 0x80:
            shift += 7
        else:
            values.append(_unzigzag(v))
            v, shift = 0, 0
    coords, lon, lat = [], 0, 0
    for i in range(0, len(values), 2):
        lon += values[i]
        lat += values[i + 1]
        coords.append((lon / COORD_SCALE, lat / COORD_SCALE))
    return coords
