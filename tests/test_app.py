import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Kein Scheduler in den Tests: er würde sonst Backups/PDFs der echten Daten schreiben.
os.environ.setdefault('AE_SCHEDULER', '0')

import app as app_module
from ae import backup as backup_modul, core, hilfen, migrationen, papierkorb as papierkorb_modul, version as version_modul


@pytest.fixture()
def client(tmp_path):
    # Nicht die Kiosk-Datenbank anfassen. Flask-SQLAlchemy merkt sich die Engine
    # beim ersten Zugriff, deshalb wird sie hier auf eine temporäre Datei umgebogen.
    db_file = tmp_path / "test.db"
    uri = "sqlite:///" + str(db_file)
    app_module.app.config["TESTING"] = True
    app_module.app.config["SQLALCHEMY_DATABASE_URI"] = uri
    with app_module.app.app_context():
        app_module.db.session.remove()
        engines = app_module.db._app_engines[app_module.app]
        old = engines.get(None)
        options = {"url": uri, "echo": False}
        app_module.db._apply_driver_defaults(options, app_module.app)
        engines[None] = app_module.db._make_engine(None, options, app_module.app)
        if old is not None:
            old.dispose()
        app_module.db.create_all()
    with app_module.app.test_client() as test_client:
        yield test_client
    with app_module.app.app_context():
        app_module.db.session.remove()
        app_module.db.drop_all()


@pytest.fixture()
def clean_backups():
    db_path = app_module.get_db_path()
    backup_dir = os.path.join(os.path.dirname(db_path), 'backups')

    def _clear():
        if os.path.isdir(backup_dir):
            for name in os.listdir(backup_dir):
                os.remove(os.path.join(backup_dir, name))

    _clear()
    yield backup_dir
    _clear()


def login(client):
    return client.post('/login', data={'password': 'test'}, follow_redirects=True)


def create_schein(client, ae_nummer, vorgang='10', **extra):
    payload = {'ae_nummer': ae_nummer, 'vorgang': vorgang, 'personen': '1'}
    payload.update(extra)
    return client.post('/eingabe', data=payload)


def statische_datei(client, html, name):
    """Inhalt einer von der Seite eingebundenen Datei aus static/ (mit ?v=...)."""
    import re
    m = re.search(r'/static/' + re.escape(name) + r'\?v=\d+', html)
    assert m, f'{name} nicht eingebunden'
    resp = client.get(m.group(0))
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_index_loads(client):
    body = client.get('/').get_data(as_text=True)
    assert 'id="mappeModal"' in body
    assert 'id="mappeOk"' in body
    assert 'aeShowMappeAfterClose' in body
    js = statische_datei(client, body, 'ae.js')
    assert 'aeReturnToStart' in js
    assert 'aeIdleMs = 10 * 60 * 1000' in js


def test_create_and_list_schein(client):
    resp = create_schein(client, '12345678', firma='TestFirma', ort='TestOrt', telefonnummer='0123', bemerkung='x')
    assert resp.status_code == 302
    data = client.get('/scheine').get_json()
    assert len(data) == 1
    assert data[0]['ae_nummer'] == '12345678'
    assert data[0]['firma'] == 'TestFirma'


def test_duplicate_ae_nummer_shows_error_not_crash(client):
    create_schein(client, '11112222')
    resp = create_schein(client, '11112222', bemerkung='anderer Schein')
    assert resp.status_code == 200
    assert 'existiert bereits' in resp.get_data(as_text=True)
    assert len(client.get('/scheine').get_json()) == 1


def test_eingabe_invalid_vorgang_shows_error_not_crash(client):
    resp = create_schein(client, '99999999', vorgang='abc')
    assert resp.status_code == 200
    assert 'Zahl' in resp.get_data(as_text=True)
    assert client.get('/scheine').get_json() == []


def test_eingabe_empty_ae_nummer_shows_error(client):
    resp = create_schein(client, '')
    assert resp.status_code == 200
    assert 'AE-Nummer' in resp.get_data(as_text=True)


def test_status_change_valid(client):
    create_schein(client, '55556666')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.put(f'/status/{schein_id}', json={'status': 'zurueckgegeben'})
    assert resp.status_code == 200
    assert client.get('/scheine').get_json()[0]['status'] == 'zurueckgegeben'


def test_status_change_missing_field_returns_400(client):
    create_schein(client, '77778888')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.put(f'/status/{schein_id}', json={})
    assert resp.status_code == 400


def test_status_change_invalid_value_returns_400(client):
    create_schein(client, '13131414')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.put(f'/status/{schein_id}', json={'status': 'kaputt'})
    assert resp.status_code == 400


def test_delete_schein(client):
    create_schein(client, '10101010')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.delete(f'/delete/{schein_id}')
    assert resp.status_code == 200
    assert client.get('/scheine').get_json() == []


def test_delete_missing_schein_returns_404(client):
    assert client.delete('/delete/9999').status_code == 404


def test_edit_updates_fields(client):
    create_schein(client, '30303030')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.post(f'/edit/{schein_id}', data={'personen': '3', 'vorgang': '10', 'firma': 'NeueFirma'})
    assert resp.status_code == 302
    data = client.get('/scheine').get_json()[0]
    assert data['personen'] == 3
    assert data['firma'] == 'NeueFirma'


def test_edit_invalid_vorgang_shows_error_not_crash(client):
    create_schein(client, '40404040')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.post(f'/edit/{schein_id}', data={'personen': '1', 'vorgang': 'abc'})
    assert resp.status_code == 200
    assert 'Zahl' in resp.get_data(as_text=True)


def test_eingabe_accepts_non_multiple_of_ten_vorgang(client):
    resp = create_schein(client, '50505050', vorgang='11')
    assert resp.status_code == 302
    assert client.get('/scheine').get_json()[0]['vorgang'] == 11


def test_edit_page_preselects_non_standard_vorgang(client):
    create_schein(client, '60606060', vorgang='11')
    schein_id = client.get('/scheine').get_json()[0]['id']
    body = client.get(f'/edit/{schein_id}').get_data(as_text=True)
    assert 'value="11"' in body


def test_edit_keeps_non_standard_vorgang_when_unchanged(client):
    create_schein(client, '70707070', vorgang='11')
    schein_id = client.get('/scheine').get_json()[0]['id']
    resp = client.post(f'/edit/{schein_id}', data={'personen': '1', 'vorgang': '11'})
    assert resp.status_code == 302
    assert client.get('/scheine').get_json()[0]['vorgang'] == 11


def test_einstellungen_requires_login(client):
    assert client.get('/einstellungen', follow_redirects=False).status_code == 302


def test_login_logout(client):
    assert login(client).status_code == 200
    assert client.get('/einstellungen').status_code == 200
    client.get('/logout')
    assert client.get('/einstellungen', follow_redirects=False).status_code == 302


def test_login_wrong_password(client):
    resp = client.post('/login', data={'password': 'falsch'})
    assert resp.status_code == 200
    assert 'Falsches Passwort' in resp.get_data(as_text=True)


def test_login_with_custom_password_hash(client, monkeypatch):
    from werkzeug.security import generate_password_hash
    monkeypatch.setattr(core, 'ADMIN_PASSWORD_HASH', generate_password_hash('geheim123'))

    resp = client.post('/login', data={'password': 'geheim123'})
    assert resp.status_code == 302

    resp = client.post('/login', data={'password': 'test'})
    assert resp.status_code == 200
    assert 'Falsches Passwort' in resp.get_data(as_text=True)


def test_ort_requires_login(client):
    assert client.post('/ort', json={'name': 'Testort'}).status_code == 401


