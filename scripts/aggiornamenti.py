"""Aggiornamento di LeviathADM dalla release più recente del repo pubblico (dal 2026-11-02, LeviathADM 2.3.0).

    python scripts/aggiornamenti.py            # versione corrente e ultima release (nessuna modifica)
    python scripts/aggiornamenti.py --installa # scarica lo zip del pack completo e sostituisce i file dell'app
    python scripts/aggiornamenti.py --installa --zip FILE.zip   # da uno zip già scaricato

Cosa viene sostituito: SOLO i file dell'applicazione (PERCORSI_APP: codice, script, leviathadm.html, launcher,
manuale, Template; i `.txt` delle mail già presenti in Template/ restano quelli dell'utente, le versioni
nuove vanno in `.aggiornamenti/nuovi-<versione>/Template/`). Mai il vault (`PO <anno>/`, `Anagrafica/`, `Aree/`, `Bozze da inviare/`) né il Python embedded
(`python/`). La versione precedente finisce in `.aggiornamenti/backup-<versione>/`. Dentro un repository git
(il vault reale, `.pack/`) l'aggiornamento è rifiutato: lì comanda il sync. Modulo autonomo, solo libreria standard
(gira anche dal pack; replica JS `LV.aggiornamenti` per la parte di versioni/release)."""
from __future__ import annotations
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

REPO = "sirvalerius/LeviathADM"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
ZIP_COMPLETO = "LeviathADM-demo.zip"
ZIP_WEB = "LeviathADM-demo-web.zip"
PERCORSI_APP = ("leviathadm", "scripts", "leviathadm.html", "leviathadm.cmd", "avvia_demo.py", "requirements.txt",
                "MANUALE.md", "README-DEMO.md", "SCHEMA.md", "Template")
MAI = ("PO ", "Anagrafica", "Aree", "python", "Bozze da inviare", ".pack", ".aggiornamenti", ".git")
CARTELLA_STATO = ".aggiornamenti"
_VER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


