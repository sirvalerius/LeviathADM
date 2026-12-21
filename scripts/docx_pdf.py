"""
docx_pdf.py — converte un .docx in PDF con Word (COM), per prepara_firma.py e chiudi_approvazione.py.

Il piè di pagina dei template riporta il titolo con un campo STYLEREF "Titolo": il nome dello stile dipende dalla
lingua di Word ("Title" in inglese) e nel PDF usciva "Error! Use the Home tab to apply Titolo…" (dal 2.7.8 corretto
nella copia aperta in Word, il .docx non cambia). Istanza di Word propria: non chiude quella aperta dall'utente.
"""
from __future__ import annotations
import re
from pathlib import Path

_WD_STYLE_TITLE, _WD_FIELD_STYLEREF, _WD_PDF = -63, 10, 17
_STYLEREF_TITOLO = re.compile(r'(STYLEREF\s+)(?:"(?:Titolo|Title)"|(?:Titolo|Title)\b)')


def docx_in_pdf(src: Path, dst_pdf: Path) -> None:
    import win32com.client
    word = win32com.client.DispatchEx("Word.Application")
    try:
        doc = word.Documents.Open(str(Path(src).resolve()), ReadOnly=True)
        titolo = doc.Styles(_WD_STYLE_TITLE).NameLocal
        for sezione in doc.Sections:
            for parti in (sezione.Headers, sezione.Footers):
                for k in (1, 2, 3):      # principale, prima pagina, pagine pari
                    for campo in parti(k).Range.Fields:
                        if campo.Type == _WD_FIELD_STYLEREF:
                            campo.Code.Text = _STYLEREF_TITOLO.sub(lambda m: f'{m.group(1)}"{titolo}"', campo.Code.Text)
                            campo.Update()
        doc.SaveAs(str(Path(dst_pdf).resolve()), _WD_PDF)
        doc.Close(0)
    finally:
        word.Quit(0)