def test_ort_crud(client):
    login(client)
    resp = client.post('/ort', json={'name': 'Teststadt'})
    assert resp.status_code == 200
    ort_id = resp.get_json()['id']

    assert client.put(f'/ort/{ort_id}', json={'name': 'Teststadt2'}).status_code == 200
    assert client.delete(f'/ort/{ort_id}').status_code == 200


def test_ort_add_empty_name_rejected(client):
    login(client)
    assert client.post('/ort', json={'name': '  '}).status_code == 400


def test_firma_crud(client):
    login(client)
    resp = client.post('/firma', json={'name': 'TestFirma'})
    assert resp.status_code == 200
    firma_id = resp.get_json()['id']

    assert client.put(f'/firma/{firma_id}', json={'name': 'TestFirma2'}).status_code == 200
    assert client.delete(f'/firma/{firma_id}').status_code == 200


def test_backup_now_requires_login(client):
    assert client.post('/backup_now').status_code == 401


def test_backup_creates_local_file(client, clean_backups):
    login(client)
    resp = client.post('/backup_now')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['external'] is False
    assert data['external_error'] is None

    backups = [f for f in os.listdir(clean_backups) if f.startswith('scheine_')]
    assert len(backups) == 1


def test_backup_copies_to_external_dir_when_set(client, monkeypatch, tmp_path, clean_backups):
    external_dir = tmp_path / "external_ssd"
    external_dir.mkdir()
    monkeypatch.setattr(core, 'BACKUP_DIR', str(external_dir))

    login(client)
    resp = client.post('/backup_now')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['external'] is True

    backups = [f for f in os.listdir(external_dir) if f.startswith('scheine_')]
    assert len(backups) == 1


def test_backup_skips_external_gracefully_when_dir_missing(client, monkeypatch, clean_backups):
    monkeypatch.setattr(core, 'BACKUP_DIR', '/pfad/der/nicht/existiert')

    login(client)
    resp = client.post('/backup_now')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['external'] is False
    assert data['external_error'] is not None


def test_cleanup_old_backups_removes_expired_files(tmp_path):
    keep = app_module.KEEP_NEWEST_FILES
    old_time = (app_module.datetime.now() - app_module.timedelta(days=100)).timestamp()
    old_files = []
    for i in range(3):
        old_file = tmp_path / f"scheine_2000-01-0{i + 1}_000000.db"
        old_file.write_text("alt")
        os.utime(old_file, (old_time, old_time))
        old_files.append(old_file)
    for i in range(keep):
        (tmp_path / f"scheine_2099-01-01_{i:06d}.db").write_text("neu")

    app_module.cleanup_old_backups(str(tmp_path))

    assert not any(f.exists() for f in old_files)
    assert len(list(tmp_path.iterdir())) == keep


def test_database_under_test_is_temporary(client):
    assert os.path.basename(app_module.get_db_path()) == "test.db"


def test_eingabe_keeps_values_when_duplicate(client):
    create_schein(client, "11112222", firma="BestehendeFirma")
    resp = client.post("/eingabe", data={
        "ae_nummer": "11112222",
        "vorgang": "10",
        "personen": "4",
        "telefonnummer": "0999",
        "bemerkung": "bitte halten",
        "firma": "BestehendeFirma",
        "ort": "Werk",
    })
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "existiert bereits" in body
    assert "11112222" in body
    assert 'value="0999"' in body
    assert "bitte halten" in body


def test_edit_invalid_vorgang_keeps_typed_values(client):
    create_schein(client, "40404040", telefonnummer="111")
    schein_id = client.get("/scheine").get_json()[0]["id"]
    resp = client.post(f"/edit/{schein_id}", data={
        "personen": "2",
        "vorgang": "abc",
        "telefonnummer": "555",
        "bemerkung": "halt",
    })
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "Zahl" in body
    assert 'value="555"' in body
    assert "halt" in body


def test_edit_preselect_keeps_draft_fields(client):
    create_schein(client, "80808080")
    schein_id = client.get("/scheine").get_json()[0]["id"]
    resp = client.get(
        f"/edit/{schein_id}?firma=NeueFirma&personen=6&telefonnummer=444&bemerkung=notiz&vorgang=11"
    )
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "NeueFirma" in body
    assert 'value="6"' in body
    assert 'value="444"' in body
    assert "notiz" in body
    assert 'value="11"' in body


def test_generate_pdf_without_request_and_with_umlauts(client):
    create_schein(client, "12121212", firma="Müller GmbH", bemerkung="Größe ok")
    filename = app_module.generate_pdf()
    path = os.path.join(app_module.app.static_folder, filename)
    try:
        assert filename.startswith("uebersicht_")
        with open(path, "rb") as handle:
            assert handle.read(5) == b"%PDF-"
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_settings_session_times_out(client, monkeypatch):
    login(client)
    monkeypatch.setattr(hilfen, "SESSION_TIMEOUT_SECONDS", -1)
    resp = client.get("/einstellungen", follow_redirects=False)
    assert resp.status_code == 302
    assert "timeout=1" in resp.headers["Location"]
    assert client.post("/ort", json={"name": "Spaeter"}).status_code == 401


def test_login_page_explains_timeout(client):
    body = client.get("/login?timeout=1").get_data(as_text=True)
    assert "Sitzung abgelaufen" in body


def test_site_coordinates_are_the_default(client):
    body = client.get("/").get_data(as_text=True)
    assert "48.76071585556061" in body
    assert "11.502540053417018" in body


def test_dark_mode_toggle_is_on_every_page(client):
    body = client.get("/").get_data(as_text=True)
    assert 'id="themeToggle"' in body
    assert "ae-theme-override" in statische_datei(client, body, 'ae-theme.js')
    assert "automatisch" in body


def test_theme_nutzt_festen_standort(client):
    body = client.get("/").get_data(as_text=True)
    assert "lat: 48.76071585556061," in body
    assert "lon: 11.502540053417018," in body
    theme = statische_datei(client, body, 'ae-theme.js')
    assert "var LAT = window.aeConfig.lat;" in theme
    login(client)
    assert 'name="theme_lat"' not in client.get("/einstellungen").get_data(as_text=True)


def test_edit_keeps_renamed_firma_and_ort(client):
    client.post('/eingabe', data={'ae_nummer': '4711', 'vorgang': '10', 'personen': '2',
                                  'firma': 'Alt GmbH', 'ort': 'Halle 1'})
    with app_module.app.app_context():
        schein_id = app_module.Arbeitsschein.query.first().id
        firma_id = app_module.Firma.query.filter_by(name='Alt GmbH').first().id
        ort_id = app_module.Ort.query.filter_by(name='Halle 1').first().id

    login(client)
    client.put(f'/firma/{firma_id}', json={'name': 'Neu GmbH'})
    client.delete(f'/ort/{ort_id}')

    html = client.get(f'/edit/{schein_id}').get_data(as_text=True)
    assert 'name="firma" id="firmaValue" value="Alt GmbH"' in html
    assert 'name="ort" id="ortValue" value="Halle 1"' in html


def test_einstellungen_saves_limits_without_existing_rows(client):
    login(client)
    with app_module.app.app_context():
        app_module.Setting.query.delete()
        app_module.db.session.commit()
    client.post('/einstellungen', data={'max_mappen': '50'})
    client.post('/einstellungen', data={'max_vorgaenge': '90'})
    with app_module.app.app_context():
        assert app_module.Setting.query.filter_by(key='max_mappen').first().value == '50'
        assert app_module.get_max_vorgaenge() == 90


