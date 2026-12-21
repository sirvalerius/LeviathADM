"""Piano di Test del rilascio: documento di analisi e casi di test per la convocazione di collaudo."""
from __future__ import annotations
import re
from pathlib import Path

from leviathadm.vault import paths as _paths  # noqa: F401  (scripts/ nel path)
from mail_utils import parse_frontmatter
from leviathadm.vault.parsers import spezza_sezioni, split_body

_BULLET = re.compile(r"^- \*\*(.+?)\*\*\s*$")


# ---------------------------------------------------------------- Estrai dal PDF (dal 2.6.0)
# Funzione pura sui "segmenti" di testo di un PDF (pagina p, posizione x/y, corpo f, testo t, nell'ordine del contenuto):
# la replica JS è LV.conv.estraiPianoTest (41_convocazione.js), verificata dai golden `piano_test_pdf*`; i segmenti li
# producono due lettori PDF gemelli, pdf_segmenti.py qui e 46_pdf.js nella web (pypdf non serve).

CODICE_DOC = re.compile(r"[A-Z]{2}-\d{2}-[A-Z]{2}-[0-9A-Z]{2}")
ID_CASO = re.compile(r"^[A-Z]{1,6}(?:[-_][A-Z]{1,6})*[-_]?\d{1,3}$")   # AR-01, REC-IC-01, TC_001; 2.7.6 anche T1
_SCHEDA = re.compile(r"\bID\s*(TC\s*\d+)\s*Nome\s+(.+?)\s+Caso di Test")
_FINE = re.compile(r"PIANIFICAZIONEDELL|MODIFICHEINCORSO")


def _stessa_riga(a: dict, b: dict) -> bool:
    return a["p"] == b["p"] and abs(a["y"] - b["y"]) <= 0.5 * max(a["f"], b["f"], 1)


def _separatore(a: dict, b: dict) -> str:
    """Fra due segmenti consecutivi: uno spazio a capo o se il testo lo contiene (gli estrattori lo mettono in coda al
    segmento quando i glifi sono distanti, calcolato sulle larghezze vere); altrimenti niente: Word spezza anche le
    parole a metà ("Ricon" + "ciliazione", maiuscoletto "S" + "PECIFICA")."""
    if not _stessa_riga(a, b):
        return " "
    return " " if a["t"][-1:].isspace() or b["t"][:1].isspace() else ""


def _unisci(segs: list[dict]) -> str:
    out = ""
    for i, s in enumerate(segs):
        out += (_separatore(segs[i - 1], s) if i else "") + s["t"]
    return re.sub(r"\s+", " ", out).strip()


def codice_documento(segmenti: list[dict]) -> str:
    """Il codice di documento SOGEI (es. MG-28-SC-0H) più frequente: sta nell'intestazione di ogni pagina, mentre i codici
    dei kit o di altri documenti compaiono una volta. Le righe si uniscono senza spazi (i codici arrivano spezzati)."""
    conta: dict[str, int] = {}
    riga = ""
    for i, s in enumerate(segmenti):
        if i and not _stessa_riga(segmenti[i - 1], s):
            for c in CODICE_DOC.findall(riga):
                conta[c] = conta.get(c, 0) + 1
            riga = ""
        riga += s["t"].replace(" ", "")
    for c in CODICE_DOC.findall(riga):
        conta[c] = conta.get(c, 0) + 1
    return max(conta, key=lambda c: conta[c]) if conta else ""   # a pari merito vince il primo incontrato


def _e_intestazione(segmenti: list[dict], i: int) -> bool:
    """Al segmento i ("Descrizione…") c'è l'intestazione di una tabella di test: "Id | Descrizione | Test data |
    Risultato atteso" o "Test ID | Descrizione Test | Dati Input | Output Atteso" (etichette anche centrate o spezzate)."""
    s = segmenti[i]
    if not s["t"].strip().lower().startswith("descrizione"):
        return False
    if not any(p["p"] == s["p"] and p["t"].strip().lower().endswith("id") for p in segmenti[max(0, i - 2):i]):
        return False
    vicini = [p["t"].strip().lower() for p in segmenti[i + 1:i + 10] if p["p"] == s["p"]]
    return any("risultato" in t or "output" in t for t in vicini)


def _nuova_riga(segmenti: list[dict], k: int) -> bool:
    return k == 0 or not _stessa_riga(segmenti[k - 1], segmenti[k])


def _leggi_id(segmenti: list[dict], k: int, x_id: float | None) -> tuple[str, int] | None:
    """(ID, indice dopo l'ID) se al segmento k, a inizio riga e nella colonna x_id (None = qualunque), comincia un ID di
    caso di test, anche spezzato in più segmenti ("AR" "-" "01") o andato a capo nella colonna stretta ("REC-" / "IC-01")."""
    s = segmenti[k]
    if not _nuova_riga(segmenti, k) or (x_id is not None and abs(s["x"] - x_id) > 3):
        return None
    testo, trovato = "", None
    for j in range(k, min(k + 6, len(segmenti))):
        t = segmenti[j]
        if j > k and (t["p"] != s["p"] or (not _stessa_riga(segmenti[j - 1], t) and abs(t["x"] - s["x"]) > 3)):
            break
        testo += t["t"].replace(" ", "")
        if len(testo) > 16:
            break
        if ID_CASO.match(testo):
            trovato = (testo, j + 1)
    return trovato


