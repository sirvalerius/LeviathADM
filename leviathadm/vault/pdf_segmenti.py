"""Lettore PDF minimo per "Estrai dal PDF" (dal 2.6.0), gemello di leviathadm_web/src/46_pdf.js (stesso algoritmo, per
avere gli stessi segmenti nelle due app): segmenti di testo {p, x, y, f, t} nell'ordine del contenuto. Copre i PDF delle
specifiche (Word e Adobe): oggetti anche in object stream, FlateDecode, font Type0 Identity-H e semplici (ToUnicode o
WinAnsi), form XObject (intestazioni). Niente cifratura, font Type3, immagini. Solo libreria standard."""
from __future__ import annotations

import math
import re
import zlib
from pathlib import Path

_SPAZIO = set("\x00\t\n\x0c\r ")
_DELIM = set("()<>[]{}/%")
_NUMERO = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")
_INTERO = re.compile(r"^\d+$")
_OBJ = re.compile(r"(?:^|[\r\n])[ \t]*(\d+)[ \t\r\n]+\d+[ \t\r\n]+obj\b")


class Str(str):
    """Stringa PDF (byte in latin-1), distinta dai nomi (str semplici)."""


class Ref(int):
    """Riferimento indiretto "n g R"."""


class Op(str):
    """Operatore o parola chiave."""


def _inflate(b: bytes) -> bytes:
    try:
        return zlib.decompress(b)
    except zlib.error:
        return b""


class _Lessico:
    def __init__(self, s: str, pos: int = 0):
        self.s, self.pos = s, pos

    def salta(self):
        s = self.s
        while True:
            while self.pos < len(s) and s[self.pos] in _SPAZIO:
                self.pos += 1
            if self.pos >= len(s) or s[self.pos] != "%":
                return
            while self.pos < len(s) and s[self.pos] not in "\r\n":
                self.pos += 1

    def parola(self) -> str:
        s, i = self.s, self.pos
        while self.pos < len(s) and s[self.pos] not in _SPAZIO and s[self.pos] not in _DELIM:
            self.pos += 1
        return s[i:self.pos]

    def stringa(self) -> Str:
        s, out, liv = self.s, [], 1
        self.pos += 1
        while self.pos < len(s):
            c = s[self.pos]; self.pos += 1
            if c == "\\":
                c = s[self.pos] if self.pos < len(s) else ""; self.pos += 1
                m = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}.get(c)
                if m:
                    out.append(m)
                elif "0" <= c <= "7":
                    o = c
                    while len(o) < 3 and self.pos < len(s) and "0" <= s[self.pos] <= "7":
                        o += s[self.pos]; self.pos += 1
                    out.append(chr(int(o, 8) & 0xFF))
                elif c == "\r":
                    if self.pos < len(s) and s[self.pos] == "\n":
                        self.pos += 1
                elif c != "\n":
                    out.append(c)
                continue
            if c == "(":
                liv += 1
            elif c == ")":
                liv -= 1
                if liv == 0:
                    break
            out.append(c)
        return Str("".join(out))

    def esadecimale(self) -> Str:
        fine = self.s.find(">", self.pos)
        if fine < 0:
            fine = len(self.s)
        h = re.sub(r"[^0-9a-fA-F]", "", self.s[self.pos + 1:fine])
        self.pos = fine + 1
        if len(h) % 2:
            h += "0"
        return Str("".join(chr(int(h[i:i + 2], 16)) for i in range(0, len(h), 2)))

    def valore(self):
        """Un oggetto; None a fine testo (il null PDF è _NULL)."""
        self.salta()
        s = self.s
        if self.pos >= len(s):
            return None
        c = s[self.pos]
        if c == "/":
            self.pos += 1
            return self.parola()
        if c == "(":
            return self.stringa()
        if c == "<":
            if s[self.pos + 1:self.pos + 2] != "<":
                return self.esadecimale()
            self.pos += 2
            d = {}
            while True:
                self.salta()
                if s.startswith(">>", self.pos) or self.pos >= len(s):
                    self.pos += 2
                    return d
                k = self.valore()
                d[k] = self.valore()
        if c == "[":
            self.pos += 1
            a = []
            while True:
                self.salta()
                if self.pos >= len(s) or s[self.pos] == "]":
                    self.pos += 1
                    return a
                a.append(self.valore())
        if c in "]>){}":
            self.pos += 1
            return Op(c)
        w = self.parola()
        if _NUMERO.match(w):
            dopo = self.pos
            self.salta()
            w2 = self.parola()
            if _INTERO.match(w) and _INTERO.match(w2):
                self.salta()
                if self.parola() == "R":
                    return Ref(int(w))
            self.pos = dopo
            return int(w) if _INTERO.match(w.lstrip("+-")) else float(w)
        if w == "true":
            return True
        if w == "false":
            return False
        if w == "null":
            return _NULL
        if not w:
            self.pos += 1
            return Op(c)
        return Op(w)