def test_eingabe_meldet_volle_mappen(client):
    with app_module.app.app_context():
        app_module.db.session.add(app_module.Setting(key='max_mappen', value='2'))
        app_module.db.session.commit()
    for ae in ('1001', '1002'):
        client.post('/eingabe', data={'ae_nummer': ae, 'vorgang': '10', 'personen': '1'})

    assert 'Alle 2 Mappen sind belegt' in client.get('/eingabe').get_data(as_text=True)

    resp = client.post('/eingabe', data={'ae_nummer': '1003', 'vorgang': '10', 'personen': '1', 'fach': '3'})
    assert 'Alle 2 Mappen sind belegt' in resp.get_data(as_text=True)
    with app_module.app.app_context():
        assert app_module.Arbeitsschein.query.count() == 2


def test_eingabe_redirects_with_new_id(client):
    resp = create_schein(client, '5555')
    schein_id = client.get('/scheine').get_json()[0]['id']
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith(f'/?neu={schein_id}')


def test_restore_after_delete(client):
    create_schein(client, '6001', firma='Alt GmbH', bemerkung='bitte zurück')
    before = client.get('/scheine').get_json()[0]
    token = client.delete(f"/delete/{before['id']}").get_json()['undo']
    assert client.get('/scheine').get_json() == []

    assert client.post(f"/restore/{token}").status_code == 200
    after = client.get('/scheine').get_json()[0]
    assert {k: v for k, v in after.items() if k != 'id'} == {k: v for k, v in before.items() if k != 'id'}
    # Zweimal wiederherstellen geht nicht.
    assert client.post(f"/restore/{token}").status_code == 410


def test_restore_fails_when_mappe_taken(client):
    create_schein(client, '6002')
    schein_id = client.get('/scheine').get_json()[0]['id']
    token = client.delete(f'/delete/{schein_id}').get_json()['undo']
    create_schein(client, '6003')  # bekommt dieselbe, jetzt freie Mappe
    resp = client.post(f'/restore/{token}')
    assert resp.status_code == 409
    assert 'Mappe 1' in resp.get_json()['error']


def test_restore_expires(client, monkeypatch):
    create_schein(client, '6004')
    schein_id = client.get('/scheine').get_json()[0]['id']
    token = client.delete(f'/delete/{schein_id}').get_json()['undo']
    monkeypatch.setattr(papierkorb_modul, 'UNDO_SECONDS', -1)
    assert client.post(f'/restore/{token}').status_code == 410


def test_generate_pdf_copies_to_backup_dir(client, tmp_path, monkeypatch):
    monkeypatch.setattr(core, 'BACKUP_DIR', str(tmp_path))
    filename = app_module.generate_pdf()
    try:
        with open(tmp_path / filename, 'rb') as handle:
            assert handle.read(5) == b'%PDF-'
    finally:
        path = os.path.join(app_module.app.static_folder, filename)
        if os.path.exists(path):
            os.remove(path)


def test_generate_pdf_ignores_missing_backup_dir(client, tmp_path, monkeypatch):
    monkeypatch.setattr(core, 'BACKUP_DIR', str(tmp_path / 'fehlt'))
    filename = app_module.generate_pdf()
    path = os.path.join(app_module.app.static_folder, filename)
    try:
        assert os.path.exists(path)
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_weiterer_vorgang_kommt_in_dieselbe_mappe(client):
    create_schein(client, '7001')              # Mappe 1
    create_schein(client, '7002')              # Mappe 2
    # Formular schickt die freie Mappe mit, der Server nimmt trotzdem die der AE.
    create_schein(client, '7001', vorgang='20', fach='3')
    by_key = {(s['ae_nummer'], s['vorgang']): s['fach'] for s in client.get('/scheine').get_json()}
    assert by_key[('7001', 10)] == 1
    assert by_key[('7001', 20)] == 1
    assert by_key[('7002', 10)] == 2


def test_eingabe_schlaegt_mappe_und_vorgang_der_ae_vor(client):
    create_schein(client, '7101')
    create_schein(client, '7102')
    create_schein(client, '7101', vorgang='20')
    html = client.get('/eingabe?ae_nummer=7101').get_data(as_text=True)
    assert 'value="1" data-free-fach="3"' in html
    assert '<option value="30" selected>' in html
    # Neue AE: freie Mappe, Vorgang 10
    html = client.get('/eingabe?ae_nummer=7199').get_data(as_text=True)
    assert 'value="3" data-free-fach="3"' in html
    assert '<option value="10" selected>' in html


def test_weiterer_vorgang_geht_auch_wenn_mappen_voll(client):
    with app_module.app.app_context():
        app_module.db.session.add(app_module.Setting(key='max_mappen', value='1'))
        app_module.db.session.commit()
    create_schein(client, '7201')
    resp = create_schein(client, '7201', vorgang='20')
    assert resp.status_code == 302
    assert len(client.get('/scheine').get_json()) == 2


def test_restore_kommt_zurueck_in_mappe_der_ae(client):
    create_schein(client, '7301')
    create_schein(client, '7301', vorgang='20')
    schein = [s for s in client.get('/scheine').get_json() if s['vorgang'] == 20][0]
    token = client.delete(f"/delete/{schein['id']}").get_json()['undo']
    assert client.post(f"/restore/{token}").status_code == 200
    assert all(s['fach'] == 1 for s in client.get('/scheine').get_json())


def test_mappe_bleibt_belegt_solange_ein_vorgang_da_ist(client):
    create_schein(client, '7401')                  # Vorgang 10, Mappe 1
    create_schein(client, '7401', vorgang='20')    # Vorgang 20, Mappe 1
    vorgang_10 = [s for s in client.get('/scheine').get_json() if s['vorgang'] == 10][0]
    client.delete(f"/delete/{vorgang_10['id']}")

    # Mappe 1 ist nicht frei: eine neue AE bekommt Mappe 2 ...
    create_schein(client, '7402')
    by_key = {(s['ae_nummer'], s['vorgang']): s['fach'] for s in client.get('/scheine').get_json()}
    assert by_key == {('7401', 20): 1, ('7402', 10): 2}

    # ... und ein neuer Vorgang von 7401 kommt wieder in Mappe 1.
    create_schein(client, '7401', vorgang='30')
    fach = [s['fach'] for s in client.get('/scheine').get_json() if s['vorgang'] == 30][0]
    assert fach == 1


def test_eingabe_picker_liefert_firmen_und_uebernimmt_neue(client):
    login(client)
    client.post('/firma', json={'name': "Bau & Söhne 'GmbH'"})
    client.post('/firma', json={'name': 'Elektro Huber'})
    html = client.get('/eingabe').get_data(as_text=True)
    # Liste steht als JSON im Feld, Sonderzeichen sicher escaped
    assert 'data-picker="firmaValue"' in html
    assert 'Elektro Huber' in html
    assert r'"Bau \u0026 S\u00f6hne \u0027GmbH\u0027"' in html

    # Im Fenster neu eingegebener Name kommt als normaler Formularwert an
    create_schein(client, '9001', firma='Ganz Neu AG', ort='Neue Halle')
    schein = client.get('/scheine').get_json()[0]
    assert (schein['firma'], schein['ort']) == ('Ganz Neu AG', 'Neue Halle')
    html = client.get('/einstellungen').get_data(as_text=True)
    assert 'Ganz Neu AG' in html and 'Neue Halle' in html


# ----- Fehler aus der Code-Prüfung -----

