"""Aggiornamenti: versione installata, ultima release del repo pubblico, installazione dal pack (scripts/aggiornamenti.py
in sottoprocesso, poi "Riavvia backend"). Allineata alla web 83_ui_aggiornamenti.js (che aggiorna il solo leviathadm.html)."""
from __future__ import annotations
from nicegui import run, ui

import leviathadm
from leviathadm.ui import riavvio, state
from leviathadm.ui.esecuzione_ui import pulsante_azione
from leviathadm.ui.shell import shell
from leviathadm.vault import azioni as A
from leviathadm.vault.paths import VAULT_ROOT


def render_aggiornamenti() -> None:
    import aggiornamenti as AG
    with shell('Aggiornamenti'):
        corrente = leviathadm.__version__
        motivo = AG.motivo_non_aggiornabile(VAULT_ROOT)
        with ui.card().classes('w-full lv-card shadow-none'):
            ui.label(f'Versione installata: {corrente}').classes('font-bold text-slate-700')
            ui.label(f'Repo pubblico: github.com/{AG.REPO} (release "latest"). L\'aggiornamento sostituisce solo i file '
                     'dell\'app (codice, script, leviathadm.html, launcher, manuale, Template); il vault e il Python embedded '
                     'non vengono toccati; la versione precedente resta in .aggiornamenti/backup-<versione>/.').classes('text-xs text-slate-500')
            if motivo:
                ui.label(f'Aggiornamento dal pack non disponibile qui: {motivo}.').classes('text-sm text-amber-800')
            esito = ui.column().classes('w-full gap-2')

            async def controlla() -> None:
                esito.clear()
                with esito:
                    ui.spinner(size='sm')
                try:
                    r = await run.io_bound(AG.ultima_release)
                except Exception as e:  # noqa: BLE001 — rete, proxy, API GitHub
                    esito.clear()
                    with esito:
                        ui.label(f'Impossibile leggere l\'ultima release: {type(e).__name__}: {e}').classes('text-sm text-red-800')
                    return
                esito.clear()
                nuova = AG.piu_recente(r['versione'], corrente)
                with esito:
                    ui.label(f"Ultima release: {r['versione']} del {r['pubblicata']}" + (' — più recente di quella installata' if nuova else ' — sei aggiornato')) \
                        .classes('text-sm ' + ('text-green-800 font-bold' if nuova else 'text-slate-700'))
                    ui.link('Pagina della release su GitHub', r['pagina'], new_tab=True).classes('text-xs text-blue-900')
                    if r['note']:
                        ui.markdown(r['note']).classes('text-sm lv-markdown')
                    if nuova and not motivo and r['zip_url']:
                        ui.label(f"Scarica {AG.ZIP_COMPLETO} ({(r['zip_bytes'] or 0) // (1 << 20)} MB) e installa. Dopo, riavvia il backend.") \
                            .classes('text-xs text-slate-500')
                        with ui.row().classes('items-center gap-3'):
                            pulsante_azione(A.CATALOGO['aggiorna_app'], dopo=lambda exit_code, _log: dopo_install(exit_code))
                    elif nuova and not r['zip_url']:
                        ui.label(f"La release non ha l'asset {AG.ZIP_COMPLETO}: scaricala dalla pagina GitHub.").classes('text-sm text-amber-800')

            def dopo_install(exit_code: int) -> None:
                with esito:
                    if exit_code == 0:
                        ui.label('Aggiornamento installato: riavvia il backend per usare la nuova versione.').classes('text-sm text-green-800 font-bold')
                        riavvio.pulsante_riavvio(state.PORTA)
                    else:
                        ui.label('Aggiornamento non riuscito: vedi l\'output qui sopra. I file sono quelli di prima.').classes('text-sm text-red-800')

            ui.button('Controlla aggiornamenti', icon='system_update_alt', on_click=controlla).props('unelevated')