def _fine_cella(prec: dict, s: dict, x_dopo: float | None) -> bool:
    """s non appartiene più alla cella di prec: cambio pagina, risalita (Word scrive una cella alla volta, dall'alto),
    inizio della colonna dopo (x_dopo, imparata dalla prima risalita) o, finché non la si conosce, stessa riga molto a
    destra (cella accanto di una riga sola; larghezza stimata a mezzo corpo per carattere)."""
    if s["p"] != prec["p"] or s["y"] > prec["y"] + 0.5 * max(prec["f"], 1):
        return True
    if x_dopo is not None:
        return s["x"] >= x_dopo - 3
    return _stessa_riga(prec, s) and s["x"] - (prec["x"] + len(prec["t"]) * prec["f"] * 0.5) > 2.5 * prec["f"]


def _fine_capitolo(segmenti: list[dict], k: int) -> bool:
    """Il Piano di Test è finito: titolo del capitolo dopo (anche in maiuscoletto spezzato: "P" "IANIFICAZIONE")."""
    if not _nuova_riga(segmenti, k):
        return False
    riga = ""
    for t in segmenti[k:k + 12]:
        if t is not segmenti[k] and not _stessa_riga(segmenti[k], t):
            break
        riga += t["t"]
    return bool(_FINE.search(re.sub(r"\s+", "", riga).upper()))


def _righe_tabella(segmenti: list[dict]) -> list[str]:
    """Righe "ID · Descrizione" delle tabelle di test: dopo l'intestazione, ogni ID a inizio riga nella colonna del primo
    ID apre una riga; la descrizione è la cella che lo segue nel flusso del contenuto, fino alla fine della cella."""
    righe: list[str] = []
    x_id = x_dopo = None
    k = next((i + 1 for i in range(len(segmenti)) if _e_intestazione(segmenti, i)), len(segmenti))
    while k < len(segmenti):
        if righe and _fine_capitolo(segmenti, k):
            break
        trovato = _leggi_id(segmenti, k, x_id)
        if not trovato:
            k += 1
            continue
        if x_id is None:
            x_id = segmenti[k]["x"]
        caso, k = trovato
        cella: list[dict] = []
        while k < len(segmenti) and not _leggi_id(segmenti, k, x_id):
            t = segmenti[k]
            if not cella:
                if t["p"] != segmenti[k - 1]["p"]:
                    break                                # riga spezzata a fine pagina: descrizione persa
            elif _fine_cella(cella[-1], t, x_dopo):
                if x_dopo is None and t["p"] == cella[-1]["p"] and t["y"] > cella[-1]["y"] and t["x"] > cella[0]["x"] + 5:
                    x_dopo = t["x"]
                break
            cella.append(t)
            k += 1
        if cella and caso not in (r.split(" · ")[0] for r in righe):
            righe.append(f"{caso} · {_unisci(cella)}")
    return righe


def estrai_piano_test(segmenti: list[dict]) -> dict:
    """{documento, verifiche, formato}: formato "schede" (ID TCn / Nome / Caso di Test), "tabella" (righe con ID come
    AR-01, REC-IC-01, TC_001, GST-01 e la loro Descrizione) o "" se nel PDF non c'è un Piano di Test riconoscibile."""
    documento = codice_documento(segmenti)
    testo = _unisci(segmenti)
    schede: list[str] = []
    for m in _SCHEDA.finditer(testo):
        voce = f"{re.sub(r'\s+', '', m.group(1))} · {m.group(2).strip()}"
        if voce not in schede:
            schede.append(voce)
    if schede:
        return {"documento": documento, "verifiche": schede, "formato": "schede"}
    righe = _righe_tabella(segmenti)
    return {"documento": documento, "verifiche": righe, "formato": "tabella" if righe else ""}


def segmenti_pdf(pdf: Path) -> list[dict]:
    """Segmenti di testo del PDF (pdf_segmenti, gemello del lettore della web: stessi segmenti, stesso risultato)."""
    from leviathadm.vault.pdf_segmenti import segmenti_file
    return segmenti_file(pdf)


def estrai_da_pdf(pdf: Path) -> dict:
    return estrai_piano_test(segmenti_pdf(pdf))


def trova_piano(rilascio_dir: Path) -> Path | None:
    return next(iter(sorted(rilascio_dir.glob("*Piano di Test.md"))), None)


def parse_piano_test(text: str) -> tuple[str, list[str]]:
    """(documento_analisi dal frontmatter, elenco dei bullet `- **TCn · nome**` sotto ## Riepilogo)."""
    doc = parse_frontmatter(text).get("documento_analisi", "").strip()
    _, blocchi = spezza_sezioni(split_body(text))
    riepilogo = next((b for b in blocchi if b.heading.strip().lower() == "riepilogo"), None)
    verifiche: list[str] = []
    if riepilogo:
        for riga in riepilogo.body.splitlines():
            m = _BULLET.match(riga.strip()) if riga.startswith("- ") else None
            if m:
                verifiche.append(m.group(1).strip())
    return doc, verifiche