def test_mappe_bestimmt_der_server_nicht_das_formular(client):
    create_schein(client, '22222222')
    # Veraltetes Formular schickt die schon belegte Mappe 1 mit.
    create_schein(client, '33333333', fach='1')
    create_schein(client, '44444444', fach='99999')
    faecher = sorted((s['ae_nummer'], s['fach']) for s in client.get('/scheine').get_json())
    assert faecher == [('22222222', 1), ('33333333', 2), ('44444444', 3)]


def test_doppelt_abgeschickt_zeigt_den_schein_statt_fehler(client):
    create_schein(client, '55555555', bemerkung='x')
    resp = create_schein(client, '55555555', bemerkung='x')
    schein_id = client.get('/scheine').get_json()[0]['id']
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith(f'/?neu={schein_id}')
    assert len(client.get('/scheine').get_json()) == 1


def test_edit_auf_vorhandenen_vorgang_zeigt_meldung(client):
    create_schein(client, '11111111')
    create_schein(client, '11111111', vorgang='20')
    s20 = [s for s in client.get('/scheine').get_json() if s['vorgang'] == 20][0]
    resp = client.post(f"/edit/{s20['id']}", data={'vorgang': '10', 'personen': '1', 'firma': 'X'})
    assert resp.status_code == 200
    assert 'existiert bereits' in resp.get_data(as_text=True)
    assert sorted(s['vorgang'] for s in client.get('/scheine').get_json()) == [10, 20]


def test_ae_nummer_nur_ziffern_leerzeichen_werden_entfernt(client):
    assert 'nur aus Ziffern' in create_schein(client, 'AB12').get_data(as_text=True)
    assert 'nur aus Ziffern' in create_schein(client, '123456789').get_data(as_text=True)
    create_schein(client, ' 1234 5678 ')
    assert client.get('/scheine').get_json()[0]['ae_nummer'] == '12345678'


def test_zu_grosse_zahlen_und_lange_texte_geben_meldung(client):
    body = create_schein(client, '1', vorgang='99999999999999999999').get_data(as_text=True)
    assert 'höchstens' in body
    body = create_schein(client, '1', personen='99999999999999999999').get_data(as_text=True)
    assert 'höchstens' in body
    body = create_schein(client, '1', bemerkung='x' * 501).get_data(as_text=True)
    assert 'Bemerkung darf höchstens 500' in body
    assert client.get('/scheine').get_json() == []


def test_firma_und_ort_werden_getrimmt(client):
    create_schein(client, '1', firma='  ACME ', ort=' Halle 1')
    schein = client.get('/scheine').get_json()[0]
    assert (schein['firma'], schein['ort']) == ('ACME', 'Halle 1')
    with app_module.app.app_context():
        assert [f.name for f in app_module.Firma.query.all()] == ['ACME']


def test_kaputte_einstellung_bricht_seiten_nicht(client):
    with app_module.app.app_context():
        app_module.db.session.add(app_module.Setting(key='max_vorgaenge', value='abc'))
        app_module.db.session.add(app_module.Setting(key='max_mappen', value='999999'))
        app_module.db.session.commit()
        assert app_module.get_max_vorgaenge() == 200
        assert app_module.get_max_mappen() == app_module.MAX_MAPPEN_LIMIT
    assert client.get('/eingabe').status_code == 200
    login(client)
    assert client.get('/einstellungen').status_code == 200
    assert 'höchstens' in client.post('/einstellungen', data={'max_vorgaenge': '2000000'}).get_data(as_text=True)


def test_rueckgaengig_nutzt_token_nicht_wiederverwendete_id(client):
    create_schein(client, '7001')
    first = client.get('/scheine').get_json()[0]
    token = client.delete(f"/delete/{first['id']}").get_json()['undo']
    create_schein(client, '7002')  # bekommt bei SQLite dieselbe ID
    second = client.get('/scheine').get_json()[0]
    client.delete(f"/delete/{second['id']}")
    assert client.post(f'/restore/{token}').status_code == 200
    assert [s['ae_nummer'] for s in client.get('/scheine').get_json()] == ['7001']


def test_rueckgaengig_bleibt_nach_fehler_moeglich(client):
    create_schein(client, '7101')
    schein_id = client.get('/scheine').get_json()[0]['id']
    token = client.delete(f'/delete/{schein_id}').get_json()['undo']
    create_schein(client, '7101')  # derselbe Vorgang neu angelegt
    assert client.post(f'/restore/{token}').status_code == 409
    other = client.get('/scheine').get_json()[0]
    client.delete(f"/delete/{other['id']}")
    assert client.post(f'/restore/{token}').status_code == 200


def test_aufraeumen_behaelt_immer_die_neuesten(tmp_path, monkeypatch):
    # Uhr steht 10 Jahre in der Zukunft: alle Dateien wirken uralt.
    for i in range(40):
        (tmp_path / f'scheine_2026-01-01_{i:06d}.db').write_text('x')
    future = app_module.datetime.now() + app_module.timedelta(days=3650)

    class FakeDatetime(app_module.datetime):
        @classmethod
        def now(cls, tz=None):
            return future
    monkeypatch.setattr(backup_modul, 'datetime', FakeDatetime)
    app_module.cleanup_old_backups(str(tmp_path))
    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert len(remaining) == app_module.KEEP_NEWEST_FILES
    assert remaining[-1] == 'scheine_2026-01-01_000039.db'


def test_pdf_mit_sehr_langer_alter_bemerkung(client):
    create_schein(client, '1')
    with app_module.app.app_context():
        schein = app_module.Arbeitsschein.query.first()
        schein.bemerkung = 'sehr lang ' * 1000  # Altbestand, vor der Längenprüfung gespeichert
        app_module.db.session.commit()
    filename = app_module.generate_pdf()
    path = os.path.join(app_module.app.static_folder, filename)
    try:
        assert os.path.getsize(path) > 0
        assert not os.path.exists(path + '.tmp')
    finally:
        os.remove(path)


def test_backup_wird_nachgeholt_wenn_zu_alt(client, clean_backups):
    app_module.backup_if_overdue()
    assert len(os.listdir(clean_backups)) == 1
    app_module.backup_if_overdue()  # frisch: kein zweites
    assert len(os.listdir(clean_backups)) == 1


def test_wieder_in_arbeit_loescht_rueckgabedatum(client):
    create_schein(client, '8001')
    schein_id = client.get('/scheine').get_json()[0]['id']
    client.put(f'/status/{schein_id}', json={'status': 'zurueckgegeben'})
    with app_module.app.app_context():
        assert app_module.db.session.get(app_module.Arbeitsschein, schein_id).rueckgabedatum is not None
    client.put(f'/status/{schein_id}', json={'status': 'in arbeit'})
    with app_module.app.app_context():
        assert app_module.db.session.get(app_module.Arbeitsschein, schein_id).rueckgabedatum is None


def test_adresszeile_legt_keine_firma_mehr_an(client):
    client.get('/eingabe?preselect_firma=Ueber%20URL&preselect_ort=Ueber%20URL')
    with app_module.app.app_context():
        assert app_module.Firma.query.count() == 0
        assert app_module.Ort.query.count() == 0


# ===================== PAPIERKORB =====================

def papierkorb_ids():
    with app_module.app.app_context():
        return [e.id for e in app_module.Papierkorb.query.all()]


def test_geloeschter_schein_liegt_im_papierkorb(client):
    create_schein(client, '7001', firma='Alt GmbH')
    schein = client.get('/scheine').get_json()[0]
    client.delete(f"/delete/{schein['id']}")
    # Liste auf eigener Seite, ohne Anmeldung.
    html = client.get('/papierkorb').get_data(as_text=True)
    assert 'AE 7001' in html and 'Alt GmbH' in html
    # Knopf mit Anzahl auf Anmeldeseite und in den Einstellungen.
    assert 'href="/papierkorb"' in client.get('/login').get_data(as_text=True)
    login(client)
    html = client.get('/einstellungen').get_data(as_text=True)
    assert 'href="/papierkorb"' in html and 'AE 7001' not in html


