"""
sync_bozze_folder.py — sincronizza la cartella "Bozze da inviare\" con le bozze correnti.

Gestisce due categorie, in due sottocartelle distinte:

1. Bozze iniziali/  (non ancora inviate):
   Hardlink NTFS per ogni .docx e .msg dei resoconti
   presenti nella root del rilascio (non ancora in inviati/).

2. Definitivi/  (approvati, in attesa di invio):
   Hardlink per *_definitivo.msg e .pdf dei resoconti
   in inviati/ che hanno data_approvazione ma non sono ancora
   stati confermati come inviati (definitivo_inviato != true).

3. Da mandare in firma/<codice> - <Lettera>/  (dal 3.1.0):
   COPIA (non hardlink) dei PDF di "<rilascio>/da mandare in firma/<Lettera>/"
   per le lettere elencate in "Da mandare in firma" di Da firmare.md. Si può
   lavorare sulla copia: un file toccato qui non viene più aggiornato dal
   rilascio. Quando la lettera esce dalla lista la copia si ricompone nella
   cartella del rilascio (sync_firma): file modificati o aggiunti qui tornano
   nel rilascio, un file modificato in entrambi i posti resta in due versioni
   ("<nome> (da Bozze da inviare)"), un file cancellato qui resta nel rilascio.
   Registro delle copie: Da mandare in firma/.copia.json (sha1 alla copia).

Rimuove i link non più pertinenti, compresi eventuali file rimasti
nella root della cartella dal vecchio layout piatto.

Uso:
    python scripts/sync_bozze_folder.py

La cartella "Bozze da inviare\" è nel .gitignore — non viene versionata.
Riesegui lo script (o il daily_check.py) dopo ogni modifica.
"""
from __future__ import annotations
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

VAULT = Path(__file__).parent.parent
LAVORI = VAULT / "PO 2026"
DEST = VAULT / "Bozze da inviare"
DIR_BOZZE = DEST / "Bozze iniziali"
DIR_DEFINITIVI = DEST / "Definitivi"
DIR_FIRMA = DEST / "Da mandare in firma"
MANIFEST = DIR_FIRMA / ".copia.json"
SUFFISSO_CONFLITTO = " (da Bozze da inviare)"

sys.path.insert(0, str(Path(__file__).parent))
from mail_utils import collaudo_resoconto_pronto, parse_frontmatter, salta_definitivo  # noqa: E402


def collect_bozze_files() -> list[Path]:
    """Bozze iniziali: .docx e .msg nella root del rilascio (non inviati/).
    Un resoconto di collaudo precompilato in anticipo (per essere mostrato e
    approvato in sede di riunione) resta escluso finché il collaudo non si
    è davvero svolto — vedi collaudo_resoconto_pronto."""
    files = []
    for md in LAVORI.glob("ADM*/*.md"):
        if " - 20" not in md.name:
            continue
        if "inviati" in md.parts:
            continue
        if not collaudo_resoconto_pronto(md):
            continue
        for ext in (".docx", ".msg"):
            f = md.with_suffix(ext)
            if f.exists():
                files.append(f)
    return sorted(files)


def collect_convocazioni_files() -> list[Path]:
    """Convocazioni (riunioni da fissare): .eml e .ics nella root del rilascio.
    Non hanno un .md resoconto abbinato, quindi non vengono raccolte da
    collect_bozze_files: le raccoglie per pattern sul nome file."""
    files = []
    for ext in ("eml", "ics"):
        files.extend(LAVORI.glob(f"ADM*/*Convocazione*.{ext}"))
    return sorted(files)


def collect_definitivi_files() -> list[Path]:
    """Definitivi: *_definitivo.msg e .pdf in inviati/ con approvazione non ancora confermata."""
    files = []
    for md in LAVORI.glob("ADM*/inviati/*.md"):
        if "_archivio" in md.parts:
            continue
        if " - 20" not in md.name:
            continue
        fm = parse_frontmatter(md)
        if not fm.get("data_approvazione", "").strip():
            continue
        if fm.get("definitivo_inviato", "").lower() == "true" or salta_definitivo(fm):  # stessa regola di build_bozze
            continue
        msg = md.with_name(md.stem + " - definitivo.msg")
        pdf = md.with_suffix(".pdf")
        for f in (msg, pdf):
            if f.exists():
                files.append(f)
    return sorted(files)