_NULL = Op("null")


class _Documento:
    def __init__(self, data: bytes):
        self.b = data
        self.s = s = data.decode("latin-1")
        self.pos = {int(m.group(1)): m.end() for m in _OBJ.finditer(s)}
        self.compressi: dict[int, object] = {}
        self.cache: dict[int, dict] = {}
        for n in list(self.pos):   # object stream: oggetti compressi (quelli diretti hanno la precedenza)
            o = self.grezzo(n)
            if "flusso" not in o or not isinstance(o["v"], dict) or o["v"].get("Type") != "ObjStm":
                continue
            t = self.decodifica(o["v"], o["flusso"]).decode("latin-1")
            lx = _Lessico(t)
            coppie = [(lx.valore(), lx.valore()) for _ in range(int(o["v"].get("N") or 0))]
            for num, off in coppie:
                if num not in self.pos:
                    self.compressi[num] = _Lessico(t, int(o["v"].get("First") or 0) + off).valore()
        self.cache.clear()

    def grezzo(self, n: int) -> dict:
        if n in self.cache:
            return self.cache[n]
        out = {"v": self.compressi.get(n)}
        if n in self.pos:
            s = self.s
            lx = _Lessico(s, self.pos[n])
            v = lx.valore()
            out = {"v": v}
            lx.salta()
            if isinstance(v, dict) and s.startswith("stream", lx.pos):
                i = lx.pos + 6
                if s[i:i + 1] == "\r":
                    i += 1
                if s[i:i + 1] == "\n":
                    i += 1
                self.cache[n] = out   # /Length indiretto: niente ricorsione infinita
                ln = self.risolvi(v.get("Length"))
                if not isinstance(ln, (int, float)) or isinstance(ln, bool) or \
                        not s[i + int(ln):i + int(ln) + 24].lstrip().startswith("endstream"):
                    ln = s.find("endstream", i) - i
                    while ln > 0 and s[i + ln - 1] in "\r\n":
                        ln -= 1
                out["flusso"] = self.b[i:i + max(0, int(ln))]
        self.cache[n] = out
        return out

    def risolvi(self, v):
        g = 0
        while isinstance(v, Ref) and g < 32:
            v = self.grezzo(int(v))["v"]
            g += 1
        return v

    def decodifica(self, d: dict, flusso: bytes) -> bytes:
        f = self.risolvi(d.get("Filter"))
        filtri = f if isinstance(f, list) else ([f] if f else [])
        b = flusso
        for x in filtri:
            if x in ("FlateDecode", "Fl"):
                b = _inflate(b)
            else:
                return b""
        return b

    def flusso_di(self, ref) -> bytes:
        o = self.grezzo(int(ref)) if isinstance(ref, Ref) else None
        return self.decodifica(o["v"], o["flusso"]) if o and "flusso" in o else b""

    def oggetti(self):
        return [self.grezzo(n)["v"] for n in dict.fromkeys([*self.pos, *self.compressi])]