def test_papierkorb_wiederherstellen_nach_ablauf_von_rueckgaengig(client, monkeypatch):
    create_schein(client, '7002', firma='Alt GmbH', bemerkung='bitte zurück')
    before = client.get('/scheine').get_json()[0]
    token = client.delete(f"/delete/{before['id']}").get_json()['undo']
    monkeypatch.setattr(papierkorb_modul, 'UNDO_SECONDS', -1)
    assert client.post(f'/restore/{token}').status_code == 410

    eintrag = papierkorb_ids()[0]
    # Ohne Anmeldung, wie die Seite /papierkorb.
    resp = client.post(f'/papierkorb/{eintrag}/wiederherstellen')
    assert resp.status_code == 200
    assert resp.get_json()['hinweis'] is None
    after = client.get('/scheine').get_json()[0]
    assert {k: v for k, v in after.items() if k != 'id'} == {k: v for k, v in before.items() if k != 'id'}
    assert papierkorb_ids() == []
    assert client.post(f'/papierkorb/{eintrag}/wiederherstellen').status_code == 404


def test_papierkorb_nimmt_freie_mappe_wenn_alte_belegt(client):
    create_schein(client, '7003')
    schein_id = client.get('/scheine').get_json()[0]['id']
    client.delete(f'/delete/{schein_id}')
    create_schein(client, '7004')  # bekommt Mappe 1
    login(client)
    resp = client.post(f'/papierkorb/{papierkorb_ids()[0]}/wiederherstellen')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['fach'] == 2
    assert 'Mappe 1' in data['hinweis']


def test_papierkorb_vorgang_existiert_wieder(client):
    create_schein(client, '7005')
    schein_id = client.get('/scheine').get_json()[0]['id']
    client.delete(f'/delete/{schein_id}')
    create_schein(client, '7005')
    login(client)
    resp = client.post(f'/papierkorb/{papierkorb_ids()[0]}/wiederherstellen')
    assert resp.status_code == 409
    assert len(papierkorb_ids()) == 1


def test_papierkorb_vergisst_nach_30_tagen(client):
    create_schein(client, '7006')
    schein_id = client.get('/scheine').get_json()[0]['id']
    client.delete(f'/delete/{schein_id}')
    with app_module.app.app_context():
        eintrag = app_module.Papierkorb.query.first()
        eintrag.geloescht_am = app_module.utc_jetzt() - app_module.timedelta(days=31)
        app_module.db.session.commit()
        app_module.papierkorb_aufraeumen()
    assert papierkorb_ids() == []


# ===================== DAUER, UHR, BACKUP-STATUS =====================

def test_scheine_liefert_ausgabedatum_mit_zeitzone(client):
    create_schein(client, '8001')
    s = client.get('/scheine').get_json()[0]
    assert s['ausgabedatum'].endswith('+00:00')
    assert s['rueckgabedatum'] is None


def test_dauer_einstellungen_speichern(client):
    login(client)
    html = client.get('/einstellungen').get_data(as_text=True)
    assert 'name="dauer_gelb_ab" class="form-control" value="6"' in html
    assert 'name="dauer_orange_ab" class="form-control" value="10"' in html
    assert 'name="dauer_rot_ab" class="form-control" value="24"' in html
    client.post('/einstellungen', data={'anzeige_form': '1', 'dauer_gelb_ab': '4', 'dauer_orange_ab': '0', 'dauer_rot_ab': '12'})
    with app_module.app.app_context():
        assert app_module.get_dauer_anzeigen() is False   # Haken nicht gesetzt = aus
        assert app_module.get_dauer_stufen() == {'gelb': 4, 'orange': 0, 'rot': 12}
    client.post('/einstellungen', data={'anzeige_form': '1', 'dauer_anzeigen': '1',
                                        'dauer_gelb_ab': '6', 'dauer_orange_ab': '10', 'dauer_rot_ab': '24'})
    with app_module.app.app_context():
        assert app_module.get_dauer_anzeigen() is True
    assert 'höchstens' in client.post('/einstellungen', data={'anzeige_form': '1', 'dauer_rot_ab': '99999'}).get_data(as_text=True)


def test_dauer_config_auf_der_startseite(client):
    html = client.get('/').get_data(as_text=True)
    assert 'dauer: {"an": true, "gelb": 6, "orange": 10, "rot": 24}' in html
    assert 'window.aeDauer = window.aeConfig.dauer;' in statische_datei(client, html, 'ae.js')


def test_uhr_warnung_wenn_uhr_zurueckspringt(client):
    create_schein(client, '8002')
    assert 'Uhrzeit prüfen' not in client.get('/').get_data(as_text=True)
    with app_module.app.app_context():
        s = app_module.Arbeitsschein.query.first()
        s.ausgabedatum = app_module.utc_jetzt() + app_module.timedelta(days=2)
        app_module.db.session.commit()
    assert 'Uhrzeit prüfen' in client.get('/').get_data(as_text=True)


def test_backup_status_in_einstellungen(client, clean_backups, monkeypatch, tmp_path):
    monkeypatch.setattr(core, 'BACKUP_DIR', str(tmp_path / 'fehlt'))
    login(client)
    html = client.get('/einstellungen').get_data(as_text=True)
    assert 'Backup-SSD ist nicht erreichbar' in html
    ssd = tmp_path / 'ssd'
    ssd.mkdir()
    monkeypatch.setattr(core, 'BACKUP_DIR', str(ssd))
    with app_module.app.app_context():
        app_module.backup_database()
        status = app_module.backup_status()
    assert status['lokal'] and status['extern']
    assert not [w for w in status['warnungen'] if 'Backup' in w]


def test_seit_beginnt_bei_in_arbeit_neu(client):
    create_schein(client, '8101')
    s = client.get('/scheine').get_json()[0]
    assert s['seit'] is not None
    with app_module.app.app_context():
        schein = app_module.db.session.get(app_module.Arbeitsschein, s['id'])
        alt = app_module.utc_jetzt() - app_module.timedelta(hours=20)
        schein.ausgabedatum = alt
        schein.in_arbeit_seit = alt
        app_module.db.session.commit()
    assert client.get('/scheine').get_json()[0]['seit'].startswith(alt.isoformat()[:13])
    # Unterbrechung: seit = Zeitpunkt der Unterbrechung
    client.put(f"/status/{s['id']}", json={'status': 'zurueckgegeben'})
    unterbrochen = client.get('/scheine').get_json()[0]
    assert unterbrochen['seit'] == unterbrochen['rueckgabedatum']
    # Wieder in Arbeit: seit beginnt neu, Ausgabedatum bleibt
    client.put(f"/status/{s['id']}", json={'status': 'in arbeit'})
    wieder = client.get('/scheine').get_json()[0]
    assert wieder['ausgabedatum'].startswith(alt.isoformat()[:13])
    neu = app_module.datetime.fromisoformat(wieder['seit']).replace(tzinfo=None)
    assert app_module.utc_jetzt() - neu < app_module.timedelta(minutes=1)


def test_spalte_wird_in_alter_datenbank_nachgeruestet(client):
    with app_module.app.app_context():
        app_module.db.session.execute(app_module.text('ALTER TABLE arbeitsschein DROP COLUMN in_arbeit_seit'))
        app_module.db.session.commit()
        app_module.spalten_nachruesten()
        spalten = {r[1] for r in app_module.db.session.execute(app_module.text('PRAGMA table_info(arbeitsschein)'))}
    assert 'in_arbeit_seit' in spalten