# ---- versioni ---------------------------------------------------------------------------------
def parse_versione(s: str) -> tuple[int, int, int] | None:
    m = _VER_RE.match((s or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def confronta(a: str, b: str) -> int:
    """-1, 0, 1 come cmp(a, b); una versione non valida vale meno di tutto."""
    va, vb = parse_versione(a) or (-1, -1, -1), parse_versione(b) or (-1, -1, -1)
    return (va > vb) - (va < vb)


def piu_recente(disponibile: str, corrente: str) -> bool:
    return parse_versione(disponibile) is not None and confronta(disponibile, corrente) > 0


def versione_corrente(root: Path) -> str | None:
    """`__version__` di leviathadm/__init__.py; altrimenti LV.VERSIONE di leviathadm.html (pack solo web)."""
    init = Path(root) / "leviathadm" / "__init__.py"
    if init.is_file():
        m = re.search(r'__version__\s*=\s*"(\d+\.\d+\.\d+)"', init.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    html = Path(root) / "leviathadm.html"
    if html.is_file():
        m = re.search(r"LV\.VERSIONE = '(\d+\.\d+\.\d+)'", html.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    return None


# ---- release ----------------------------------------------------------------------------------
def info_release(dati: dict) -> dict:
    """Dal JSON della release GitHub ai soli campi usati dalle app."""
    tag = (dati.get("tag_name") or "").strip()
    assets = {a.get("name"): a for a in dati.get("assets") or []}
    completo, web = assets.get(ZIP_COMPLETO) or {}, assets.get(ZIP_WEB) or {}
    return {"versione": tag[1:] if tag.startswith("v") else tag, "tag": tag, "nome": dati.get("name") or tag,
            "note": dati.get("body") or "", "pubblicata": (dati.get("published_at") or "")[:10], "pagina": dati.get("html_url") or "",
            "zip_url": completo.get("browser_download_url"), "zip_bytes": completo.get("size"),
            "zip_web_url": web.get("browser_download_url"),
            "html_url": f"https://raw.githubusercontent.com/{REPO}/{tag}/leviathadm.html"}


RADICE = Path(__file__).resolve().parents[1]   # vault o pack (scripts/ sta nella radice)


def proxy_del_sync(root: Path = RADICE) -> str | None:
    """`http.proxy` del repo (2.4.1): è il proxy con le credenziali che `sync.py` tiene aggiornato ([P] cambia password).
    Estuario git, senza repo o senza chiave: None (resta il proxy di sistema, senza credenziali)."""
    try:
        r = subprocess.run(["git", "-C", str(root), "config", "--get", "http.proxy"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return (r.stdout or "").strip() or None


def _apri_con(proxy: str | None, url: str, timeout: int):
    # Request nuova a ogni tentativo: il ProxyHandler riscrive l'host della Request (set_proxy), e riusarla in diretta fallirebbe
    req = urllib.request.Request(url, headers={"User-Agent": "LeviathADM-aggiornamenti", "Accept": "application/vnd.github+json"})
    if not proxy:
        return urllib.request.urlopen(req, timeout=timeout)   # proxy di sistema (variabili HTTP(S)_PROXY o impostazioni di Windows)
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy})).open(req, timeout=timeout)


def _apri(url: str, timeout: int, *, proxy: str | None = None, apri_con=_apri_con):
    """Prima col proxy del sync (credenziali), se c'è; se non risponde (fuori dalla rete ADM) connessione diretta, come fa il sync."""
    proxy = proxy or proxy_del_sync()
    if proxy:
        try:
            return apri_con(proxy, url, timeout)
        except urllib.error.HTTPError:
            raise   # il proxy ha risposto (es. 407 password scaduta, 403): è l'errore vero, da mostrare
        except OSError:   # URLError, timeout, DNS: proxy irraggiungibile
            pass
    return apri_con(None, url, timeout)


def ultima_release(timeout: int = 20) -> dict:
    with _apri(API_LATEST, timeout) as r:
        return info_release(json.loads(r.read().decode("utf-8")))


def disponibile(corrente: str, *, leggi=ultima_release) -> dict | None:
    """Info della release "latest" se più recente di `corrente`, altrimenti None (solleva se la rete manca)."""
    r = leggi()
    return r if piu_recente(r["versione"], corrente) else None


def percorso_controllo(root: Path) -> Path:
    return root / CARTELLA_STATO / "controllo.json"


def segnalabile(memo: dict | None, corrente: str) -> dict | None:
    """Pura (golden `aggiornamenti_segnala`): la release del promemoria da segnalare — se è ancora più recente della
    versione installata (dopo un'installazione nello stesso giorno non lo è più) e non è stata ignorata."""
    memo = memo or {}
    disp = memo.get("disponibile")
    if not disp or not piu_recente(disp.get("versione", ""), corrente) or memo.get("ignorata") == disp.get("versione"):
        return None
    return disp


def _leggi_memo(stato: Path) -> dict:
    try:
        memo = json.loads(stato.read_text(encoding="utf-8"))
        return memo if isinstance(memo, dict) else {}
    except (OSError, ValueError):
        return {}


def _scrivi_memo(stato: Path, memo: dict) -> None:
    try:
        stato.parent.mkdir(parents=True, exist_ok=True)
        stato.write_text(json.dumps(memo, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def controllo_giornaliero(corrente: str, stato: Path, *, oggi: str | None = None, leggi=ultima_release) -> dict | None:
    """Controllo automatico al primo avvio della giornata (2.4.1): l'esito resta in `stato` (JSON {data, disponibile,
    ignorata}); nello stesso giorno si riusa senza rete, riconfrontato con la versione installata (`segnalabile`). Una
    lettura fallita non si registra (si riprova al prossimo avvio) e non solleva: l'app parte come sempre.
    Replica JS `LV.aggiornamenti.controlloGiornaliero` (localStorage)."""
    oggi = oggi or datetime.now().strftime("%Y-%m-%d")
    memo = _leggi_memo(stato)
    if memo.get("data") == oggi:
        return segnalabile(memo, corrente)
    try:
        r = disponibile(corrente, leggi=leggi)
    except Exception:  # noqa: BLE001 — rete, proxy, API GitHub, JSON
        return None
    memo = {"data": oggi, "disponibile": r, "ignorata": memo.get("ignorata")}
    _scrivi_memo(stato, memo)
    return segnalabile(memo, corrente)


def ignora(stato: Path, versione: str) -> None:
    """Pulsante "Ignora" del banner: quella versione non si segnala più (una successiva sì)."""
    memo = _leggi_memo(stato)
    memo["ignorata"] = versione
    _scrivi_memo(stato, memo)


def scarica(url: str, dest: Path, stampa=print, timeout: int = 60) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _apri(url, timeout) as r, open(dest, "wb") as out:
        totale = int(r.headers.get("Content-Length") or 0)
        letti, tacca = 0, 0
        while True:
            blocco = r.read(1 << 18)
            if not blocco:
                break
            out.write(blocco)
            letti += len(blocco)
            if totale and letti * 10 // totale > tacca:
                tacca = letti * 10 // totale
                stampa(f"  scaricato {letti // (1 << 20)} MB di {totale // (1 << 20)} MB")
    stampa(f"  salvato {dest} ({letti // (1 << 20)} MB)")
    return dest


# ---- installazione ----------------------------------------------------------------------------
def motivo_non_aggiornabile(root: Path) -> str | None:
    """None se la cartella può essere aggiornata dal pack; altrimenti il motivo."""
    for p in (Path(root).resolve(), *Path(root).resolve().parents):
        if (p / ".git").exists():
            return f"la cartella sta in un repository git ({p}): aggiorna con git/sync, non dal pack"
    return None


def _radice_pack(zf: zipfile.ZipFile) -> str:
    """Prefisso della cartella radice dentro lo zip ('LeviathADM-demo/' o ''): dove sta leviathadm.html."""
    for n in zf.namelist():
        if n.endswith("leviathadm.html") and n.count("/") <= 1:
            return n[: -len("leviathadm.html")]
    raise ValueError("lo zip non è un pack di LeviathADM (manca leviathadm.html)")


def installa(zip_path: Path, root: Path, *, stampa=print, forza: bool = False) -> dict:
    """Sostituisce PERCORSI_APP in root con quelli del pack nello zip; backup in .aggiornamenti/backup-<da>/.
    ValueError se lo zip non è un pack o non è più recente (salvo forza)."""
    root = Path(root)
    da = versione_corrente(root) or "?"
    with zipfile.ZipFile(zip_path) as zf:
        prefisso = _radice_pack(zf)
        with tempfile.TemporaryDirectory() as tmp:
            zf.extractall(tmp)
            pack = Path(tmp) / prefisso if prefisso else Path(tmp)
            a = versione_corrente(pack)
            if a is None:
                raise ValueError("lo zip non è un pack di LeviathADM (versione non trovata)")
            if not forza and not piu_recente(a, da):
                raise ValueError(f"la versione nello zip ({a}) non è più recente di quella installata ({da})")
            stampa(f"Aggiornamento {da} → {a} in {root}")
            backup = root / CARTELLA_STATO / f"backup-{da}"
            if backup.exists():
                shutil.rmtree(backup)
            backup.mkdir(parents=True)
            sostituiti: list[str] = []
            conservati: list[str] = []
            for nome in PERCORSI_APP:
                src, dst = pack / nome, root / nome
                if not src.exists():
                    continue
                personali = {q.name: q.read_bytes() for q in dst.glob("*.txt")} if nome == "Template" and dst.is_dir() else {}
                if dst.exists():
                    shutil.move(str(dst), str(backup / nome))
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
                for q, dati in personali.items():   # i .txt delle mail in Template/ sono personalizzabili: restano quelli dell'utente
                    nuovo = dst / q
                    if nuovo.exists() and nuovo.read_bytes() != dati:
                        ref = root / CARTELLA_STATO / f"nuovi-{a}" / "Template" / q
                        ref.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(nuovo, ref)
                        conservati.append(f"Template/{q}")
                    nuovo.write_bytes(dati)
                sostituiti.append(nome)
                stampa(f"  sostituito {nome}")
            if conservati:
                stampa(f"  conservati i tuoi template: {', '.join(conservati)} (le versioni nuove sono in {root / CARTELLA_STATO / f'nuovi-{a}'})")
    esito = {"da": da, "a": a, "quando": datetime.now().isoformat(timespec="seconds"), "sostituiti": sostituiti,
             "conservati": conservati, "backup": str(backup), "zip": str(zip_path)}
    (root / CARTELLA_STATO / "ultimo.json").write_text(json.dumps(esito, indent=2, ensure_ascii=False), encoding="utf-8")
    stampa(f"Fatto: LeviathADM {a}. Versione precedente in {backup}. Riavvia l'app.")
    return esito


# ---- CLI --------------------------------------------------------------------------------------
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--installa", action="store_true", help="scarica (o usa --zip) e installa la release più recente")
    p.add_argument("--zip", type=Path, help="pack già scaricato (salta il download)")
    p.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help="cartella dell'app (default: quella di questo script)")
    p.add_argument("--forza", action="store_true", help="installa anche se non più recente")
    a = p.parse_args(argv)
    root = a.root.resolve()
    corrente = versione_corrente(root) or "?"
    print(f"Versione installata: {corrente} ({root})")
    motivo = motivo_non_aggiornabile(root)
    if a.installa and motivo:
        print(f"Aggiornamento non possibile: {motivo}")
        return 2
    if a.zip:
        if not a.installa:
            print("--zip richiede --installa")
            return 2
        installa(a.zip, root, forza=a.forza)
        return 0
    try:
        r = ultima_release()
    except Exception as e:  # noqa: BLE001 — rete, proxy, API
        print(f"Impossibile leggere l'ultima release da GitHub: {e}")
        return 3
    print(f"Ultima release: {r['versione']} del {r['pubblicata']} — {r['pagina']}")
    if not piu_recente(r["versione"], corrente) and not a.forza:
        print("Sei già alla versione più recente.")
        return 0
    if not a.installa:
        print("Disponibile: esegui con --installa per aggiornare.")
        return 0
    if not r["zip_url"]:
        print(f"La release non ha l'asset {ZIP_COMPLETO}.")
        return 3
    dest = root / CARTELLA_STATO / f"{r['tag']}-{ZIP_COMPLETO}"
    print(f"Scarico {r['zip_url']} ...")
    scarica(r["zip_url"], dest)
    installa(dest, root, forza=a.forza)
    return 0


if __name__ == "__main__":
    sys.exit(main())
