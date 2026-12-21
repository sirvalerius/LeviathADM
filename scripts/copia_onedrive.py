"""copia_onedrive.py — tiene allineata la copia OneDrive del vault (Desktop/PO VAULT) con il vault git, e ci scrive il testo dei PDF.

La copia OneDrive è quella che leggono l'agente Copilot Studio e, all'ufficio, LeviathADM Web; il vault git è quello del
sync. Estuario questo modulo le due cartelle divergono (l'agente legge schede vecchie, i file prodotti dalla web o
dall'agente nella copia non arrivano mai nel repository).

Allineamento a tre vie: un registro locale (`.copia_onedrive.json`, gitignorato) ricorda per ogni file il contenuto
(SHA-1) dell'ultimo allineamento; così si sa quale lato è cambiato e si propagano creazioni, modifiche e cancellazioni
(anche gli spostamenti, che sono cancellazione + creazione) in entrambi i sensi. Se sono cambiati entrambi i lati vince il
vault git e la versione della copia viene messa da parte in `PO VAULT/.conflitti-sync/<AAAAMMGG-HHMM>/`: niente va perso.

Primo allineamento (registro assente): il vault git è autorevole. File diversi → vince git (copia messa da parte); file
solo nella copia → importati se il percorso non è mai esistito nella storia git (es. il Piano di Test scritto
dall'agente), altrimenti sono avanzi di file spostati o cancellati nel repository (una bozza ormai in inviati/) e vanno
messi da parte, non resuscitati.

Ambito: le cartelle `PO <anno>`, Anagrafica, Aree, Template, Manuale protocollo e i file `PO <anno>.md`, SCHEMA.md,
leviathadm.html della radice; mai codice, `.git`, cartelle nascoste, `Bozze da inviare/`, lock di Office (`~$…`).

Testo dei PDF: "Leggi file vault" dell'agente restituisce i PDF in binario, quindi per ogni PDF dell'ambito si scrive
`PO VAULT/.testo-pdf/<percorso del PDF>.md` col testo estratto (pypdf). La cartella col punto è ignorata dagli indici
di LeviathADM (Python e web) e dall'allineamento.

Copia: variabile LEVIATHADM_COPIA_ONEDRIVE, poi `git config leviathadm.copiaOnedrive`, poi `Desktop/PO VAULT` sotto
OneDrive aziendale, OneDrive personale e il profilo utente; vale solo una cartella con dentro un `PO <anno>/` e diversa
dal vault. Nessuna copia → non fa nulla (es. il PC di casa).

Uso: python scripts/copia_onedrive.py      (lo chiama anche sync.py, dopo il pull e prima del commit)
"""
from __future__ import annotations
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

VAULT = Path(__file__).resolve().parent.parent
REGISTRO = ".copia_onedrive.json"
CARTELLA_TESTO = ".testo-pdf"
CARTELLA_CONFLITTI = ".conflitti-sync"
CARTELLE = ("Anagrafica", "Aree", "Template", "Manuale protocollo")
FILE_RADICE = ("SCHEMA.md", "leviathadm.html")
_PIANO_DIR = re.compile(r"^PO \d{4}$")
_PIANO_MD = re.compile(r"^PO \d{4}\.md$")
_CARTELLE_IGNORATE = frozenset({"__pycache__", "Bozze da inviare", "node_modules"})
_FILE_IGNORATI = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})
VUOTO = {"importati": 0, "esportati": 0, "cancellati": 0, "conflitti": 0, "errori": 0, "esclusi_rimossi": 0, "sospesi": 0}
# Oltre questo numero di file spariti dalla copia in un solo giro (cartella spostata o riordinata su OneDrive, download non
# finito) le cancellazioni NON passano al vault: decide l'utente (cancella / ripristina nella copia / lascia in sospeso).
# ponytail: soglia fissa; rendila configurabile solo se 3 si rivela troppo stretta nell'uso.
SOGLIA_CANCELLAZIONI = 3