def collect_firma_dirs() -> dict[str, Path]:
    """Lettere in "Da mandare in firma" (stessa regola di Da firmare.md) -> cartella dei PDF nel rilascio."""
    import build_da_firmare
    da_mandare, _ = build_da_firmare._collect(prepara=False)
    return {f"{x['codice']} - {x['label']}": LAVORI / x["codice"] / "da mandare in firma" / x["label"]
            for x in da_mandare}


def _sha(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def _rientra(f: Path, rel: str, target: Path, base: str | None) -> None:
    """Riporta nel rilascio un file della copia in Bozze, senza perdere lavoro (vedi docstring del modulo)."""
    h = _sha(f)
    if h == base:                                   # mai toccato nella copia: comanda il rilascio
        f.unlink()
    elif not target.exists():                       # aggiunto nella copia (o sparito dal rilascio)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(target))
    elif _sha(target) == h:
        f.unlink()
    elif _sha(target) == base:                      # modificato solo nella copia
        os.replace(f, target)
    else:                                           # modificato in entrambi: si tengono tutte e due
        alt, n = target.with_name(target.stem + SUFFISSO_CONFLITTO + target.suffix), 2
        while alt.exists():
            alt, n = target.with_name(f"{target.stem}{SUFFISSO_CONFLITTO} {n}{target.suffix}"), n + 1
        shutil.move(str(f), str(alt))


def sync_firma(pending: list[dict]) -> tuple[int, int]:
    """Copie delle lettere da mandare in firma e loro rientro nel rilascio. Ritorna (aggiornati, ricomposti)."""
    DIR_FIRMA.mkdir(parents=True, exist_ok=True)
    man: dict[str, str] = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    wanted = collect_firma_dirs()
    aggiornati = ricomposti = 0

    for nome, src in wanted.items():
        if not src.is_dir():
            continue
        dst = DIR_FIRMA / nome
        dst.mkdir(exist_ok=True)
        sorgenti = {f.name for f in src.iterdir() if f.is_file()}
        for nome_f in sorted(sorgenti):
            f, d, rel = src / nome_f, dst / nome_f, f"{nome}/{nome_f}"
            h = _sha(f)
            if d.exists():
                hd = _sha(d)
                if hd == h:
                    man[rel] = h
                    continue
                if hd != man.get(rel):
                    continue                        # toccato a mano nella copia: resta com'è
            try:
                shutil.copy2(f, d)
                man[rel] = h
                print(f"  AGGIUNTO {d.relative_to(DIR_FIRMA.parent)}")
                aggiornati += 1
            except OSError as e:
                pending.append({"azione": "copia firma", "file": rel, "errore": str(e)})
        for d in dst.iterdir():                     # sparito dal rilascio e mai toccato: via anche dalla copia
            rel = f"{nome}/{d.name}"
            if d.is_file() and d.name not in sorgenti and _sha(d) == man.get(rel):
                if _try_unlink(d, "rimozione", pending):
                    man.pop(rel, None)

    for dst in sorted(p for p in DIR_FIRMA.iterdir() if p.is_dir() and p.name not in wanted):
        codice, _, label = dst.name.partition(" - ")
        proj = LAVORI / codice / "da mandare in firma" / label
        for f in sorted(p for p in dst.rglob("*") if p.is_file()):
            rel = f"{dst.name}/{f.relative_to(dst).as_posix()}"
            try:
                _rientra(f, rel, proj / f.relative_to(dst), man.get(rel))
                man.pop(rel, None)
            except OSError as e:
                print(f"  BLOCCATO {rel}: file in uso — riproverò al prossimo sync")
                pending.append({"azione": "rientro firma", "file": rel, "errore": str(e)})
        for sub in sorted((p for p in dst.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True) + [dst]:
            try:
                sub.rmdir()
            except OSError:
                pass                                # non vuota (file bloccato): al prossimo sync
        if not dst.exists():
            print(f"  RICOMPOSTA {dst.name} -> {proj.relative_to(LAVORI.parent)}")
            ricomposti += 1

    MANIFEST.write_text(json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return aggiornati, ricomposti


def _try_unlink(path: Path, azione: str, pending: list[dict]) -> bool:
    """Rimuove il file; se è aperto in un'altra applicazione non blocca il sync:
    registra l'operazione come pendente, verrà ritentata alla prossima esecuzione."""
    try:
        path.unlink()
        return True
    except OSError as e:
        print(f"  BLOCCATO {path.name}: file in uso — riproverò al prossimo sync")
        pending.append({"azione": azione, "file": path.name, "errore": str(e)})
        return False


def _generate_missing_emls() -> None:
    """Genera i .msg mancanti per i resoconti che hanno già il .docx."""
    import genera_mail_resoconto as gmr
    for md in sorted(LAVORI.glob("ADM*/*.md")):
        if " - 20" not in md.name or "inviati" in md.parts:
            continue
        if not collaudo_resoconto_pronto(md):
            continue
        if md.with_suffix(".docx").exists() and not md.with_suffix(".msg").exists():
            print(f"  Genero .msg: {md.name}...")
            try:
                gmr.genera_eml(md)
            except Exception as e:
                print(f"  ERRORE genera_eml {md.name}: {e}")


def sync() -> list[dict]:
    """Sincronizza la cartella. Ritorna le operazioni rinviate per file bloccati
    (lista vuota = tutto applicato). Idempotente: una riesecuzione a file chiusi
    completa ciò che è rimasto in sospeso."""
    for d in (DEST, DIR_BOZZE, DIR_DEFINITIVI, DIR_FIRMA):
        d.mkdir(exist_ok=True)
    pending: list[dict] = []

    _generate_missing_emls()

    wanted: dict[Path, Path] = {}  # destinazione -> sorgente
    for src in collect_bozze_files():
        wanted[DIR_BOZZE / src.name] = src
    for src in collect_convocazioni_files():
        wanted[DIR_BOZZE / src.name] = src
    for src in collect_definitivi_files():
        wanted[DIR_DEFINITIVI / src.name] = src

    # Rimuove i file non più pertinenti, ovunque si trovino nella cartella
    # (root del vecchio layout piatto inclusa)
    removed = 0
    for existing in sorted(DEST.rglob("*")):
        if DIR_FIRMA in existing.parents:
            continue                                # copie di lavoro: le gestisce sync_firma, mai cancellate qui
        if existing.is_file() and existing not in wanted:
            if _try_unlink(existing, "rimozione", pending):
                print(f"  RIMOSSO  {existing.relative_to(DEST)}")
                removed += 1

    # Aggiunge/aggiorna hardlink
    added = 0
    for dst, src in sorted(wanted.items()):
        if dst.exists():
            if os.stat(dst).st_ino == os.stat(src).st_ino:
                continue
            if not _try_unlink(dst, "aggiornamento", pending):
                continue
        try:
            os.link(src, dst)
            print(f"  AGGIUNTO {dst.relative_to(DEST)}")
            added += 1
        except OSError as e:
            print(f"  ERRORE   {dst.name}: {e}")
            pending.append({"azione": "aggiunta", "file": dst.name, "errore": str(e)})

    try:
        _, ricomposte = sync_firma(pending)
    except Exception as e:                          # mai bloccare il resto del sync per le copie di lavoro
        print(f"  ERRORE   Da mandare in firma: {e}")
        pending.append({"azione": "copie firma", "file": DIR_FIRMA.name, "errore": str(e)})
        ricomposte = 0

    total = sum(1 for f in DEST.rglob("*") if f.is_file() and f != MANIFEST)
    print(f"\nCartella: {DEST}")
    print(f"File presenti: {total}  (+{added} aggiunti, -{removed} rimossi"
          + (f", {ricomposte} lettere ricomposte nel rilascio" if ricomposte else "") + ")")
    if pending:
        print(f"ATTENZIONE: {len(pending)} operazioni rinviate per file in uso — "
              "chiudi Word/Outlook e rilancia il sync.")
    return pending


if __name__ == "__main__":
    sync()