def test_eingezogen_behaelt_mappe_und_kommt_wieder_in_arbeit(client):
    create_schein(client, '8201')
    s = client.get('/scheine').get_json()[0]
    assert client.put(f"/status/{s['id']}", json={'status': 'eingezogen'}).status_code == 200
    eingezogen = client.get('/scheine').get_json()[0]
    assert eingezogen['status'] == 'eingezogen'
    assert eingezogen['fach'] == s['fach']
    assert eingezogen['seit'] == eingezogen['rueckgabedatum']
    # Mappe bleibt reserviert: ein neuer Schein bekommt eine andere.
    create_schein(client, '8202')
    neu = [x for x in client.get('/scheine').get_json() if x['ae_nummer'] == '8202'][0]
    assert neu['fach'] != s['fach']
    # Ein weiterer Vorgang derselben AE kommt in dieselbe Mappe.
    create_schein(client, '8201', vorgang='20')
    v20 = [x for x in client.get('/scheine').get_json() if x['ae_nummer'] == '8201' and x['vorgang'] == 20][0]
    assert v20['fach'] == s['fach']
    # Zurück in Arbeit.
    assert client.put(f"/status/{s['id']}", json={'status': 'in arbeit'}).status_code == 200
    wieder = [x for x in client.get('/scheine').get_json() if x['id'] == s['id']][0]
    assert wieder['status'] == 'in arbeit' and wieder['rueckgabedatum'] is None


def test_bearbeiten_haken_eingezogen(client):
    create_schein(client, '8301', firma='Alt GmbH')
    s = client.get('/scheine').get_json()[0]
    form = {'personen': '1', 'vorgang': '10', 'firma': 'Alt GmbH', 'eingezogen_form': '1'}
    assert 'Schein ist eingezogen' in client.get(f"/edit/{s['id']}").get_data(as_text=True)

    resp = client.post(f"/edit/{s['id']}", data=dict(form, eingezogen='1'))
    assert resp.status_code == 302 and resp.headers['Location'].endswith(f"/?eingezogen={s['id']}")
    x = client.get('/scheine').get_json()[0]
    assert x['status'] == 'eingezogen' and x['fach'] == s['fach']
    assert 'checked' in client.get(f"/edit/{s['id']}").get_data(as_text=True).split('id="eingezogen"')[1][:80]

    # Nochmal speichern mit Haken: keine Änderung, normale Rückkehr.
    resp = client.post(f"/edit/{s['id']}", data=dict(form, eingezogen='1'))
    assert resp.headers['Location'].endswith('/')

    # Haken raus: wieder im Umlauf, zurück in die Mappe (unterbrochen).
    resp = client.post(f"/edit/{s['id']}", data=form)
    assert resp.headers['Location'].endswith(f"/?zurueck={s['id']}")
    x = client.get('/scheine').get_json()[0]
    assert x['status'] == 'zurueckgegeben' and x['fach'] == s['fach']


def test_bearbeiten_ohne_haken_feld_laesst_status(client):
    create_schein(client, '8302')
    s = client.get('/scheine').get_json()[0]
    client.put(f"/status/{s['id']}", json={'status': 'eingezogen'})
    # Formular ohne eingezogen_form (z. B. alte Seite im Browser): Status bleibt.
    client.post(f"/edit/{s['id']}", data={'personen': '2', 'vorgang': '10'})
    assert client.get('/scheine').get_json()[0]['status'] == 'eingezogen'


def test_version_in_einstellungen(client):
    version_modul._version_cache = None
    info = app_module.version_info()
    assert set(info) == {'version', 'commit', 'stand', 'aktualisiert'}
    # Auf der Anmeldeseite, ohne Passwort.
    html = client.get('/login').get_data(as_text=True)
    assert 'Erstellt mit KI' in html and '/static/ki.svg' in html
    if info['version']:
        assert f"Version {info['version']}" in html
    if info['aktualisiert']:
        assert f"letztes Update {info['aktualisiert']}" in html
    assert 'built-in method' not in html


def test_keine_doppelten_style_attribute():
    # Zweites style= ignoriert der Browser (so war das Reinigen-Symbol zu klein).
    import re, pathlib
    root = pathlib.Path(app_module.__file__).parent
    for f in list((root / 'templates').glob('*.html')) + list((root / 'static').glob('*.js')):
        assert not re.search(r'style="[^"]*"[^>]*style="', f.read_text(encoding='utf-8')), f.name


def test_ssd_kopie_klappt_ohne_chmod(tmp_path, monkeypatch):
    # exFAT: chmod schlägt fehl, Kopie und Zeitstempel sollen trotzdem klappen.
    quelle = tmp_path / 'a.db'; quelle.write_text('x')
    os.utime(quelle, (1_700_000_000, 1_700_000_000))
    def kein_chmod(*a, **k):
        raise PermissionError('Operation not permitted')
    monkeypatch.setattr(app_module.shutil, 'copystat', kein_chmod)
    ziel = tmp_path / 'b.db'
    app_module.auf_ssd_kopieren(str(quelle), str(ziel))
    assert ziel.read_text() == 'x'
    assert int(os.path.getmtime(ziel)) == 1_700_000_000


def test_alter_text():
    td = app_module.timedelta
    assert app_module.alter_text(td(seconds=20)) == 'gerade eben'
    assert app_module.alter_text(td(minutes=5)) == 'vor 5 Min.'
    assert app_module.alter_text(td(hours=3, minutes=10)) == 'vor 3 Std.'
    assert app_module.alter_text(td(hours=30)) == 'vor 1 Tag'
    assert app_module.alter_text(td(days=4)) == 'vor 4 Tagen'


def test_pdf_jetzt_meldet_backup_ssd(client, tmp_path, monkeypatch):
    erzeugt = []
    def aufraeumen(data):
        for name in erzeugt:
            for ordner in (app_module.app.static_folder, str(tmp_path)):
                pfad = os.path.join(ordner, name)
                if os.path.exists(pfad):
                    os.remove(pfad)
    # Keine SSD eingerichtet
    monkeypatch.setattr(core, 'BACKUP_DIR', None)
    data = client.post('/generate_pdf_now').get_json()
    erzeugt.append(data['filename'])
    assert data['extern'] is None
    # SSD nicht erreichbar
    monkeypatch.setattr(core, 'BACKUP_DIR', str(tmp_path / 'fehlt'))
    data = client.post('/generate_pdf_now').get_json()
    assert data['extern'] is False and 'nicht erreichbar' in data['extern_error']
    # SSD da
    monkeypatch.setattr(core, 'BACKUP_DIR', str(tmp_path))
    data = client.post('/generate_pdf_now').get_json()
    assert data['extern'] is True and (tmp_path / data['filename']).exists()
    aufraeumen(data)


def test_papierkorb_leeren_nur_angemeldet(client):
    for ae in ('7401', '7402'):
        create_schein(client, ae)
    for s in client.get('/scheine').get_json():
        client.delete(f"/delete/{s['id']}")
    assert len(papierkorb_ids()) == 2
    assert client.post('/papierkorb/leeren').status_code in (302, 401, 403)
    assert len(papierkorb_ids()) == 2
    login(client)
    assert 'Papierkorb leeren' in client.get('/einstellungen').get_data(as_text=True)
    resp = client.post('/papierkorb/leeren')
    assert resp.status_code == 200 and resp.get_json()['anzahl'] == 2
    assert papierkorb_ids() == []


