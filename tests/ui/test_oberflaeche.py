"""Die wichtigsten Abläufe am Kiosk, im Browser bedient (siehe conftest.py)."""
import re

import pytest

expect = pytest.importorskip('playwright.sync_api').expect


def scannen(page, ae):
    """Wie der Barcode-Scanner: Ziffern in schneller Folge, dann Enter."""
    feld = page.locator('#ae_nummer')
    feld.press_sequentially(str(ae), delay=5)
    feld.press('Enter')


def startseite(page):
    page.goto('/')
    # Liste geladen (Karten oder der Hinweis "Kein Arbeitsschein gefunden").
    page.locator('#scheineListe .list-group-item').first.wait_for()


def test_scan_neue_ae_anlegen(page, lesen):
    startseite(page)
    scannen(page, 4711)
    dialog = page.locator('#ausgebenModal')
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text('AE 4711')
    page.tap('#confirmAusgeben')

    expect(page).to_have_url(re.compile(r'/eingabe\?ae_nummer=4711'))
    expect(page.locator('#aeNummerInput')).to_have_value('4711')
    page.fill('input[name=personen]', '3')
    page.tap('button[type=submit]')

    # Zurück auf der Startseite: Fenster mit der Mappe für den neuen Schein.
    # (Die Adresse /?neu=<id> räumt die Seite sofort auf, deshalb nicht darauf prüfen.)
    mappe = page.locator('#mappeModal')
    expect(mappe).to_be_visible()
    expect(mappe).to_contain_text('AE 4711')
    alle = lesen.scheine()
    assert [(s.ae_nummer, s.personen, s.status) for s in alle] == [('4711', 3, 'ausgegeben')]
    expect(mappe.locator('.mappe-number')).to_have_text(str(alle[0].fach))
    page.tap('#mappeOk')
    expect(page.locator('.ae-card[data-ae="4711"]')).to_be_visible()


def test_scan_unterbrechen_und_wieder_in_arbeit(page, schein_anlegen, lesen):
    sid = schein_anlegen(5555, fach=7)
    startseite(page)

    # Scan eines ausgegebenen Scheins: Fenster "Unterbrechung", Hauptknopf bestätigt.
    scannen(page, 5555)
    expect(page.locator('#statusModal')).to_be_visible()
    expect(page.locator('#statusTitle')).to_have_text('Unterbrechung')
    page.tap('#confirmStatus')
    mappe = page.locator('#mappeModal')
    expect(mappe).to_be_visible()
    expect(mappe.locator('.mappe-number')).to_have_text('7')
    assert lesen.schein(sid).status == 'zurueckgegeben'
    page.tap('#mappeOk')
    expect(mappe).to_be_hidden()

    # Scannen, Enter, Enter: zweites Enter bestätigt das Fenster.
    scannen(page, 5555)
    expect(page.locator('#statusTitle')).to_have_text('In Arbeit nehmen')
    page.keyboard.press('Enter')
    expect(mappe).to_be_visible()
    assert lesen.schein(sid).status == 'in arbeit'


def test_doppelter_scan_aendert_nichts_doppelt(page, schein_anlegen, lesen):
    sid = schein_anlegen(6000)
    startseite(page)
    scannen(page, 6000)
    knopf = page.locator('#confirmStatus')
    # Doppeltipp auf Bestätigen.
    knopf.dispatch_event('click')
    knopf.dispatch_event('click')
    expect(page.locator('#mappeModal')).to_be_visible()
    s = lesen.schein(sid)
    assert s.status == 'zurueckgegeben'


def test_eingezogener_schein_zeigt_hinweis(page, schein_anlegen):
    schein_anlegen(7000, status='eingezogen')
    startseite(page)
    scannen(page, 7000)
    dialog = page.locator('#eingezogenModal')
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text('eingezogen')
    expect(page.locator('#statusModal')).to_be_hidden()


def test_karte_antippen_klappt_knoepfe_auf(page, schein_anlegen):
    schein_anlegen(8100)
    startseite(page)
    karte = page.locator('.ae-card[data-ae="8100"]')
    knoepfe = karte.locator('.ae-actions')
    expect(knoepfe).to_be_hidden()
    karte.tap()
    expect(knoepfe).to_be_visible()
    karte.tap()
    expect(knoepfe).to_be_hidden()


def test_loeschen_und_rueckgaengig(page, schein_anlegen, lesen):
    schein_anlegen(9100)
    startseite(page)
    karte = page.locator('.ae-card[data-ae="9100"]')
    karte.tap()
    karte.locator('[data-action=delete]').tap()
    expect(page.locator('#deleteModal')).to_be_visible()
    page.tap('#confirmDelete')

    expect(karte).to_have_count(0)
    assert lesen.scheine() == []
    page.tap('#undoToastBtn')
    expect(page.locator('.ae-card[data-ae="9100"]')).to_be_visible()
    assert [s.ae_nummer for s in lesen.scheine()] == ['9100']


def test_papierkorb_wiederherstellen(page, schein_anlegen, lesen):
    sid = schein_anlegen(9200)
    assert page.request.delete(f'/delete/{sid}').ok
    page.goto('/papierkorb')
    zeile = page.locator('[data-papierkorb]')
    expect(zeile).to_contain_text('9200')
    zeile.locator('button').tap()
    expect(zeile).to_have_count(0)
    assert [s.ae_nummer for s in lesen.scheine()] == ['9200']


def test_reinigungsmodus_sperrt_touch_30_sekunden(page, schein_anlegen):
    schein_anlegen(9300)
    page.clock.install()
    startseite(page)
    page.tap('#cleanButton')
    overlay = page.locator('#cleanOverlay')
    expect(overlay).to_have_class(re.compile(r'\bshow\b'))

    # Tippen auf eine Karte geht ins Leere, solange gesperrt ist.
    karte = page.locator('.ae-card[data-ae="9300"]')
    box = karte.bounding_box()
    page.touchscreen.tap(box['x'] + 50, box['y'] + 20)
    expect(karte).not_to_have_class(re.compile(r'\bopen\b'))

    page.clock.run_for(31_000)
    expect(overlay).not_to_have_class(re.compile(r'\bshow\b'))
    karte.tap()
    expect(karte).to_have_class(re.compile(r'\bopen\b'))


def test_notfallknopf_zeigt_liste(page, schein_anlegen):
    schein_anlegen(9400, ort='Kesselhaus', personen=4)
    schein_anlegen(9401, ort='Block 3', personen=2)
    startseite(page)
    page.tap('#notfallButton')
    expect(page).to_have_url(re.compile(r'/notfall$'))
    expect(page.locator('#notfallSumme')).to_contain_text('Aktuell 6 Personen')
    expect(page.locator('.notfall-ort').first).to_contain_text('Block 3')


def test_startseite_nach_ort_gruppiert(page, schein_anlegen):
    schein_anlegen(1, ort='Block 10')
    schein_anlegen(2, ort='Block 2')
    schein_anlegen(3, ort='')
    startseite(page)
    orte = page.locator('.ort-kopf .ort-name').all_inner_texts()
    assert orte == ['Block 2', 'Block 10', 'Ohne Ort']


def test_kopfzeile_bleibt_einzeilig_hell_und_dunkel(page):
    startseite(page)
    hoehe = lambda: page.evaluate("document.querySelector('.top-navbar').offsetHeight")
    vorher = hoehe()
    page.tap('#themeToggle')
    page.wait_for_timeout(200)
    assert hoehe() == vorher <= 90
