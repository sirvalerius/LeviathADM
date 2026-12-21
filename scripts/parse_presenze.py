"""
parse_presenze.py — legge i CSV presenze di Microsoft Teams.

I CSV di Teams sono salvati in UTF-16 LE con BOM, separatore TAB,
con sezioni numerate ("1. Riepilogo", "2. Partecipanti", ecc.).

Funzioni pubbliche:
  find_presenze_csv(rel_dir, data_riunione) -> Path | None
  parse_presenze_csv(csv_path, anagrafica=None) -> dict con chiavi:
      "adm":   list[dict]  — {nome, email, ruolo_teams}
      "sogei": list[dict]  — {nome, email}
      "altri": list[dict]  — {nome, email} (dominio non riconosciuto)
      "brevi": list[dict]  — {nome, email, durata_s}: collegati meno di SOGLIA_PRESENZA_S, non presenti (2.7.3)
      "da_nome": list[str] — presenti riconosciuti dall'Anagrafica solo dal nome digitato in Teams (2.7.4)
      "data":  str         — data riunione dal CSV (AAAA-MM-GG)
      "titolo": str        — titolo riunione
  avviso_brevi(presenze) -> str
"""
from __future__ import annotations
import re
import unicodedata
from pathlib import Path
from datetime import datetime


# ---------------------------------------------------------------------------
# Ricerca CSV nella cartella del rilascio
# ---------------------------------------------------------------------------