def test_notfall_ohne_login_nach_ort_und_summen(client):
    create_schein(client, '100', ort='Block 10', personen='3', telefonnummer='0171 111')
    create_schein(client, '101', ort='Block 2', personen='2', firma='Muster GmbH')
    create_schein(client, '102', ort='Block 2', personen='4')
    create_schein(client, '103', ort='', personen='1')
    create_schein(client, '104', ort='Block 2', personen='9')
    # Unterbrochene Scheine gehören nicht auf die Notfallliste.
    with app_module.app.app_context():
        weg = app_module.Arbeitsschein.query.filter_by(ae_nummer='104').first().id
    client.put(f'/status/{weg}', json={'status': 'zurueckgegeben'})

    with app_module.app.app_context():
        daten = app_module.notfall_daten()
    assert [g['ort'] for g in daten['gruppen']] == ['Block 2', 'Block 10', 'Ohne Ort']
    assert [g['personen'] for g in daten['gruppen']] == [6, 3, 1]
    assert daten['scheine'] == 4
    assert daten['personen'] == 10

    resp = client.get('/notfall')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Aktuell 10 Personen' in html
    assert 'auf 4 Scheinen' in html
    assert '0171 111' in html
    assert 'Muster GmbH' in html
    assert '>104<' not in html


def test_notfall_knopf_in_kopfzeile(client):
    for pfad in ('/', '/uebersicht', '/login'):
        html = client.get(pfad).get_data(as_text=True)
        assert 'href="/notfall"' in html, pfad


def test_notfall_leer(client):
    html = client.get('/notfall').get_data(as_text=True)
    assert 'Aktuell 0 Personen auf 0 Scheinen' in ' '.join(html.split())
    assert 'kein Arbeitsschein ausgegeben' in html


def test_login_ohne_passwort_hash_im_kioskbetrieb(client, monkeypatch):
    # Am Kiosk (kein Debug/Test) gilt das Entwicklerpasswort "test" nicht.
    monkeypatch.setattr(core, 'ADMIN_PASSWORD_HASH', None)
    monkeypatch.setitem(app_module.app.config, 'TESTING', False)
    monkeypatch.setattr(app_module.app, 'debug', False)
    resp = client.post('/login', data={'password': 'test'})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'kein Passwort eingerichtet' in html
    assert 'hash_password.py' in html
    assert client.get('/einstellungen').status_code == 302


def test_backup_ruecksicherung(client, tmp_path, monkeypatch, clean_backups):
    import backup_pruefen
    create_schein(client, '4711', ort='Block 3')
    create_schein(client, '4712', ort='Kesselhaus')
    monkeypatch.setattr(core, 'BACKUP_DIR', None)
    with app_module.app.app_context():
        backup = app_module.backup_database()['local']
        live = app_module.get_db_path()

    ausgabe = []
    assert backup_pruefen.pruefen(backup, live, ausgabe.append) == []
    text = '\n'.join(ausgabe)
    assert 'AE 4711' in text and 'AE 4712' in text

    # Wie eine echte Rücksicherung: Backup in eine neue Datenbank kopieren und
    # mit der App öffnen. Die Scheine müssen wieder da sein.
    import shutil, sqlite3
    ziel = tmp_path / 'zurueck.db'
    shutil.copyfile(backup, ziel)
    con = sqlite3.connect(ziel)
    aes = sorted(r[0] for r in con.execute('SELECT ae_nummer FROM arbeitsschein'))
    con.close()
    assert aes == ['4711', '4712']


def test_backup_pruefen_erkennt_kaputte_datei(tmp_path):
    import backup_pruefen
    kaputt = tmp_path / 'scheine_2026-01-01_030000.db'
    kaputt.write_bytes(b'das ist keine Datenbank' * 100)
    probleme = backup_pruefen.pruefen(str(kaputt), str(tmp_path / 'fehlt.db'), lambda *_: None)
    assert probleme


def test_schichtplan_wie_pdf():
    from datetime import datetime as dt
    s = app_module.aktuelle_schicht
    # Do 10.12.2026 (Spalte 25): Früh Grün, Spät Blau, Nacht Gelb.
    assert s(dt(2026, 12, 10, 6, 0))['gruppe'] == 4
    assert s(dt(2026, 12, 10, 13, 59))['gruppe'] == 4
    assert s(dt(2026, 12, 10, 14, 0))['gruppe'] == 1
    assert s(dt(2026, 12, 10, 22, 0))['gruppe'] == 2
    assert s(dt(2026, 12, 11, 5, 59))['gruppe'] == 2   # Nacht vom Vortag
    # Do 01.01.2026 (Spalte 18): Früh Rot.
    assert s(dt(2026, 1, 1, 8, 0))['farbe'] == 'Rot'
    # Mo 12.01.2026 (Spalte 1): Früh Gelb, Spät Rot, Nacht Grün.
    assert [s(dt(2026, 1, 12, h))['gruppe'] for h in (6, 14, 22)] == [2, 3, 4]
    # Sonntag 12 Stunden, So 18.01.2026 (Spalte 7): 06-18 Grün, 18-06 Gelb.
    assert s(dt(2026, 1, 18, 17, 59))['gruppe'] == 4
    assert s(dt(2026, 1, 18, 18, 0))['gruppe'] == 2
    assert s(dt(2026, 1, 19, 5, 0))['gruppe'] == 2
    assert s(dt(2026, 1, 19, 6, 0))['gruppe'] == 3   # Mo Spalte 8: Früh Rot
    # Rhythmus: 28 Tage später gleich, jede Gruppe gleich viele Stunden im Dienst.
    assert s(dt(2027, 3, 4, 15))['gruppe'] == s(dt(2027, 4, 1, 15))['gruppe']
    from collections import Counter
    stunden = Counter()
    for tag in app_module.SCHICHT_RHYTHMUS:
        grenzen = [b for b, _ in tag] + [30]
        for (b, g), ende in zip(tag, grenzen[1:]):
            stunden[g] += ende - b
    assert set(stunden.values()) == {168}


def test_schicht_route(client):
    data = client.get('/schicht').get_json()
    assert data['gruppe'] in (1, 2, 3, 4)
    assert data['hex'].startswith('#')


# ---- Fehler aus externem Review (Dezember 2026) ----

def test_id_eines_geloeschten_scheins_wird_nicht_neu_vergeben(client):
    create_schein(client, '111')
    with app_module.app.app_context():
        alt = app_module.Arbeitsschein.query.filter_by(ae_nummer='111').first().id
    assert client.delete(f'/delete/{alt}').status_code == 200
    create_schein(client, '222')
    with app_module.app.app_context():
        neu = app_module.Arbeitsschein.query.filter_by(ae_nummer='222').first().id
    assert neu != alt
    # Eine alte Ansicht, die noch die ID von AE 111 hat, ändert nicht AE 222.
    assert client.put(f'/status/{alt}', json={'status': 'zurueckgegeben'}).status_code == 404
    with app_module.app.app_context():
        assert app_module.db.session.get(app_module.Arbeitsschein, neu).status == 'ausgegeben'


