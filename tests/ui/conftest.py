"""Oberflächentests: echte App im Browser, bedient wie am Kiosk.

Die App läuft in einem Thread mit einer leeren Testdatenbank. Der Browser ist
Chromium im Hochformat 1080 x 1920 mit Touch. Der Scanner wird wie im echten
Betrieb als Tastatur nachgestellt: Ziffern schnell hintereinander, dann Enter.

Ohne Playwright (z. B. am Kiosk) werden diese Tests übersprungen.
    pip install -r requirements-ui.txt && python -m playwright install chromium
"""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault('AE_SCHEDULER', '0')

sync_api = pytest.importorskip('playwright.sync_api')

import app as app_module  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402


@pytest.fixture(scope='session')
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture()
def server(tmp_path):
    """App mit eigener, leerer Datenbank auf einem freien Port."""
    uri = 'sqlite:///' + str(tmp_path / 'ui.db')
    flask_app, db = app_module.app, app_module.db
    flask_app.config['TESTING'] = True
    flask_app.config['SQLALCHEMY_DATABASE_URI'] = uri
    with flask_app.app_context():
        db.session.remove()
        engines = db._app_engines[flask_app]
        alt = engines.get(None)
        options = {'url': uri, 'echo': False}
        db._apply_driver_defaults(options, flask_app)
        engines[None] = db._make_engine(None, options, flask_app)
        if alt is not None:
            alt.dispose()
        db.create_all()
    srv = make_server('127.0.0.1', 0, flask_app, threaded=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f'http://127.0.0.1:{srv.server_port}'
    srv.shutdown()
    with flask_app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def page(browser, server):
    """Kiosk-Bildschirm: Hochformat, Touch, deutsche Sprache. Am Ende darf es
    keinen JavaScript-Fehler und keine Serverfehler-Antwort gegeben haben."""
    ctx = browser.new_context(viewport={'width': 1080, 'height': 1920}, has_touch=True,
                              locale='de-DE', timezone_id='Europe/Berlin', base_url=server)
    pg = ctx.new_page()
    fehler = []
    pg.on('pageerror', lambda e: fehler.append(f'JS-Fehler: {e}'))
    pg.on('response', lambda r: fehler.append(f'{r.status} {r.url}') if r.status >= 500 else None)
    pg.set_default_timeout(5000)
    yield pg
    ctx.close()
    assert not fehler, fehler


@pytest.fixture()
def schein_anlegen(server):
    """Legt einen Schein direkt in der Datenbank an, gibt seine ID zurück."""
    def anlegen(ae, vorgang=10, fach=None, status='ausgegeben', ort='Block 3', personen=2, firma='Testfirma'):
        with app_module.app.app_context():
            s = app_module.Arbeitsschein(
                ae_nummer=str(ae), vorgang=vorgang, fach=fach or app_module.get_next_fach(),
                status=status, ort=ort, personen=personen, firma=firma)
            app_module.db.session.add(s)
            app_module.db.session.commit()
            return s.id
    return anlegen


class _Lesen:
    """Liest den Stand der Datenbank, um das Ergebnis einer Bedienung zu prüfen."""

    def schein(self, id_):
        with app_module.app.app_context():
            s = app_module.db.session.get(app_module.Arbeitsschein, id_)
            if s is not None:
                app_module.db.session.expunge(s)
            return s

    def scheine(self):
        with app_module.app.app_context():
            alle = app_module.Arbeitsschein.query.all()
            for s in alle:
                app_module.db.session.expunge(s)
            return alle


@pytest.fixture()
def lesen(server):
    return _Lesen()
