"""Flask-App, Konfiguration aus .env, Datenbank-Objekt und Admin-Passwort."""

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from werkzeug.security import generate_password_hash
import os
import secrets
from dotenv import load_dotenv


# Hauptordner des Projekts (/opt/ae-app): templates/, static/, instance/, .env
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

load_dotenv(os.path.join(ROOT_DIR, '.env'), interpolate=False)

# Name "app" wie vorher (app.py), damit Logs und Sitzungen gleich bleiben.
app = Flask('app', root_path=ROOT_DIR, instance_path=os.path.join(ROOT_DIR, 'instance'))
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(app.instance_path, 'scheine.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

BACKUP_DIR = os.environ.get('BACKUP_DIR')
BACKUP_RETENTION_DAYS = 30

os.makedirs(app.instance_path, exist_ok=True)
secret_key_path = os.path.join(app.instance_path, 'secret_key.txt')
if os.environ.get('SECRET_KEY'):
    app.secret_key = os.environ['SECRET_KEY']
elif os.path.exists(secret_key_path):
    with open(secret_key_path) as f:
        app.secret_key = f.read().strip()
else:
    app.secret_key = secrets.token_hex(32)
    with open(secret_key_path, 'w') as f:
        f.write(app.secret_key)

# Login fuer /einstellungen. Ohne gesetzten Hash ist keine Anmeldung moeglich.
# Das Entwicklerpasswort "test" gilt nur im Debug- und Testbetrieb, nie am Kiosk
# (Gunicorn), damit niemand vor Ort mit dem Standardpasswort hineinkommt.
DEFAULT_ADMIN_PASSWORD_HASH = generate_password_hash('test')
ADMIN_PASSWORD_HASH = os.environ.get('ADMIN_PASSWORD_HASH') or None


def admin_passwort_hash():
    if ADMIN_PASSWORD_HASH:
        return ADMIN_PASSWORD_HASH
    if app.debug or app.testing:
        return DEFAULT_ADMIN_PASSWORD_HASH
    return None

db = SQLAlchemy(app)
migrate = Migrate(app, db)


@app.template_global()
def statisch(name):
    """Adresse einer Datei aus static/ mit ihrem Änderungsdatum (?v=...).
    Nach einem Update holt der Kiosk-Browser so sicher die neue Fassung,
    statt eine alte aus seinem Zwischenspeicher zu nehmen."""
    try:
        stand = int(os.path.getmtime(os.path.join(app.static_folder, name)))
    except OSError:
        stand = 0
    return f'/static/{name}?v={stand}'