# File di esclusione nella radice del vault, sintassi .gitignore. Se manca valgono queste regole (le stesse del file
# distribuito): nella copia OneDrive non deve comparire nulla che riveli gli strumenti di sviluppo del vault.
FILE_ESCLUSIONI = ".onedriveignore"
ESCLUSIONI_DEFAULT = (
    ".git/", ".gitignore", ".gitattributes", ".gitmodules", ".onedriveignore", ".copia_onedrive.json*",
    ".claude/", "CLAUDE.md", "RIPRESA_SESSIONE.md", ".superpowers/", ".launch/", ".pack/", ".aggiornamenti/", ".obsidian/",
    "/SCHEMA.md", "/leviathadm.html", "/Template/copilot/*.md",
    "*.py", "*.pyc", "__pycache__/", "*.cmd", "*.ps1", "**/_audit/", "requirements.txt", "pytest.ini",
)


def _glob_rx(modello: str) -> str:
    out, i = "", 0
    while i < len(modello):
        if modello.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif modello.startswith("**", i):
            out, i = out + ".*", i + 2
        elif modello[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif modello[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(modello[i]), i + 1
    return out


class Esclusioni:
    """Regole stile .gitignore: `#` commento, `/` finale = cartella, `/` iniziale o interno = percorso dalla radice,
    `*` `?` `**`, `!` = eccezione; vince l'ultima regola che corrisponde. Una cartella esclusa esclude tutto il contenuto."""

    def __init__(self, righe):
        self._regole: list[tuple[re.Pattern, bool, bool]] = []
        for riga in righe:
            r = riga.strip()
            if not r or r.startswith("#"):
                continue
            neg = r.startswith("!")
            r = r[1:] if neg else r
            solo_cartella = r.endswith("/")
            r = r.rstrip("/")
            ancorato = "/" in r
            r = r.lstrip("/")
            if not r:
                continue
            self._regole.append((re.compile(("^" if ancorato else "^(?:.*/)?") + _glob_rx(r) + "$"), neg, solo_cartella))

    def esclude(self, rel: str) -> bool:
        parti = rel.split("/")
        cartelle = ["/".join(parti[:i]) for i in range(1, len(parti))]
        esito = False
        for rx, neg, solo_cartella in self._regole:
            candidati = cartelle if solo_cartella else cartelle + [rel]
            if any(rx.match(c) for c in candidati):
                esito = not neg
        return esito


def carica_esclusioni(vault: Path) -> Esclusioni:
    f = vault / FILE_ESCLUSIONI
    try:
        return Esclusioni(f.read_text(encoding="utf-8").splitlines())
    except OSError:
        return Esclusioni(ESCLUSIONI_DEFAULT)


# ---------------------------------------------------------------- percorsi

def _lp(p: Path) -> str:
    """Percorso assoluto con prefisso \\\\?\\ su Windows: i nomi lunghi di _fonti superano i 260 caratteri."""
    s = str(Path(p).resolve())
    return "\\\\?\\" + s if os.name == "nt" and not s.startswith("\\\\?\\") else s


def _ignorato(nome: str, cartella: bool) -> bool:
    if nome.startswith("."):
        return True
    if cartella:
        return nome in _CARTELLE_IGNORATE
    return nome.startswith("~$") or nome.lower() in _FILE_IGNORATI or nome.lower().endswith(".tmp")


def elenca(radice: Path, esclusioni: Esclusioni | None = None) -> dict[str, tuple[int, int]]:
    """{percorso relativo con '/': (dimensione, mtime_ns)} dei file nell'ambito dell'allineamento, esclusioni tolte."""
    out = _elenca_ambito(radice)
    return {r: st for r, st in out.items() if not (esclusioni and esclusioni.esclude(r))}


def _elenca_ambito(radice: Path) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    if not radice.is_dir():
        return out
    for voce in sorted(os.listdir(_lp(radice))):
        assoluto = os.path.join(_lp(radice), voce)
        if os.path.isdir(assoluto):
            if not (_PIANO_DIR.match(voce) or voce in CARTELLE):
                continue
            for cart, dirs, files in os.walk(assoluto):
                dirs[:] = sorted(d for d in dirs if not _ignorato(d, True))
                for f in sorted(files):
                    if _ignorato(f, False):
                        continue
                    p = os.path.join(cart, f)
                    st = os.stat(p)
                    rel = os.path.relpath(p, _lp(radice)).replace("\\", "/")
                    out[rel] = (st.st_size, st.st_mtime_ns)
        elif _PIANO_MD.match(voce) or voce in FILE_RADICE:
            st = os.stat(assoluto)
            out[voce] = (st.st_size, st.st_mtime_ns)
    return out


def trova_copia(vault: Path = VAULT, git_config: Callable[[], str] | None = None) -> Path | None:
    def da_git() -> str:
        try:
            r = subprocess.run(["git", "-C", str(vault), "config", "--get", "leviathadm.copiaOnedrive"],
                               capture_output=True, text=True, timeout=10)
            return r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    candidati = [os.environ.get("LEVIATHADM_COPIA_ONEDRIVE", ""), (git_config or da_git)()]
    for base in ("OneDriveCommercial", "OneDrive", "USERPROFILE"):
        if os.environ.get(base):
            candidati.append(str(Path(os.environ[base]) / "Desktop" / "PO VAULT"))
    v = vault.resolve()
    for c in candidati:
        if not c:
            continue
        p = Path(c)
        if not p.is_dir():
            continue
        r = p.resolve()
        if r == v or v in r.parents or r in v.parents:
            continue
        if any(d.is_dir() and _PIANO_DIR.match(d.name) for d in p.iterdir()):
            return p
    return None


# ---------------------------------------------------------------- registro e operazioni sui file

def _leggi_registro(reg: Path) -> dict | None:
    try:
        d = json.loads(reg.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("file"), dict) else None
    except (OSError, ValueError):
        return None


def _scrivi_registro(reg: Path, dati: dict) -> None:
    tmp = reg.with_name(reg.name + ".tmp")
    tmp.write_text(json.dumps(dati, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    os.replace(tmp, reg)


def _sha1(p: Path) -> str:
    h = hashlib.sha1()
    with open(_lp(p), "rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            h.update(blocco)
    return h.hexdigest()


def _hash(radice: Path, rel: str, stat: tuple[int, int] | None, voce: dict | None, lato: str) -> str | None:
    """Hash attuale del file, riusando quello del registro se dimensione e mtime non sono cambiati."""
    if stat is None:
        return None
    if voce and voce.get(lato) == list(stat):
        return voce["h"]
    return _sha1(radice / rel)


def _copia_file(src: Path, dst: Path) -> None:
    os.makedirs(os.path.dirname(_lp(dst)), exist_ok=True)
    shutil.copy2(_lp(src), _lp(dst))


def _cancella(radice: Path, rel: str) -> None:
    os.remove(_lp(radice / rel))
    cart = (radice / rel).parent
    while cart != radice and radice in cart.parents:   # cartelle rimaste vuote (es. dopo uno spostamento)
        try:
            os.rmdir(_lp(cart))
        except OSError:
            break
        cart = cart.parent


def _metti_da_parte(copia: Path, rel: str, adesso: str) -> None:
    _copia_file(copia / rel, copia / CARTELLA_CONFLITTI / adesso / rel)


def _stat(p: Path) -> list[int]:
    st = os.stat(_lp(p))
    return [st.st_size, st.st_mtime_ns]


def storia_git(vault: Path = VAULT) -> set[str]:
    """Tutti i percorsi mai esistiti nel repository (serve solo al primo allineamento)."""
    try:
        r = subprocess.run(["git", "-C", str(vault), "-c", "core.quotepath=false", "log", "--all", "--name-only",
                            "--format=", "--no-renames"], capture_output=True, text=True, encoding="utf-8", timeout=300)
        return {r.strip() for r in r.stdout.splitlines() if r.strip()}
    except (OSError, subprocess.SubprocessError):
        return set()


def _togli_esclusi_dalla_copia(vault: Path, copia: Path, esclusioni: Esclusioni, esito: dict, log) -> None:
    """Ogni file escluso presente nella copia (in tutta la copia, non solo nell'ambito: anche un .git o un CLAUDE.md
    copiati a mano) viene tolto se esiste anche nel vault; se esiste solo nella copia lo si segnala e lo si lascia."""
    base = _lp(copia)
    for cart, dirs, files in os.walk(base):
        rel_cart = os.path.relpath(cart, base).replace("\\", "/")
        if rel_cart == ".":
            dirs[:] = [d for d in dirs if d not in (CARTELLA_TESTO, CARTELLA_CONFLITTI)]
        for f in files:
            rel = f if rel_cart == "." else f"{rel_cart}/{f}"
            if not esclusioni.esclude(rel):
                continue
            try:
                if os.path.exists(_lp(vault / rel)):
                    _cancella(copia, rel)
                    esito["esclusi_rimossi"] += 1
                    log(f"   escluso, tolto dalla copia OneDrive: {rel}")
                else:
                    log(f"   escluso ma presente solo nella copia OneDrive (lasciato, da rimuovere a mano): {rel}")
            except OSError as e:
                esito["errori"] += 1
                log(f"   escluso, non tolto dalla copia ({e}): {rel}")


# ---------------------------------------------------------------- allineamento a tre vie

def allinea(vault: Path, copia: Path, registro: Path, *, storia: set[str] | None = None, adesso: str | None = None,
            log: Callable[[str], None] = lambda s: None,
            decidi: Callable[[list[str]], str] | None = None) -> dict[str, int]:
    """decidi(elenco) è chiamata solo se più di SOGLIA_CANCELLAZIONI file sono spariti dalla copia: "cancella" (anche dal
    vault), "ripristina" (di nuovo nella copia), altro = in sospeso (vault intatto, riproposti al giro dopo). None = sospeso."""
    adesso = adesso or datetime.now().strftime("%Y%m%d-%H%M")
    dati = _leggi_registro(registro)
    primo = dati is None
    dati = dati or {"file": {}, "pdf": {}}
    voci: dict[str, dict] = dati["file"]
    storia = storia if storia is not None else set()
    esclusioni = carica_esclusioni(vault)
    esito = dict(VUOTO)
    _togli_esclusi_dalla_copia(vault, copia, esclusioni, esito, log)
    g_stat, o_stat = elenca(vault, esclusioni), elenca(copia, esclusioni)   # gli esclusi escono anche dal registro, senza toccare il vault

    def registra(rel: str, h: str) -> None:
        voci[rel] = {"h": h, "g": _stat(vault / rel), "o": _stat(copia / rel)}

    spariti: list[str] = []                                         # cancellati nella copia: verso il vault dopo il blocco

    for rel in sorted(set(g_stat) | set(o_stat) | set(voci)):
        gs, os_, voce = g_stat.get(rel), o_stat.get(rel), voci.get(rel)
        try:
            gh = _hash(vault, rel, gs, voce, "g")
            oh = _hash(copia, rel, os_, voce, "o")
            if voce is None:
                if gs and os_:
                    if gh != oh:                                    # mai allineati e diversi: vince git
                        _metti_da_parte(copia, rel, adesso)
                        _copia_file(vault / rel, copia / rel)
                        esito["conflitti"] += 1
                        log(f"   conflitto (vince git, copia in {CARTELLA_CONFLITTI}/{adesso}): {rel}")
                    registra(rel, gh)
                elif gs:
                    _copia_file(vault / rel, copia / rel)
                    esito["esportati"] += 1
                    registra(rel, gh)
                elif os_:
                    if primo and rel in storia:                     # avanzo di un file spostato/cancellato nel repository
                        _metti_da_parte(copia, rel, adesso)
                        _cancella(copia, rel)
                        esito["conflitti"] += 1
                        log(f"   avanzo della copia messo da parte: {rel}")
                    else:
                        _copia_file(copia / rel, vault / rel)
                        esito["importati"] += 1
                        log(f"   importato dalla copia OneDrive: {rel}")
                        registra(rel, oh)
                continue
            g_cambiato, o_cambiato = gh != voce["h"], oh != voce["h"]
            if not g_cambiato and not o_cambiato:
                if [gs and list(gs), os_ and list(os_)] != [voce.get("g"), voce.get("o")]:
                    registra(rel, gh)                               # solo mtime toccato (checkout, OneDrive): niente da copiare
                continue
            if g_cambiato and o_cambiato and gh == oh:
                if gh is None:
                    voci.pop(rel)
                else:
                    registra(rel, gh)
                continue
            if g_cambiato and o_cambiato:                           # entrambi cambiati in modo diverso: vince git
                if os_:
                    _metti_da_parte(copia, rel, adesso)
                esito["conflitti"] += 1
                log(f"   conflitto (vince git, copia in {CARTELLA_CONFLITTI}/{adesso}): {rel}")
                o_cambiato = False
            if g_cambiato:
                if gs:
                    _copia_file(vault / rel, copia / rel)
                    esito["esportati"] += 1
                    registra(rel, gh)
                else:
                    if os_:
                        _cancella(copia, rel)
                    esito["cancellati"] += 1
                    voci.pop(rel)
            elif o_cambiato:
                if os_:
                    _copia_file(copia / rel, vault / rel)
                    esito["importati"] += 1
                    log(f"   importato dalla copia OneDrive: {rel}")
                    registra(rel, oh)
                else:
                    spariti.append(rel)
        except OSError as e:                                        # file aperto, OneDrive occupato: si riprova al prossimo giro
            esito["errori"] += 1
            log(f"   non allineato ({e.__class__.__name__}: {e}): {rel}")
    _cancellazioni_verso_il_vault(vault, copia, spariti, voci, registra, esito, log, decidi)
    _scrivi_registro(registro, dati)
    return esito


def _cancellazioni_verso_il_vault(vault, copia, spariti, voci, registra, esito, log, decidi) -> None:
    scelta = "cancella"
    if len(spariti) > SOGLIA_CANCELLAZIONI:
        log(f"   ATTENZIONE: {len(spariti)} file spariti dalla copia OneDrive (più di {SOGLIA_CANCELLAZIONI}): "
            "non li cancello dal vault senza conferma.")
        for rel in spariti[:20]:
            log(f"      {rel}")
        if len(spariti) > 20:
            log(f"      … e altri {len(spariti) - 20}")
        scelta = decidi(spariti) if decidi else "sospendi"
    for rel in spariti:
        try:
            if scelta == "cancella":
                _cancella(vault, rel)
                esito["cancellati"] += 1
                log(f"   cancellato (cancellato o spostato nella copia OneDrive): {rel}")
                voci.pop(rel)
            elif scelta == "ripristina":
                _copia_file(vault / rel, copia / rel)
                esito["esportati"] += 1
                registra(rel, voci[rel]["h"])
            else:
                esito["sospesi"] += 1                                # registro invariato: riproposti al giro dopo
        except OSError as e:
            esito["errori"] += 1
            log(f"   non allineato ({e.__class__.__name__}: {e}): {rel}")
    if scelta == "ripristina" and spariti:
        log(f"   {len(spariti)} file ripristinati nella copia OneDrive.")
    elif esito["sospesi"]:
        log(f"   {esito['sospesi']} cancellazioni in sospeso: il vault è intatto. Per decidere esegui il sync da console "
            "(sync.cmd) e rispondi, oppure sync.py --conferma-cancellazioni / --ripristina-cancellazioni.")


# ---------------------------------------------------------------- testo dei PDF

def _estrai(pdf: Path) -> tuple[int, str]:
    import pypdf
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    with open(_lp(pdf), "rb") as f:
        r = pypdf.PdfReader(f)
        pagine = [(p.extract_text() or "").strip() for p in r.pages]
    corpo = "\n\n".join(f"## Pagina {i}\n\n{t}" for i, t in enumerate(pagine, 1) if t)
    return len(pagine), corpo


def testi_pdf(vault: Path, copia: Path, registro: Path, *, oggi: str | None = None,
              log: Callable[[str], None] = lambda s: None) -> int:
    """Scrive/aggiorna `.testo-pdf/<rel>.md` nella copia per ogni PDF dell'ambito; rimuove quelli dei PDF spariti.
    Ritorna i testi scritti; -1 se pypdf non è installato."""
    try:
        import pypdf  # noqa: F401
    except ImportError:
        log("   testo dei PDF saltato: manca pypdf (pip install pypdf)")
        return -1
    oggi = oggi or datetime.now().strftime("%Y-%m-%d")
    dati = _leggi_registro(registro) or {"file": {}, "pdf": {}}
    fatti: dict[str, str] = dati.setdefault("pdf", {})
    base = copia / CARTELLA_TESTO
    pdf = {rel: st for rel, st in elenca(vault, carica_esclusioni(vault)).items() if rel.lower().endswith(".pdf")}
    scritti = 0
    for rel, st in pdf.items():
        dest = base / (rel + ".md")
        try:
            h = _hash(vault, rel, st, dati["file"].get(rel), "g")
            if fatti.get(rel) == h and os.path.exists(_lp(dest)):
                continue
            try:
                n, corpo = _estrai(vault / rel)
                if not corpo:
                    corpo = "> testo non estraibile: il PDF non contiene testo (probabilmente una scansione)."
            except Exception as e:                                  # PDF danneggiato o cifrato: lo si dice, non si blocca il sync
                n, corpo = 0, f"> testo non estraibile: {e.__class__.__name__}: {e}"
            testo = (f"---\nfonte: {rel}\npagine: {n}\nestratto: {oggi}\n---\n\n# {Path(rel).name}\n\n"
                     "> Testo estratto automaticamente dal PDF per la lettura da parte dell'agente: impaginazione e tabelle "
                     "non sono fedeli; fa fede il PDF.\n\n" + corpo + "\n")
            os.makedirs(os.path.dirname(_lp(dest)), exist_ok=True)
            with open(_lp(dest), "w", encoding="utf-8", newline="\n") as f:
                f.write(testo)
            fatti[rel] = h
            scritti += 1
        except OSError as e:
            log(f"   testo del PDF non scritto ({e}): {rel}")
    for rel in [r for r in fatti if r not in pdf]:
        fatti.pop(rel)
    if base.is_dir():                                               # testi orfani (PDF cancellati o spostati)
        for cart, _dirs, files in os.walk(_lp(base), topdown=False):
            for f in files:
                p = os.path.join(cart, f)
                rel = os.path.relpath(p, _lp(base)).replace("\\", "/")
                if not (rel.endswith(".md") and rel[:-3] in pdf):
                    os.remove(p)
            if cart != _lp(base):
                try:
                    os.rmdir(cart)
                except OSError:
                    pass
    _scrivi_registro(registro, dati)
    return scritti


# ---------------------------------------------------------------- ingresso

def sincronizza(vault: Path = VAULT, log: Callable[[str], None] = print,
                decidi: Callable[[list[str]], str] | None = None) -> dict[str, int] | None:
    """Allineamento + testi dei PDF; None se su questo PC non c'è la copia OneDrive. Non solleva mai: è un passo del sync."""
    copia = trova_copia(vault)
    if copia is None:
        return None
    registro = vault / REGISTRO
    try:
        log(f"   Copia OneDrive: {copia}")
        storia = storia_git(vault) if _leggi_registro(registro) is None else set()
        if not registro.exists():
            log("   Primo allineamento: il vault git è autorevole (versioni diverse della copia messe da parte).")
        esito = allinea(vault, copia, registro, storia=storia, log=log, decidi=decidi)
        n = testi_pdf(vault, copia, registro, log=log)
        log(f"   {esito['importati']} importati · {esito['esportati']} esportati · {esito['cancellati']} cancellati · "
            f"{esito['conflitti']} conflitti · {esito['errori']} da riprovare"
            + (f" · {esito['sospesi']} cancellazioni in sospeso" if esito["sospesi"] else "")
            + (f" · {n} testi PDF aggiornati" if n >= 0 else ""))
        return esito
    except Exception as e:
        log(f"   ERRORE allineamento copia OneDrive: {e} — proseguo")
        return None


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(0 if sincronizza() is not None else 1)
