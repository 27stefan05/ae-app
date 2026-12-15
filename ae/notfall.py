"""Notfallliste: alle ausgegebenen Scheine nach Ort."""

import re

from ae.models import Arbeitsschein


def ort_sortierschluessel(ort):
    # Natuerlich sortieren (Block 2 vor Block 10), "Ohne Ort" ganz hinten.
    if not ort:
        return (1, [])
    teile = re.split(r'(\d+)', ort.casefold())
    return (0, [(0, int(t), '') if t.isdigit() else (1, 0, t) for t in teile if t])


def notfall_daten():
    """Alle Scheine, die gerade draussen sind, nach Ort gruppiert.
    Fuer den Notfall: wer arbeitet wo, wie viele Personen, welche Telefonnummer."""
    aktive = Arbeitsschein.query.filter(Arbeitsschein.status.in_(('ausgegeben', 'in arbeit'))).all()
    orte = {}
    for s in aktive:
        orte.setdefault((s.ort or '').strip(), []).append(s)
    gruppen = []
    for ort in sorted(orte, key=ort_sortierschluessel):
        scheine = sorted(orte[ort], key=lambda s: (str(s.ae_nummer), s.vorgang))
        gruppen.append({
            'ort': ort or 'Ohne Ort',
            'scheine': scheine,
            'personen': sum(s.personen or 0 for s in scheine),
        })
    return {
        'gruppen': gruppen,
        'scheine': len(aktive),
        'personen': sum(g['personen'] for g in gruppen),
    }
