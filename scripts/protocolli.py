"""Dati di protocollazione delle lettere di fine collaudo (dal 2026-11-02, LeviathADM 2.2.0).

Convenzione del vault: accanto a ogni PDF protocollato sta `<nome>.pdf.txt`, tre righe (CRLF, tab dopo il numero):

    1154<TAB>
    15/10/2026
    (U) REGISTRO CONTRATTO SOGEI

La lettera tra parentesi è la direzione: U uscita, E entrata/ingresso, I interno. Le stesse informazioni vanno nel
frontmatter della scheda (`protocollo_collaudo` / `protocollo_estensione_esercizio`, formato
`N del GG/MM/AAAA (Registro … — Protocollo in Uscita; descrizione)`) e nella riga `Collaudo` / `Estensione esercizio`
di `## Allegati protocolli`. Funzioni pure (testo → testo), replicate in JS da `LV.protocolli` e verificate dai golden
`protocolla_lettera`; il writer con guardia mtime è `leviathadm.vault.writers.protocolla_lettera`.
Modulo autonomo: nessun import dal vault (lo usano sync/build_da_firmare e LeviathADM)."""
from __future__ import annotations
import re
from datetime import date

LETTERE = {   # field_base → (tipo in ## Allegati protocolli, descrizione nel valore frontmatter, campo frontmatter)
    "trasmissione_verbale": ("Collaudo", "trasmissione copia verbale di collaudo", "protocollo_collaudo"),
    "estensione_esercizio": ("Estensione esercizio", "richiesta di estensione in esercizio", "protocollo_estensione_esercizio"),
}
DIREZIONI = {"U": "Uscita", "E": "Ingresso", "I": "Interno"}
REGISTRI = ("Registro Contratto Sogei", "Registro Ufficiale")
INTESTAZIONE_ALLEGATI = ("| Tipo | Documento | Prot. ADM n. | Data prot. ADM | Rif. SOGEI | Registro |\n"
                         "|------|-----------|:------------:|:--------------:|------------|----------|\n")