# ---- font: codici → testo e larghezze ----
_WINANSI = {0x80: 0x20AC, 0x82: 0x201A, 0x83: 0x0192, 0x84: 0x201E, 0x85: 0x2026, 0x86: 0x2020, 0x87: 0x2021, 0x88: 0x02C6,
            0x89: 0x2030, 0x8A: 0x0160, 0x8B: 0x2039, 0x8C: 0x0152, 0x8E: 0x017D, 0x91: 0x2018, 0x92: 0x2019, 0x93: 0x201C,
            0x94: 0x201D, 0x95: 0x2022, 0x96: 0x2013, 0x97: 0x2014, 0x98: 0x02DC, 0x99: 0x2122, 0x9A: 0x0161, 0x9B: 0x203A,
            0x9C: 0x0153, 0x9E: 0x017E, 0x9F: 0x0178}


def _utf16(s: str) -> str:   # come String.fromCharCode sulle unità UTF-16: le coppie surrogate si ricompongono dopo
    return "".join(chr((ord(s[i]) << 8) | ord(s[i + 1])) for i in range(0, len(s) - 1, 2))


def _codice(s: str) -> int:
    n = 0
    for c in s:
        n = n * 256 + ord(c)
    return n


def _cmap(testo: str) -> dict[int, str]:
    m: dict[int, str] = {}
    lx = _Lessico(testo)
    modo, buf = None, []
    while (v := lx.valore()) is not None:
        if isinstance(v, Op):
            if v in ("beginbfchar", "beginbfrange"):
                modo, buf = v, []
            elif v == "endbfchar":
                for i in range(0, len(buf) - 1, 2):
                    m[_codice(buf[i])] = _utf16(buf[i + 1])
                modo = None
            elif v == "endbfrange":
                for i in range(0, len(buf) - 2, 3):
                    lo, hi, d = _codice(buf[i]), _codice(buf[i + 1]), buf[i + 2]
                    c = lo
                    while c <= hi and c - lo < 65536:
                        if isinstance(d, list):
                            if c - lo < len(d) and d[c - lo]:
                                m[c] = _utf16(d[c - lo])
                        else:
                            u = _utf16(d)
                            m[c] = u[:-1] + chr(ord(u[-1]) + c - lo) if u else ""
                        c += 1
                modo = None
            continue
        if modo:
            buf.append(v)
    return m


class _Font:
    def __init__(self, byte, testo, larghezza):
        self.byte, self.testo, self.larghezza = byte, testo, larghezza


def _font(doc: _Documento, ref) -> _Font:
    R = doc.risolvi
    F = R(ref) or {}
    if not isinstance(F, dict):
        F = {}
    tu = _cmap(doc.flusso_di(F["ToUnicode"]).decode("latin-1")) if F.get("ToUnicode") else None
    if F.get("Subtype") == "Type0":
        D = R((R(F.get("DescendantFonts")) or [None])[0]) or {}
        larg: dict[int, float] = {}
        W = R(D.get("W")) or []
        i = 0
        while i < len(W):
            a, b = R(W[i]), R(W[i + 1]) if i + 1 < len(W) else None
            if isinstance(b, list):
                for k, w in enumerate(b):
                    larg[a + k] = R(w)
                i += 2
            else:
                for c in range(int(a), int(b or 0) + 1):
                    larg[c] = R(W[i + 2]) if i + 2 < len(W) else 1000
                i += 3
        dw = R(D.get("DW"))
        dw = 1000 if dw is None else dw
        return _Font(2, lambda c: (tu or {}).get(c) or "", lambda c: larg.get(c, dw) / 1000)
    primo = R(F.get("FirstChar")) or 0
    W = R(F.get("Widths")) or []
    diff: dict[int, str] = {}
    enc = R(F.get("Encoding"))
    if isinstance(enc, dict) and enc.get("Differences"):
        c = 0
        for d in R(enc["Differences"]):
            if isinstance(d, (int, float)):
                c = int(d)
            else:
                m = re.match(r"^uni([0-9A-F]{4})$", str(d))
                if m:
                    diff[c] = chr(int(m.group(1), 16))
                c += 1

    def larghezza(c):
        k = c - int(primo)
        w = R(W[k]) if 0 <= k < len(W) else None
        return (500 if w is None else w) / 1000

    return _Font(1, lambda c: (tu or {}).get(c) or diff.get(c) or chr(_WINANSI.get(c, c)), larghezza)


