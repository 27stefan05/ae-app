"""Schichtplan KW Ingolstadt: welche Schichtgruppe gerade Dienst hat."""

from datetime import datetime, timedelta


# Schichtplan KW Ingolstadt (Schichtplan_2026_-_A4.pdf): fester 28-Tage-Rhythmus,
# Tag 1 ist Montag, 12.01.2026. Je Tag die Schichten als (Beginn-Stunde, Gruppe).
# Mo-Sa: Frueh 06-14, Spaet 14-22, Nacht 22-06. Sonntag: 12 Stunden, 06-18 und 18-06.
# Gilt fuer den Kiosk offline und ohne Pflege, solange der Rhythmus gleich bleibt.
SCHICHT_ANKER = datetime(2026, 1, 12).date()
SCHICHT_GRUPPEN = {
    1: {'name': 'Schicht 1', 'farbe': 'Blau', 'hex': '#0476D9'},
    2: {'name': 'Schicht 2', 'farbe': 'Gelb', 'hex': '#FFC800'},
    3: {'name': 'Schicht 3', 'farbe': 'Rot', 'hex': '#E30613'},
    4: {'name': 'Schicht 4', 'farbe': 'Grün', 'hex': '#00A03C'},
}


def _woche(mo_di, mi_do, fr_sa, so):
    # Je Paar (Frueh, Spaet, Nacht), Sonntag (Tag, Nacht).
    werktag = lambda f, sp, n: [(6, f), (14, sp), (22, n)]
    return ([werktag(*mo_di)] * 2 + [werktag(*mi_do)] * 2 + [werktag(*fr_sa)] * 2
            + [[(6, so[0]), (18, so[1])]])


SCHICHT_RHYTHMUS = (
    _woche((2, 3, 4), (1, 2, 3), (4, 1, 2), (4, 2))
    + _woche((3, 4, 1), (2, 3, 4), (1, 2, 3), (1, 3))
    + _woche((4, 1, 2), (3, 4, 1), (2, 3, 4), (2, 4))
    + _woche((1, 2, 3), (4, 1, 2), (3, 4, 1), (3, 1))
)


def aktuelle_schicht(jetzt=None):
    """Welche Schichtgruppe gerade Dienst hat (Kiosk-Ortszeit)."""
    jetzt = jetzt or datetime.now()
    tag = jetzt.date()
    stunde = jetzt.hour
    if stunde < 6:
        # Vor 06:00 laeuft noch die Nachtschicht vom Vortag.
        tag -= timedelta(days=1)
        stunde += 24
    schichten = SCHICHT_RHYTHMUS[(tag - SCHICHT_ANKER).days % 28]
    gruppe = [g for beginn, g in schichten if beginn <= stunde][-1]
    return dict(SCHICHT_GRUPPEN[gruppe], gruppe=gruppe)