def test_alte_datenbank_wird_auf_autoincrement_umgebaut(tmp_path, monkeypatch):
    import sqlite3
    db_file = tmp_path / 'alt.db'
    con = sqlite3.connect(db_file)
    # Schema wie vor dem Umbau (ohne AUTOINCREMENT, in_arbeit_seit nachgerüstet).
    con.executescript("""
        CREATE TABLE arbeitsschein (
            id INTEGER NOT NULL, ae_nummer VARCHAR(20) NOT NULL, personen INTEGER,
            firma VARCHAR(100), ort VARCHAR(100), telefonnummer VARCHAR(20), fach INTEGER,
            beschreibung VARCHAR(200), ausgabedatum DATETIME, rueckgabedatum DATETIME,
            status VARCHAR(20), bemerkung VARCHAR(500), vorgang INTEGER,
            PRIMARY KEY (id), CONSTRAINT _ae_vorgang_uc UNIQUE (ae_nummer, vorgang));
        ALTER TABLE arbeitsschein ADD COLUMN in_arbeit_seit DATETIME;
        INSERT INTO arbeitsschein (id, ae_nummer, vorgang, fach, status, ort)
            VALUES (1, '111', 10, 1, 'ausgegeben', 'Block 3'), (2, '222', 10, 2, 'ausgegeben', NULL);
        DELETE FROM arbeitsschein WHERE id = 2;
    """)
    con.commit(); con.close()

    with app_module.app.app_context():
        monkeypatch.setattr(migrationen, 'get_db_path', lambda: str(db_file))
        app_module.autoincrement_nachruesten()

    con = sqlite3.connect(db_file)
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='arbeitsschein'").fetchone()[0]
    assert 'AUTOINCREMENT' in sql.upper()
    assert con.execute("SELECT ae_nummer, ort FROM arbeitsschein").fetchall() == [('111', 'Block 3')]
    con.execute("INSERT INTO arbeitsschein (ae_nummer, vorgang) VALUES ('333', 10)")
    con.execute("INSERT INTO arbeitsschein (ae_nummer, vorgang) VALUES ('444', 10)")
    ids = [r[0] for r in con.execute("SELECT id FROM arbeitsschein ORDER BY id")]
    # ID 2 war schon vor dem Umbau frei; ab jetzt merkt sich SQLite die höchste je vergebene ID.
    assert ids == [1, 2, 3]
    con.execute("DELETE FROM arbeitsschein WHERE id = 3")
    con.execute("INSERT INTO arbeitsschein (ae_nummer, vorgang) VALUES ('555', 10)")
    assert con.execute("SELECT id FROM arbeitsschein WHERE ae_nummer='555'").fetchone()[0] == 4
    # Eindeutigkeit AE + Vorgang gilt weiter.
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO arbeitsschein (ae_nummer, vorgang) VALUES ('111', 10)")
    con.close()
    assert (tmp_path / 'scheine_vor_id_umbau.db').exists()


def test_status_doppelt_gesendet_setzt_zeit_nicht_neu(client):
    create_schein(client, '4711')
    with app_module.app.app_context():
        sid = app_module.Arbeitsschein.query.filter_by(ae_nummer='4711').first().id
    client.put(f'/status/{sid}', json={'status': 'zurueckgegeben'})
    with app_module.app.app_context():
        erst = app_module.db.session.get(app_module.Arbeitsschein, sid).rueckgabedatum
    import time; time.sleep(0.05)
    assert client.put(f'/status/{sid}', json={'status': 'zurueckgegeben'}).status_code == 200
    with app_module.app.app_context():
        assert app_module.db.session.get(app_module.Arbeitsschein, sid).rueckgabedatum == erst
    # Wieder in Arbeit, dann doppelt: in_arbeit_seit bleibt beim ersten Mal.
    client.put(f'/status/{sid}', json={'status': 'in arbeit'})
    with app_module.app.app_context():
        seit = app_module.db.session.get(app_module.Arbeitsschein, sid).in_arbeit_seit
    time.sleep(0.05)
    client.put(f'/status/{sid}', json={'status': 'in arbeit'})
    with app_module.app.app_context():
        assert app_module.db.session.get(app_module.Arbeitsschein, sid).in_arbeit_seit == seit


def test_abgebrochene_ssd_kopie_hinterlaesst_kein_gueltiges_backup(client, tmp_path, monkeypatch, clean_backups):
    ssd = tmp_path / 'ssd'
    ssd.mkdir()
    monkeypatch.setattr(core, 'BACKUP_DIR', str(ssd))
    create_schein(client, '4711')

    echt = app_module.shutil.copyfile

    def halb_kopieren(quelle, ziel):
        # SSD wird mitten im Kopieren abgezogen: nur die Hälfte kommt an.
        with open(quelle, 'rb') as q, open(ziel, 'wb') as z:
            daten = q.read()
            z.write(daten[:len(daten) // 2])
        return ziel

    monkeypatch.setattr(app_module.shutil, 'copyfile', halb_kopieren)
    with app_module.app.app_context():
        ergebnis = app_module.backup_database()
    assert ergebnis['external'] is False
    assert ergebnis['external_error']
    assert list(ssd.iterdir()) == []          # keine .db und kein .tmp-Rest
    with app_module.app.app_context():
        assert app_module.backup_status()['extern'] is None

    monkeypatch.setattr(app_module.shutil, 'copyfile', echt)
    with app_module.app.app_context():
        ergebnis = app_module.backup_database()
    assert ergebnis['external'] is True
    dateien = [p.name for p in ssd.iterdir()]
    assert len(dateien) == 1 and dateien[0].endswith('.db')
    assert app_module.datenbank_ok(str(ssd / dateien[0]))


# ---- Nachprüfung des externen Reviews ----

def test_einziehen_beim_bearbeiten_behaelt_unterbrechungszeit(client):
    create_schein(client, '4711', ort='Block 3')
    with app_module.app.app_context():
        s = app_module.Arbeitsschein.query.filter_by(ae_nummer='4711').first()
        sid = s.id
    client.put(f'/status/{sid}', json={'status': 'zurueckgegeben'})
    with app_module.app.app_context():
        unterbrochen = app_module.db.session.get(app_module.Arbeitsschein, sid).rueckgabedatum
    import time; time.sleep(0.05)
    resp = client.post(f'/edit/{sid}', data={'ae_nummer': '4711', 'vorgang': '10', 'personen': '1',
                                             'ort': 'Block 3', 'eingezogen_form': '1', 'eingezogen': '1'})
    assert resp.status_code == 302
    with app_module.app.app_context():
        s = app_module.db.session.get(app_module.Arbeitsschein, sid)
        assert s.status == 'eingezogen'
        assert s.rueckgabedatum == unterbrochen


def test_aufraeumen_loescht_keine_laufende_kopie(tmp_path):
    laufend = tmp_path / 'scheine_2026-12-15_030000.db.tmp'
    laufend.write_bytes(b'x')
    alt = tmp_path / 'uebersicht_2026-12-01.pdf.tmp'
    alt.write_bytes(b'x')
    vor_zwei_stunden = app_module.datetime.now().timestamp() - 7200
    os.utime(alt, (vor_zwei_stunden, vor_zwei_stunden))
    app_module.alte_tmp_entfernen(str(tmp_path))
    assert laufend.exists()
    assert not alt.exists()


def test_pdf_kopie_wartet_auf_laufendes_backup(client, tmp_path, monkeypatch):
    import threading
    ssd = tmp_path / 'ssd'
    ssd.mkdir()
    monkeypatch.setattr(core, 'BACKUP_DIR', str(ssd))
    pdf = tmp_path / 'uebersicht_2026-12-15.pdf'
    pdf.write_bytes(b'%PDF-1.4 test')
    ergebnis = {}
    with app_module.sicherung_lock:          # Backup läuft gerade
        t = threading.Thread(target=lambda: ergebnis.update(app_module.copy_pdf_to_backup_dir(str(pdf))))
        t.start()
        t.join(0.3)
        assert t.is_alive()                  # PDF-Kopie wartet
    t.join(5)
    assert ergebnis['extern'] is True