# ---- contenuto delle pagine ----
def _per(a, b):
    return [a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5]]


_I = [1, 0, 0, 1, 0, 0]


def _r1(v: float) -> float:   # come Math.round(v * 10) / 10
    return math.floor(v * 10 + 0.5) / 10


def _num(v, predef=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else predef


def segmenti(data: bytes) -> list[dict]:
    doc = _Documento(data)
    R = doc.risolvi
    out: list[dict] = []
    cat = next((o for o in doc.oggetti() if isinstance(o, dict) and o.get("Type") == "Catalog"), None)
    pagine: list[tuple[dict, dict]] = []

    def visita(nodo, res, g=0):
        nodo = R(nodo)
        if not isinstance(nodo, dict) or g > 64:
            return
        r = R(nodo["Resources"]) if nodo.get("Resources") else res
        if nodo.get("Type") == "Page" or (not nodo.get("Kids") and nodo.get("Contents")):
            pagine.append((nodo, r or {}))
        else:
            for k in R(nodo.get("Kids")) or []:
                visita(k, r, g + 1)

    if cat:
        visita(cat.get("Pages"), {})
    fonts: dict = {}

    def font_di(ref):
        k = ("r", int(ref)) if isinstance(ref, Ref) else ("o", id(ref))
        if k not in fonts:
            fonts[k] = _font(doc, ref)
        return fonts[k]

    for p, (nodo, res) in enumerate(pagine):
        stato = {"ultimo": None}

        def emetti(x, y, x_fine, f, t, p=p, stato=stato):
            if not t:
                return
            u = stato["ultimo"]
            if not t.strip():   # solo spazi: in coda al precedente
                if u and not u["t"][-1:].isspace():
                    u["t"] += " "
                return
            stessa = u is not None and abs(u["y"] - y) <= 0.5 * max(u["f"], f, 1)
            scarto = x - u["xFine"] if stessa else 0
            if stessa and -0.5 * f < scarto < 0.15 * f:   # glifi attaccati: stesso segmento
                u["t"] += t
                u["xFine"] = x_fine
                return
            if stessa and scarto >= 0.15 * f and not u["t"][-1:].isspace() and not t[:1].isspace():
                u["t"] += " "
            stato["ultimo"] = {"p": p, "x": _r1(x), "y": _r1(y), "f": _r1(f), "t": t, "xFine": x_fine}
            out.append(stato["ultimo"])

        def esegui(dati: bytes, res: dict, ctm0, g: int):
            if g > 8:
                return
            lx = _Lessico(dati.decode("latin-1"))
            pila = []
            gs = {"ctm": ctm0, "font": None, "corpo": 0, "Tc": 0, "Tw": 0, "Th": 1, "TL": 0}
            T = {"m": _I, "lm": _I}
            args: list = []

            def mostra(st):
                F = gs["font"]
                if not F:
                    return
                testo, inizio = [], _per(T["m"], gs["ctm"])
                for i in range(0, len(st) - F.byte + 1, F.byte):
                    c = _codice(st[i:i + F.byte])
                    testo.append(F.testo(c))
                    tx = (F.larghezza(c) * gs["corpo"] + gs["Tc"] + (gs["Tw"] if F.byte == 1 and c == 32 else 0)) * gs["Th"]
                    T["m"] = _per([1, 0, 0, 1, tx, 0], T["m"])
                fine = _per(T["m"], gs["ctm"])
                f = gs["corpo"] * abs(inizio[3] or 1)
                emetti(inizio[4], inizio[5], fine[4], f, "".join(testo).replace("\n", " "))

            def td(x, y):
                T["lm"] = _per([1, 0, 0, 1, x, y], T["lm"])
                T["m"] = T["lm"]

            while (v := lx.valore()) is not None:
                if not isinstance(v, Op) or v is _NULL:
                    args.append(v)
                    continue
                a, args = args, []
                a0 = a[0] if a else None
                if v == "q":
                    pila.append(dict(gs))
                elif v == "Q":
                    if pila:
                        gs = pila.pop()
                elif v == "cm":
                    if len(a) == 6:
                        gs["ctm"] = _per([_num(x) for x in a], gs["ctm"])
                elif v == "BT":
                    T["m"] = T["lm"] = _I
                elif v == "Tf":
                    fd = R(res.get("Font")) or {}
                    gs["font"] = font_di(fd.get(a0) if isinstance(fd, dict) else None)
                    gs["corpo"] = _num(a[1] if len(a) > 1 else 0)
                elif v == "Tc":
                    gs["Tc"] = _num(a0)
                elif v == "Tw":
                    gs["Tw"] = _num(a0)
                elif v == "Tz":
                    gs["Th"] = _num(a0, 100) / 100
                elif v == "TL":
                    gs["TL"] = _num(a0)
                elif v == "Td":
                    td(_num(a0), _num(a[1] if len(a) > 1 else 0))
                elif v == "TD":
                    gs["TL"] = -_num(a[1] if len(a) > 1 else 0)
                    td(_num(a0), _num(a[1] if len(a) > 1 else 0))
                elif v == "Tm":
                    if len(a) == 6:
                        T["lm"] = T["m"] = [_num(x) for x in a]
                elif v == "T*":
                    td(0, -gs["TL"])
                elif v == "Tj":
                    if isinstance(a0, Str):
                        mostra(a0)
                elif v == "'":
                    td(0, -gs["TL"])
                    if isinstance(a0, Str):
                        mostra(a0)
                elif v == '"':
                    gs["Tw"] = _num(a0)
                    gs["Tc"] = _num(a[1] if len(a) > 1 else 0)
                    td(0, -gs["TL"])
                    if len(a) > 2 and isinstance(a[2], Str):
                        mostra(a[2])
                elif v == "TJ":
                    for e in a0 if isinstance(a0, list) else []:
                        if isinstance(e, Str):
                            mostra(e)
                        elif isinstance(e, (int, float)) and not isinstance(e, bool):
                            T["m"] = _per([1, 0, 0, 1, -e / 1000 * gs["corpo"] * gs["Th"], 0], T["m"])
                elif v == "Do":
                    xd = R(res.get("XObject")) or {}
                    ref = xd.get(a0) if isinstance(xd, dict) else None
                    xo = R(ref)
                    if isinstance(xo, dict) and xo.get("Subtype") == "Form":
                        salvato = dict(gs)
                        mat = R(xo.get("Matrix"))
                        esegui(doc.flusso_di(ref), R(xo.get("Resources")) or res,
                               _per([_num(x) for x in mat] if isinstance(mat, list) and len(mat) == 6 else _I, gs["ctm"]), g + 1)
                        gs = salvato
                elif v == "BI":
                    i = lx.s.find("EI", lx.s.find("ID", lx.pos))
                    lx.pos = len(lx.s) if i < 0 else i + 2

        cont = R(nodo.get("Contents"))
        parti = cont if isinstance(cont, list) else [nodo.get("Contents")]
        esegui(b"".join(doc.flusso_di(c) + b"\n" for c in parti), res if isinstance(res, dict) else {}, _I, 0)
    return [{k: s[k] for k in ("p", "x", "y", "f", "t")} for s in out]


def segmenti_file(pdf: Path) -> list[dict]:
    return segmenti(Path(pdf).read_bytes())