_DATA_IT = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_DATA_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _iso(s: str) -> str | None:
    s = s.strip()
    m = _DATA_IT.match(s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    if _DATA_ISO.match(s):
        return s
    return None


def _it(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def _titolo(registro: str) -> str:
    return " ".join(w.capitalize() for w in registro.split())


def parse_pdf_txt(text: str) -> dict | None:
    """Le tre righe del .pdf.txt → {numero, data (ISO), registro, direzione}; None se mancano numero o data.
    Tollera righe estranee in testa (es. "casella di selezione…", o la scheda della cartella copiata da Arcipelago),
    spazi/tab, data e registro sulla stessa riga: il numero è il primo seguito subito da una data; con la sola scheda, "N. protocollo" e "Data Chiusura" (dal 2.7.10)."""
    tokens: list[str] = []
    for riga in text.replace("\r\n", "\n").split("\n"):
        tokens += [t.strip() for t in riga.split("\t") if t.strip()]
    numero = data = None
    registro, direzione = "", "U"
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if numero is None:
            if re.fullmatch(r"\d+(/\d{4})?", t) and i + 1 < len(tokens) and _iso(tokens[i + 1]):
                numero, data = t, _iso(tokens[i + 1])
                i += 1
        else:
            m = re.match(r"^\(([UEI])\)\s*(.*)$", t, re.I)
            if m:
                direzione, registro = m.group(1).upper(), _titolo(m.group(2))
            elif not registro:
                registro = _titolo(t)
        i += 1
    if numero is None:   # solo la scheda di Arcipelago: N. protocollo e Data Chiusura (chiusura alla protocollazione)
        for a, b in zip(tokens, tokens[1:]):
            if a.lower() == "n. protocollo" and re.fullmatch(r"\d+", b):
                numero = b
            elif a.lower() == "data chiusura" and _iso(b.split()[0]):
                data = _iso(b.split()[0])
    if numero is None or data is None:
        return None
    return {"numero": numero, "data": data, "registro": registro, "direzione": direzione}


def formatta_pdf_txt(numero: str, data_iso: str, registro: str, direzione: str = "U") -> str:
    return f"{numero.strip()}\t\r\n{_it(data_iso)}\r\n({direzione.upper()}) {registro.strip().upper()}"


def valore_frontmatter(numero: str, data_iso: str, registro: str, direzione: str, field_base: str) -> str:
    _, descrizione, _ = LETTERE[field_base]
    dentro = f"Protocollo in {DIREZIONI.get(direzione.upper(), 'Uscita')}; {descrizione}"
    if registro.strip():
        dentro = f"{registro.strip()} — {dentro}"
    return f"{numero.strip()} del {_it(data_iso)} ({dentro})"


def _aggiorna_frontmatter(text: str, updates: dict[str, str]) -> str:
    """Stesso algoritmo di mail_utils.update_frontmatter_keys, sul testo."""
    m = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*\n?(.*)", text, re.DOTALL)
    if not m:
        return text
    out, visti = [], set()
    for line in m.group(1).splitlines():
        k = line.partition(":")[0].strip() if ":" in line else None
        if k in updates:
            out.append(f"{k}: {updates[k]}")
            visti.add(k)
        else:
            out.append(line)
    out += [f"{k}: {v}" for k, v in updates.items() if k not in visti]
    return "---\n" + "\n".join(out) + "\n---\n" + m.group(2)


def _celle(riga: str) -> list[str]:
    return [c.strip() for c in riga.strip().strip("|").split("|")]


def protocolla_testo(text: str, field_base: str, numero: str, data_iso: str, registro: str, direzione: str = "U",
                     documento: str = "") -> str:
    """Scheda con protocollo nel frontmatter, flag <field_base>_protocollata e riga di ## Allegati protocolli."""
    if field_base not in LETTERE:
        raise ValueError(f"lettera non ammessa: {field_base}")
    numero, registro, documento, direzione = numero.strip(), registro.strip(), documento.strip(), (direzione or "U").strip().upper()
    if not numero:
        raise ValueError("numero di protocollo obbligatorio")
    if not _DATA_ISO.match(data_iso.strip()):
        raise ValueError(f"data non ISO (AAAA-MM-GG): {data_iso}")
    data_iso = data_iso.strip()
    date.fromisoformat(data_iso)
    if any("|" in x or "\n" in x for x in (numero, registro, documento)):
        raise ValueError("numero, registro e documento non possono contenere '|' né a capo")
    tipo, _, campo = LETTERE[field_base]
    testo = _aggiorna_frontmatter(text, {campo: valore_frontmatter(numero, data_iso, registro, direzione, field_base),
                                         f"{field_base}_protocollata": "true"})
    registro_cella = f"{registro} ({DIREZIONI.get(direzione, 'Uscita').lower()})" if registro else ""
    doc_cella = f"`{documento}`" if documento else ""
    righe = testo.split("\n")
    # sezione ## Allegati protocolli: dall'heading alla prossima ## (o fine)
    inizio = next((i for i, r in enumerate(righe) if r.strip() == "## Allegati protocolli"), None)
    if inizio is None:
        if testo and not testo.endswith("\n"):
            testo += "\n"
        if not testo.endswith("\n\n"):
            testo += "\n"
        riga = f"| {tipo} | {doc_cella} | {numero} | {_it(data_iso)} |  | {registro_cella} |"
        return testo + "## Allegati protocolli\n\n" + INTESTAZIONE_ALLEGATI + riga + "\n"
    fine = next((i for i in range(inizio + 1, len(righe)) if righe[i].startswith("## ")), len(righe))
    tabella = [i for i in range(inizio + 1, fine) if righe[i].strip().startswith("|")]
    trovata = next((i for i in tabella if _celle(righe[i])[:1] == [tipo]), None)
    if trovata is not None:
        c = (_celle(righe[trovata]) + [""] * 6)[:6]
        c[1] = c[1] or doc_cella
        c[2], c[3], c[5] = numero, _it(data_iso), registro_cella
        righe[trovata] = "| " + " | ".join(c) + " |"
    else:
        riga = f"| {tipo} | {doc_cella} | {numero} | {_it(data_iso)} |  | {registro_cella} |"
        if tabella:
            righe.insert(tabella[-1] + 1, riga)
        else:   # sezione senza tabella: intestazione dopo il testo della sezione
            pos = fine
            while pos > inizio + 1 and righe[pos - 1].strip() == "":
                pos -= 1
            blocco = "\n" + INTESTAZIONE_ALLEGATI + riga + "\n"
            righe[pos:pos] = blocco.split("\n")[:-1] if pos < len(righe) else blocco.rstrip("\n").split("\n")
    return "\n".join(righe)