def find_presenze_csv(rel_dir: Path, data_riunione: str | None = None) -> Path | None:
    """
    Cerca un CSV presenze Teams nella cartella rel_dir.

    Se data_riunione è fornita (formato AAAA-MM-GG), preferisce il CSV
    la cui data nel nome file corrisponde. Altrimenti restituisce il più recente.

    Il formato del nome file Teams è:
        "... - Report sulla presenza M-D-YY.csv"
    """
    # Cerca nella root del rilascio e ricorsivamente in _fonti/ (e sottocartelle)
    csvs = list(rel_dir.glob("*.csv")) + list((rel_dir / "_fonti").rglob("*.csv") if (rel_dir / "_fonti").exists() else [])
    if not csvs:
        return None

    if data_riunione:
        try:
            dt = datetime.strptime(data_riunione, "%Y-%m-%d")
        except ValueError:
            return None
        # Teams usa M-D-YY, ma il giorno può avere lo zero (5-07-26): accetta entrambi, a numero intero
        pattern = re.compile(rf"(?<!\d){dt.month}-0?{dt.day}-{str(dt.year)[2:]}(?!\d)")
        for c in sorted(csvs):
            if pattern.search(c.name):
                return c
        return None        # data nota ma nessun CSV: mai il CSV di un'altra riunione

    # Estuario data: il più recente per data di modifica
    return max(csvs, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _decode_csv(path: Path) -> str:
    """Gestisce UTF-16 LE con BOM (default Teams Windows) e UTF-8 come fallback."""
    raw = path.read_bytes()
    for enc in ("utf-16", "utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, ValueError):
            continue
    return raw.decode("latin-1")


def _normalize_name(raw: str) -> str:
    """
    Converte COGNOME NOME (Esterno) / (Non verificato) → Nome Cognome.
    Gestisce anche nomi già in Title Case.
    """
    # Rimuove suffissi Teams (IT e EN)
    name = re.sub(r"\s*\((?:Esterno|Non verificato|Estero|Guest|Ospite|External|Unverified)\)\s*", "", raw, flags=re.IGNORECASE).strip()
    # Se tutto maiuscolo → converti in Title Case
    if name == name.upper():
        name = name.title()
    return name


def _parse_date_from_filename(filename: str) -> str | None:
    """Estrae la data dal nome file Teams (M-D-YY) e la converte in AAAA-MM-GG."""
    m = re.search(r"(\d{1,2})-(\d{1,2})-(\d{2})\.csv$", filename)
    if not m:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    full_year = 2000 + year
    return f"{full_year:04d}-{month:02d}-{day:02d}"


def _classify(email: str) -> str:
    """Classifica il partecipante in base al dominio email."""
    email = email.lower()
    if "adm.gov.it" in email:
        return "adm"
    if "sogei.it" in email:
        return "sogei"
    return "altro"


SOGLIA_PRESENZA_S = 120   # 2.7.3: chi resta collegato meno di 2 minuti (es. entra ed esce prima dell'inizio) non è un presente


def _durata_s(testo: str) -> int | None:
    """"1h 2m 3s" / "52m 21s" / "34m" / "23s" → secondi; None se la colonna manca o non si legge (conta come presente)."""
    m = re.fullmatch(r"(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?", (testo or "").strip())
    if not m or not any(m.groups()):
        return None
    h, mi, s = (int(g or 0) for g in m.groups())
    return h * 3600 + mi * 60 + s


def _chiave(nome: str) -> str:
    """Confronto dei nomi senza maiuscole né accenti (come LV.md.normalizza)."""
    s = "".join(c for c in unicodedata.normalize("NFD", nome) if not unicodedata.combining(c))
    return " ".join(s.lower().split())


def anagrafica_del_vault(csv_path: Path) -> dict[str, dict]:
    """Anagrafica del vault che contiene il CSV ({stem: {organizzazione, email}}): la cartella `Anagrafica` accanto alla
    cartella `PO <anno>` che contiene il CSV. Fuori da un `PO <anno>` nessuna Anagrafica (mai quella del repository)."""
    for d in Path(csv_path).resolve().parents:
        if re.fullmatch(r"PO \d{4}", d.name):
            out = {}
            for p in sorted((d.parent / "Anagrafica").glob("*.md")):
                fm = {}
                righe = p.read_text(encoding="utf-8", errors="replace").splitlines()
                if righe and righe[0].strip() == "---":
                    for r in righe[1:]:
                        if r.strip() == "---":
                            break
                        k, sep, v = r.partition(":")
                        if sep:
                            fm[k.strip()] = v.strip()
                out[p.stem] = {"organizzazione": fm.get("organizzazione", ""), "email": fm.get("email", "")}
            return out
    return {}


def _in_anagrafica(nome: str, anagrafica: dict[str, dict]) -> tuple[str, dict] | None:
    """Persona dell'Anagrafica con lo stesso nome in qualunque rotazione delle parole ("Anna Zanni" = "Zanni Anna")."""
    t = _chiave(nome).split()
    rot = {" ".join(t[i:] + t[:i]) for i in range(len(t))}
    for stem, info in anagrafica.items():
        if _chiave(stem) in rot:
            return stem, info
    return None


def avviso_brevi(presenze: dict) -> str:
    """Avviso sui presenti da controllare ("" se nessuno): esclusi perché collegati meno di 2 minuti e (2.7.4)
    riconosciuti solo dal nome digitato in Teams, da confermare."""
    def fmt(s: int) -> str:
        return f"{s} s" if s < 60 else f"{s // 60} min {s % 60} s"
    out = []
    if presenze.get("brevi"):
        out.append("Esclusi dai presenti perché collegati meno di 2 minuti: "
                   + ", ".join(f"{p['nome']} ({fmt(p['durata_s'])})" for p in presenze["brevi"]))
    if presenze.get("da_nome"):
        out.append("Riconosciuti solo dal nome (accesso Teams non verificato): " + ", ".join(presenze["da_nome"])
                   + " — conferma che abbiano partecipato davvero")
    return ". ".join(out)


def parse_presenze_csv(csv_path: Path, anagrafica: dict[str, dict] | None = None) -> dict:
    """
    Legge un CSV presenze Teams e restituisce:
    {
        "titolo": str,
        "data":   str (AAAA-MM-GG, da filename),
        "adm":   [{"nome": str, "email": str, "ruolo_teams": str}, ...],
        "sogei": [{"nome": str, "email": str}, ...],
        "altri": [{"nome": str, "email": str}, ...],
        "brevi": [{"nome": str, "email": str, "durata_s": int}, ...],
    }
    2.7.3: chi è rimasto collegato meno di SOGLIA_PRESENZA_S va in "brevi" (non è un presente); un partecipante con
    dominio non riconosciuto (es. "(Non verificato)" senza email) che è nell'Anagrafica (anche a nome invertito) è
    classificato con la sua organizzazione e il nome dell'Anagrafica. `anagrafica` = {stem: {organizzazione, email}};
    None → quella del vault che contiene il CSV (anagrafica_del_vault).
    """
    if anagrafica is None:
        anagrafica = anagrafica_del_vault(csv_path)
    text = _decode_csv(csv_path)
    lines = text.splitlines()

    result = {
        "titolo": "",
        "data": _parse_date_from_filename(csv_path.name) or "",
        "adm": [],
        "sogei": [],
        "altri": [],
        "brevi": [],
        "da_nome": [],
    }

    # Estrae il titolo dalla sezione 1. Riepilogo
    for line in lines:
        if "Titolo" in line or "Titolo riunione" in line:
            parts = line.split("\t")
            if len(parts) >= 2:
                result["titolo"] = parts[1].strip().strip('"')
                break

    # Trova la sezione "2. Partecipanti"
    in_participants = False
    header_seen = False
    seen_names: set[str] = set()

    for line in lines:
        stripped = line.strip()

        # Inizio sezione partecipanti
        if re.match(r"2\.\s*(Partecipanti|Participants)", stripped):
            in_participants = True
            header_seen = False
            continue

        # Fine sezione (inizia sezione 3)
        if in_participants and re.match(r"3\.", stripped):
            break

        if not in_participants:
            continue

        # Salta riga intestazione colonne
        parts = [p.strip() for p in line.split("\t")]
        if not header_seen:
            # La riga intestazione contiene "Nome" o "Name"
            if parts and parts[0].lower() in ("nome", "name"):
                header_seen = True
            continue

        if len(parts) < 2 or not parts[0]:
            continue

        raw_name = parts[0]
        email = parts[4].strip().lower() if len(parts) > 4 else ""
        ruolo_teams = parts[6].strip() if len(parts) > 6 else ""

        nome = _normalize_name(raw_name)

        # Evita duplicati (Teams a volte ripete la stessa persona)
        key = nome.lower()
        if key in seen_names:
            continue
        seen_names.add(key)

        durata = _durata_s(parts[3] if len(parts) > 3 else "")
        if durata is not None and durata < SOGLIA_PRESENZA_S:
            result["brevi"].append({"nome": nome, "email": email, "durata_s": durata})
            continue

        org = _classify(email)
        if org == "altro":
            trovato = _in_anagrafica(nome, anagrafica)
            o = trovato[1].get("organizzazione", "").strip().upper() if trovato else ""
            if o in ("ADM", "SOGEI"):
                nome, email, org = trovato[0], email or trovato[1].get("email", "").strip().lower(), o.lower()
                result["da_nome"].append(nome)
        if org == "adm":
            result["adm"].append({"nome": nome, "email": email, "ruolo_teams": ruolo_teams})
        elif org == "sogei":
            result["sogei"].append({"nome": nome, "email": email})
        else:
            result["altri"].append({"nome": nome, "email": email})

    return result


# ---------------------------------------------------------------------------
# Utility: stampa riepilogo (utile per debug / chiamata diretta)
# ---------------------------------------------------------------------------

def print_summary(csv_path: Path) -> None:
    r = parse_presenze_csv(csv_path)
    print(f"Titolo : {r['titolo']}")
    print(f"Data   : {r['data']}")
    print(f"\nADM ({len(r['adm'])}):")
    for p in r["adm"]:
        print(f"  {p['nome']:<35} {p['email']}")
    print(f"\nSOGEI ({len(r['sogei'])}):")
    for p in r["sogei"]:
        print(f"  {p['nome']:<35} {p['email']}")
    if r["altri"]:
        print(f"\nAltri ({len(r['altri'])}):")
        for p in r["altri"]:
            print(f"  {p['nome']:<35} {p['email']}")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Uso: python parse_presenze.py <percorso.csv>")
        sys.exit(1)
    print_summary(Path(sys.argv[1]))
