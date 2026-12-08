"""THE OBJECT AND MATERIAL CHECK of a describer's reading (operator,
2026-12-07, "A": "Yes, go with A"; app/hold/attribution.py, check version 3).

The campaign of 2026-12-07 scored 88 descriptions of the Met claim by claim:
28 of the 173 wrong claims said what the record's own object name or medium
contradicts — shoe buckles read as "belt or harness" buckles or "brooches", a
shield as "a dish or tray", schist as "ceramic", cherry as "walnut", gilding
on an ungilded copper alloy. These rules find them, so the attribution
check's correction (the model rewrites, what still disagrees is cut) reaches
them too. On that sample they flag 16 descriptions, every one of them a wrong
claim the scorer had found, and nothing it had found right (measured on the
same sample the rules were written from: campaign 2 measures them fresh).

- MATERIAL: a material said of the work itself ("made of X", "appears to be
  X", "likely X", "an X object"), with the alternatives that follow it ("X or
  Y"), disagrees when none of them is a material the record's medium names or
  covers ("copper alloy" covers bronze and brass, "gilt" gold). A generic word
  ("stone", "metal") agrees with any member of its class the medium names, a
  member with a medium that names only the class. A colour ("silver-toned")
  is not a material; a part named by its material ("a glass panel") is not
  the work and is not checked, nor is a flat work's medium ("oil on canvas",
  a print, a photograph), whose materials are depicted. Textiles are
  checked only where the medium names fibres alone ("Silk", "Camelid hair"):
  a medium naming threads on a ground ("metal wrapped thread; brocaded")
  does not name the ground. A medium that leaves its materials open
  ("various materials", "mixed media") contradicts nothing. A material said
  of a part ("possibly ivory or bone pads") is not the work's.
- TECHNIQUE (version 3): a print's technique ("likely an etching") disagrees
  when the record's medium names another ("Wood engraving", "Mezzotint").
- OBJECT: what the description says the work IS ("this is a", "the image
  shows", "appears to be", "possibly from a") disagrees when it names a kind
  of object none of the record's names (its object name, title,
  classification) is of the same kind. What the record names as no listed
  kind ("Figure", "Disk") is never contradicted.

Pure functions of (text, record values), deterministic, no model.

STANDARD, WRITTEN DOWN (CLAUDE.md, "do not reinvent the wheel"): the
material classes and the object kinds are hand-made subsets of the Getty
AAT's Materials and Objects facets. Adopting AAT would mean mapping the
Met's free-text medium and object names to AAT ids and walking its
hierarchy, which would pay once the check reaches past the Met's
decorative arts, where these lists stop.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable


def fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))

# ---- materials: word -> class; GENERIC words name a class only
MAT: dict[str, str] = {}


def _m(cls: str, *ws: str) -> None:
    for w in ws:
        MAT[w] = cls


_m("stone", "marble", "granite", "limestone", "sandstone", "basalt", "alabaster", "diorite",
   "quartzite", "schist", "steatite", "soapstone", "jade", "jadeite", "nephrite", "porphyry", "slate",
   "phyllite", "argillite", "malachite", "lapis lazuli", "obsidian", "flint", "chert", "stone")
_m("ceramic", "ceramic", "porcelain", "terracotta", "terra-cotta", "earthenware", "stoneware",
   "faience", "clay", "pottery", "brick")
_m("earth", "mud", "unfired clay")
_m("plaster", "plaster", "stucco")
_m("paper", "papyrus", "parchment", "vellum")
_m("fibre", "silk", "cotton", "linen", "wool", "camelid hair", "hair", "plant fibers", "plant fibres",
   "plant fiber", "plant fibre", "raffia", "hemp", "jute")
_m("metal", "metal", "bronze", "brass", "copper", "iron", "steel", "silver", "gold", "pewter", "tin",
   "lead")
_m("gilt", "gilt", "gilded", "gilding")
_m("wood", "wood", "wooden", "oak", "walnut", "pine", "poplar", "limewood", "boxwood", "ebony",
   "mahogany", "cedar", "cherry", "maple", "birch", "rosewood", "ash", "beech", "teak", "spruce", "fir",
   "cypress", "pearwood", "fruitwood", "lacewood", "willow", "bamboo")
_m("glass", "glass", "crystal")
_m("ivory", "ivory", "bone")
_m("shell", "shell", "mother-of-pearl", "nacre", "abalone")
GENERIC: set[str] = {"stone", "ceramic", "metal", "wood", "wooden", "glass", "clay"}
#: what a medium word also covers
COVERS: dict[str, set[str]] = {"copper alloy": {"bronze", "brass", "copper"}, "steel": {"iron"}, "iron": {"steel"},
          "gold": {"gilt", "gilded", "gilding"}, "gilt": {"gold", "gilded", "gilding"},
          "earthenware": {"clay", "terracotta", "faience"},
          "stoneware": {"clay"}, "porcelain": {"clay"}, "jadeite": {"jade"}, "nephrite": {"jade"},
          "jade": {"jadeite", "nephrite"}, "paste": {"glass", "crystal"}, "rock crystal": {"crystal"},
          "phyllite": {"schist", "slate"}, "lattimo": {"glass"},
          "bronze": {"brass", "copper"}, "brass": {"bronze", "copper"}, "copper": {"bronze", "brass"},
          "bone china": {"porcelain"}, "steatite": {"soapstone"}, "soapstone": {"steatite"},
          "terracotta": {"clay", "earthenware", "terra-cotta"}, "terra-cotta": {"terracotta", "clay"},
          "abalone": {"mother-of-pearl", "nacre", "shell"}, "mother-of-pearl": {"nacre", "shell", "abalone"},
          "lead": {"pewter"}, "pewter": {"lead", "tin"}, "pottery": {"clay", "ceramic", "earthenware"},
          "camelid": {"hair", "wool"}}
#: a medium that leaves its materials open names none to contradict
_OPEN = re.compile(r"\b(?:various|mixed|other|assorted)\s+(?:materials?|media)\b|\bmixed[- ]media\b|\betc\b", re.I)
#: a medium naming threads on a ground, whose ground it does not name
_THREADS = re.compile(r"thread|brocad|embroider|appliqu|woven with|lam[eé]\b", re.I)
_MATW = "|".join(sorted(map(re.escape, MAT), key=len, reverse=True))
_IDENT_NOUNS = r"(?:objects?|pieces?|items?|artifacts?|artefacts?|vessels?|sculptures?|statues?|figurines?)"
#: the cues that say what the work is made of (Architecture's B1, 2026-12-07:
#: each verb takes its whitespace before the material)
_CUES_MADE = (r"(?:made (?:of|from|in)|carved (?:from|in|out of|of)|cast in|crafted (?:from|of|in)|"
              r"fashioned (?:from|of)|sculpted (?:from|in)|constructed (?:of|from)|formed (?:of|from))\s+"
              r"|(?:appears?|seems?|may|might|could) (?:to )?be (?:made (?:of|from) |of )?"
              r"|(?:is|are) (?:likely|probably|possibly) (?:made (?:of|from) )?"
              r"|(?:likely|probably|possibly) ")
#: gilding is checked only as what the work is said to be made of ("gilt
#: bronze", "made of gilded copper"; Architecture's B2): a gilded rim is a
#: part, and what the record does not state is never contradicted
_GILT = r"(?:(gilt|gilded)\s+)?"
_SAID = re.compile(
    rf"\b(?:{_CUES_MADE})"
    rf"(?:(?:a|an|the)\s+)?(?:(?:[\w-]+\s+)?(?:fragment|piece|block|slab|chunk|sherd|shard)s? of\s+)?"
    rf"{_GILT}(?:(?!or\b)[\w-]+ )?({_MATW})\b"
    rf"(?![-](?:colou?red|toned?|like|hued|plated))(?=\s*(?:[,.;:)\u2014]|or\b|and\b|with\b|$)|\s+{_IDENT_NOUNS}\b)"
    rf"|\b{_GILT}({_MATW})\s+{_IDENT_NOUNS}\b",
    re.I)
#: after the said material and its alternatives, a noun that is not the work
#: makes the material a part's ("ivory or bone pads", version 3); a noun that
#: names the work itself ("a bronze sculpture", "a marble statue") does not
#: (Architecture's review of #1286: the first version silenced those)
_PART_AFTER = re.compile(rf"^\s+(?!and\b|with\b|or\b|in\b|of\b|that\b|which\b|{_IDENT_NOUNS}\b)[a-z]", re.I)
#: the alternatives that follow a said material: "basalt or similar volcanic rock"
_ALT = re.compile(rf"^(?:\s*(?:,|or|,\s*or)\s+(?:(?:a|an)\s+)?(?:[\w-]+\s+)?({_MATW})\b)", re.I)
_FLAT = re.compile(r"\bon (?:canvas|panel|paper|wood|silk|vellum|parchment|copper)\b|\bprint\b|photograph", re.I)


def medium_words(medium: str) -> set[str]:
    m = fold(medium)
    have = set()
    for w in MAT:
        if re.search(rf"\b{re.escape(w)}\b", m):
            have.add(w)
    for k, v in COVERS.items():
        if re.search(rf"\b{re.escape(k)}\b", m):
            have |= v
    return have


def material_agrees(w: str, have: set[str]) -> bool:
    w = w.lower()
    if w in have:
        return True
    cls = MAT[w]
    if w in GENERIC or w == "clay":
        return any(MAT.get(h) == cls for h in have) or (cls == "metal" and "gilt" in {MAT.get(h) for h in have})
    # the medium names the class only ("Stone", "metal"): a member is not contradicted
    if any(h in GENERIC and MAT.get(h) == cls for h in have):
        return True
    return False


def materials(text: str, medium: str) -> list[tuple[int, int, str]]:
    """The materials `text` says of the work that the record's `medium`
    contradicts, as (start, end, said)."""
    if not medium.strip() or _FLAT.search(medium) or _OPEN.search(medium):
        return []
    have = medium_words(medium)
    if not have:
        return []
    # fibres only where the medium names fibres alone (version 3)
    fibres = {MAT[h] for h in have if h in MAT} == {"fibre"} and not _THREADS.search(medium)
    out = []
    for m in _SAID.finditer(text):
        gilt = m.group(1) or m.group(3)
        ws = [m.group(2) or m.group(4)]
        at = m.end()
        while (a := _ALT.match(text[at:])):
            ws.append(a.group(1))
            at += a.end()
        if m.group(2) and _PART_AFTER.match(text[at:]):
            continue                      # "possibly ivory or bone pads": a part's
        if any(MAT[w.lower()] == "fibre" for w in ws) and not fibres:
            continue
        if not any(material_agrees(w, have) for w in ws) or (gilt and not material_agrees(gilt, have)):
            out.append((m.start(), m.end(), m.group(0)))
    return out


# ---- a print's technique (version 3): what the medium names it
TECH: dict[str, str] = {w: w for w in (
    "etching", "engraving", "wood engraving", "woodcut", "linocut", "lithograph", "mezzotint", "aquatint",
    "drypoint", "screenprint", "monotype", "stipple engraving", "chromolithograph", "photogravure")}
#: what a medium's technique also is
TECH_COVERS: dict[str, set[str]] = {
    "wood engraving": {"engraving", "woodcut"}, "stipple engraving": {"engraving"},
    "chromolithograph": {"lithograph"}, "color lithograph": {"lithograph", "chromolithograph"},
    "colour lithograph": {"lithograph", "chromolithograph"}, "lithography": {"lithograph"},
    "screen print": {"screenprint"}, "photogravure": {"engraving"}, "linoleum cut": {"linocut"}}
#: the Met's own words for a lithograph whose colours were PRINTED ("Lithograph printed in
#: colors", "... in five colors"): a chromolithograph; a hand-coloured one is not
_PRINTED_IN_COLOURS = re.compile(r"\blithograph(?:y|s)?\b[^;]*?\bprinted in (?:[a-z]+ )?colou?rs?\b")
_TECHW = "|".join(sorted(map(re.escape, TECH), key=len, reverse=True))
_SAID_TECH = re.compile(
    r"\b(?:(?:appears?|seems?) to be|(?:may|might|could) be|(?:is|are) (?:likely|probably|possibly)|likely|probably|possibly|"
    r"this is|it is|executed as|made as|printed as)\s+(?:(?:a|an)\s+)?(?:[\w-]+\s+)?"
    rf"({_TECHW})s?\b",
    re.I)
_ALT_TECH = re.compile(rf"^\s*(?:,|or|,\s*or)\s+(?:(?:a|an)\s+)?(?:[\w-]+\s+)?({_TECHW})s?\b", re.I)


def techniques(text: str, medium: str) -> list[tuple[int, int, str]]:
    """The print techniques `text` says of the work that the record's
    `medium` contradicts, as (start, end, said); none where the medium names
    no technique."""
    m_ = fold(medium)
    have = {w for w in TECH if re.search(rf"\b{re.escape(w)}s?\b", m_)}
    for k, v in TECH_COVERS.items():
        if re.search(rf"\b{re.escape(k)}\b", m_):
            have |= v | ({k} if k in TECH else set())
    if _PRINTED_IN_COLOURS.search(m_):
        have |= {"lithograph", "chromolithograph"}
    if not have:
        return []
    out = []
    for m in _SAID_TECH.finditer(text):
        ws = [m.group(1).lower()]
        at = m.end()
        while (a := _ALT_TECH.match(text[at:])):
            ws.append(a.group(1).lower())
            at += a.end()
        if not any(w in have for w in ws):
            out.append((m.start(), m.end(), m.group(0)))
    return out


# ---- object kinds: groups of words naming the same kind
GROUPS: list[set[str]] = [
    {"bowl", "tazza", "compote"}, {"cup", "beaker", "mug", "teacup"},
    {"goblet", "chalice", "tazza", "compote", "stem cup", "standing cup"},
    {"vase"}, {"jar"}, {"ewer", "jug", "pitcher"}, {"teapot", "teakettle", "kettle"},
    {"dish", "plate", "platter", "charger", "saucer", "tray"},
    {"box", "casket", "snuffbox", "case", "coffer"}, {"bottle", "flask"},
    {"shoe", "shoes", "slipper", "clog", "boot", "sandal", "footwear"}, {"buckle", "buckles"},
    {"belt", "girdle", "harness"}, {"brooch", "brooches", "pin", "hairpin", "badge"},
    {"hat", "helmet", "jingasa"},
    {"robe", "gown", "dress", "ensemble", "garment", "jacket", "entari", "robe a la francaise"},
    {"corset", "stays", "bodice"},
    {"sword", "smallsword", "rapier", "sabre", "saber", "dagger", "knife"},
    {"shield", "buckler", "dhal"}, {"gauntlet", "glove"},
    {"gun", "carbine", "musket", "rifle", "pistol", "firearm"}, {"ax", "axe", "palstave"},
    {"chair", "stool", "bench", "seat", "furniture"}, {"table", "furniture"},
    {"bookcase", "cabinet", "cupboard", "furniture"}, {"firescreen", "screen", "furniture"},
    {"reliquary"}, {"mold", "mould"},
    # version 3: the Met's vase shapes and its instruments
    {"vase", "hydria", "pelike", "amphora", "krater", "lekythos", "stamnos", "oinochoe", "kylix", "skyphos",
     "alabastron", "aryballos", "pyxis", "lekanis"},
    {"piano", "pianoforte", "fortepiano"}, {"harpsichord", "virginal", "spinet", "clavichord"},
    {"guitar"}, {"violin", "viola", "fiddle", "cello", "violoncello"}, {"lute", "mandolin", "oud"},
    {"flute", "recorder", "fife", "piccolo"}, {"clarinet"}, {"oboe", "shawm"}, {"bassoon"},
    {"trumpet", "cornet", "bugle"}, {"horn"}, {"trombone"}, {"drum"}, {"harp"}, {"zither", "koto", "qin"},
]
KIND: dict[str, set[int]] = {}
for i, g in enumerate(GROUPS):
    for w in g:
        KIND.setdefault(w, set()).add(i)
_KW = "|".join(sorted(map(re.escape, KIND), key=len, reverse=True))
_CUE = re.compile(
    r"\b(?:this is|it is|these are|they are|(?:the|this) (?:image|photograph) (?:shows|displays|depicts)|"
    r"(?:appears?|seems?) to be|(?:is|are) (?:likely|probably|possibly)|(?:likely|probably|possibly) (?:from|for|part of)|"
    r"identified as|serves? as|functions? as|used as)\s+", re.I)
#: a word that ends the noun phrase a cue introduces; any "-ing" word does
#: too ("a man holding a sword": what the work depicts, Architecture's B3)
_STOP: set[str] = {"of", "with", "on", "in", "from", "that", "which", "set", "against", "and", "featuring", "for",
         "showing", "depicting", "decorated", "made", "where", "while", "to", "at", "by", "is", "are",
         "who", "whose", "has", "have", "wears", "holds", "sits", "stands"}


def kinds_of_record(names: Iterable[str]) -> set[int]:
    out: set[int] = set()
    for n in names:
        f = fold(n)
        for w in KIND:
            if re.search(rf"\b{re.escape(w)}s?\b", f):
                out |= KIND[w]
    return out


def objects(text: str, names: Iterable[str]) -> list[tuple[int, int, str]]:
    """The kinds of object `text` says the work is that none of the record's
    `names` is, as (start, end, said). The noun phrase a cue introduces is
    read up to its HEAD — the first kind it names, then its "or"
    alternatives — and no further: what follows is what the work shows."""
    rec = kinds_of_record(names)
    if not rec:
        return []
    out: list[tuple[int, int, str]] = []
    for c in _CUE.finditer(text):
        # a colon introduces the head ("a single object: a harpsichord", version 3)
        window = re.split(r"[.;!?\n]", text[c.end():c.end() + 80])[0]
        toks = list(re.finditer(r"[\w'-]+", window))
        head = False
        for t in toks[:7]:
            w = fold(t.group(0)).rstrip(",")
            if head:                      # after the head, only "or" and its alternative
                if w == "or":
                    head = False
                    continue
                break
            if w in ("single", "object"):    # "a single object: a harpsichord"
                continue
            if w in _STOP or w.endswith("ing"):
                break
            base = w[:-1] if w.endswith("s") and w[:-1] in KIND else w
            k = KIND.get(base) or KIND.get(w)
            if k:
                head = True
                if not (k & rec):
                    s, e = c.end() + t.start(), c.end() + t.end()
                    out.append((s, e, text[s:e]))
    return out


def rules_digest() -> str:
    """The rules of this version, hashed: this module's own bytes, every
    table, pattern AND function (a rule lives in `objects`' head and "-ing"
    stops as much as in `GROUPS`), the `DIGESTS` line alone left out.
    A change is a new `attribution.VERSION` (Architecture's B4), pinned by
    `DIGESTS` and its test; an edit that changes no rule (a comment) is
    re-pinned under the same version, in review."""
    from pathlib import Path
    lines = Path(__file__).read_bytes().splitlines(keepends=True)
    return hashlib.sha256(b"".join(ln for ln in lines if not ln.startswith(b"DIGESTS:"))).hexdigest()


#: `attribution.VERSION` -> the rules' digest it names
DIGESTS: dict[int, str] = {3: "d3bf2f9b71e7eaa3cda8ee07ddcdc267dbcc71bea06a79c314109aa84c07ca45"}
