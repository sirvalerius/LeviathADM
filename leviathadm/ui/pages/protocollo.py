"""Dialogo "Protocollata" di Da firmare: dati di protocollazione facoltativi (numero, data, registro) scritti nel
.pdf.txt accanto al PDF della lettera, nel frontmatter della scheda e in ## Allegati protocolli
(writers.protocolla_lettera + protocolli.formatta_pdf_txt); senza numero resta il solo flag (writers.segna_lettera).
Allineato alla web 82_ui_protocollo.js."""
from __future__ import annotations
from datetime import date

from nicegui import ui

from leviathadm.ui.pages.bozze import _esegui
from leviathadm.ui.widgets import campo_data, data_iso
from leviathadm.vault import writers


def dati_pdf_txt(it: dict) -> dict | None:
    import protocolli
    p = it.get('pdf_txt')
    if not p or not p.is_file():
        return None
    return protocolli.parse_pdf_txt(p.read_text(encoding='utf-8', errors='replace'))


def dialogo_protocollo(it: dict) -> ui.dialog:
    import protocolli
    dati = dati_pdf_txt(it) or {}
    with ui.dialog() as d, ui.card().classes('w-[560px] max-w-full'):
        ui.label(f"Protocollata — {it['codice']} · {it['label']}").classes('text-lg font-bold')
        ui.label('Dati facoltativi: con il numero vengono scritti nel file .pdf.txt accanto al PDF della lettera, nel '
                 'frontmatter della scheda e nella tabella Allegati protocolli. Estuario numero resta il solo flag.') \
            .classes('text-xs text-slate-500')
        if dati:
            ui.label(f"Precompilato da {it['pdf_txt'].name}").classes('text-xs text-slate-500')
        with ui.row().classes('w-full gap-3 flex-wrap'):
            numero = ui.input('Numero di protocollo', value=dati.get('numero', ''), placeholder='es. 1154').classes('w-40').props('dense outlined')
            data = campo_data('Data di protocollazione', dati.get('data') or date.today().isoformat(), classes='w-56')
        registro = ui.select(list(protocolli.REGISTRI), label='Registro (protocollo in uscita)',
                             value=dati.get('registro') or protocolli.REGISTRI[0], with_input=True,
                             new_value_mode='add-unique').classes('w-full').props('dense outlined')

        def protocolla() -> None:
            n = (numero.value or '').strip()
            if not n:
                _esegui(writers.segna_lettera, it['scheda'], it['field_base'], 'protocollata', it['mtime_ns'],
                        ricarica=[it['scheda']], ok='Lettera protocollata (solo flag: dati di protocollo non indicati).')
                d.close()
                return
            iso = data_iso(data.value or '')
            if not iso:
                ui.notify('Data di protocollazione non valida: usa AAAA-MM-GG o GG/MM/AAAA.', type='warning')
                return
            reg = (registro.value or '').strip()

            def fn():
                mt = writers.protocolla_lettera(it['scheda'], it['field_base'], n, iso, reg, 'U', it['documento'], it['mtime_ns'])
                writers.scrivi_testo(it['pdf_txt'], protocolli.formatta_pdf_txt(n, iso, reg, 'U'))
                return mt
            _esegui(fn, ricarica=[it['scheda']], ok=f"Lettera protocollata: n. {n} del {iso} registrato nella scheda {it['codice']}.")
            d.close()
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('Chiudi', on_click=d.close).props('flat')
            ui.button('Protocollata', icon='verified', on_click=protocolla).props('unelevated')
    return d
