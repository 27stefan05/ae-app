// Gemeinsame Bausteine aller Seiten: Meldungen, Rückgängig, Löschen-Dialog,
// Dauer-Anzeige, automatisches Zuklappen, Reinigungsmodus, Kopfzeile.
// Vorher in templates/base.html. Einstellungen aus window.aeConfig.
// Meldung im App-Stil statt alert(). Ein offenes Fenster wird vorher
// geschlossen, damit nicht zwei Fenster übereinander liegen.
window.aeMessage = function (text, title) {
    var el = document.getElementById('aeMessageModal');
    document.getElementById('aeMessageTitle').textContent = title || 'Hinweis';
    document.getElementById('aeMessageText').textContent = text;
    var open = document.querySelector('.modal.show');
    var show = function () { bootstrap.Modal.getOrCreateInstance(el).show(); };
    if (open && open !== el) {
        open.addEventListener('hidden.bs.modal', show, { once: true });
        bootstrap.Modal.getOrCreateInstance(open).hide();
    } else {
        show();
    }
};

// Inhalt des Löschen-Fensters (Start und Übersicht): welcher Schein, in
// welcher Mappe er liegt und ob die Mappe danach frei wird.
window.aeFillDeleteDialog = function (body, schein, alle) {
    function el(tag, cls, text) {
        var node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }
    var andere = alle.filter(function (s) {
        return String(s.ae_nummer) === String(schein.ae_nummer) && s.id !== schein.id;
    }).map(function (s) { return s.vorgang; }).sort(function (a, b) { return a - b; });

    body.textContent = '';
    body.appendChild(el('div', 'dlg-ae', 'AE ' + schein.ae_nummer));
    var chips = el('div', 'dlg-chips');
    chips.appendChild(el('span', '', 'Vorgang ' + schein.vorgang));
    body.appendChild(chips);
    body.appendChild(el('p', 'text-body-secondary mt-3 mb-1', 'Der Schein ist in'));
    body.appendChild(el('div', 'fs-4', 'Mappe'));
    body.appendChild(el('div', 'mappe-number', schein.fach));
    body.appendChild(el('p', 'mt-2 mb-3', andere.length
        ? 'Vorgang ' + andere.join(', ') + (andere.length > 1 ? ' bleiben' : ' bleibt') + ' in der Mappe.'
        : 'Die Mappe wird danach frei.'));
    body.appendChild(el('p', 'text-body-secondary small mb-0', 'Danach 10 Sekunden lang rückgängig zu machen, 30 Tage lang über den Papierkorb in den Einstellungen.'));
};

// Nach dem Löschen 10 Sekunden lang "Rückgängig" anbieten.
// Der Server hält gelöschte Scheine dafür kurz vor (/restore/<token>).
window.aeOfferUndo = (function () {
    var UNDO_MS = 10000;
    var timer = null;
    // Mehrere Scheine kurz nacheinander gelöscht: alle lassen sich zurückholen.
    var pending = [];

    function post(token) {
        return fetch('/restore/' + encodeURIComponent(token), { method: 'POST' }).then(function (res) {
            return res.json()
                .catch(function () { return {}; })
                .then(function (data) { return { ok: res.ok, data: data }; });
        });
    }

    return function (token, text, onRestored) {
        var el = document.getElementById('undoToast');
        var btn = document.getElementById('undoToastBtn');
        var toast = bootstrap.Toast.getOrCreateInstance(el);
        function close() {
            pending = [];
            toast.hide();
        }

        pending.push(token);
        document.getElementById('undoToastText').textContent =
            pending.length > 1 ? pending.length + ' Scheine gelöscht' : text;
        btn.disabled = false;
        btn.onclick = function () {
            btn.disabled = true;
            if (timer) clearTimeout(timer);
            var errors = [];
            var restored = 0;
            function next() {
                if (!pending.length) {
                    close();
                    if (restored && onRestored) onRestored();
                    if (errors.length) window.aeMessage(errors.join(' '), 'Rückgängig nicht möglich');
                    return;
                }
                post(pending[0]).then(function (result) {
                    pending.shift();
                    if (result.ok) restored += 1;
                    else errors.push(result.data.error || 'Wiederherstellen fehlgeschlagen.');
                    next();
                }).catch(function () {
                    // Keine Antwort vom Server: Hinweis stehen lassen, nochmal versuchen können.
                    btn.disabled = false;
                    if (restored && onRestored) onRestored();
                    timer = setTimeout(close, UNDO_MS);
                    window.aeMessage('Keine Antwort vom Server. Bitte noch einmal auf Rückgängig tippen.', 'Rückgängig');
                });
            }
            next();
        };
        if (timer) clearTimeout(timer);
        timer = setTimeout(close, UNDO_MS);
        toast.show();
    };
})();

(function () {
    var btn = document.getElementById('themeToggle');
    var label = document.getElementById('themeToggleLabel');
    var icon = document.getElementById('themeIcon');
    var hint = document.getElementById('themeHint');
    var timer = null;

    function paint(state) {
        var dark = state.theme === 'dark';
        document.documentElement.setAttribute('data-bs-theme', dark ? 'dark' : 'light');
        if (label) label.textContent = dark ? 'Hell' : 'Dunkel';
        // Mond im hellen, Sonne im dunklen Modus (Uniper-Symbole).
        var sonne = document.getElementById('themeIconSonne');
        if (icon) icon.classList.toggle('d-none', dark);
        if (sonne) sonne.classList.toggle('d-none', !dark);
        if (hint) hint.textContent = window.aeTheme.hint(state);
        if (btn) {
            btn.setAttribute('aria-pressed', dark ? 'true' : 'false');
            btn.setAttribute('aria-label', dark ? 'Helles Design einschalten' : 'Dunkles Design einschalten');
        }
    }

    function tick() {
        var now = new Date();
        var state = window.aeTheme.resolve(now);
        paint(state);
        if (timer) clearTimeout(timer);
        var wait = Math.max(1000, state.until.getTime() - now.getTime() + 500);
        timer = setTimeout(tick, Math.min(wait, 60000));
    }

    tick();
    if (btn) {
        btn.addEventListener('click', function () {
            var now = new Date();
            var current = window.aeTheme.resolve(now).theme;
            var next = current === 'dark' ? 'light' : 'dark';
            window.aeTheme.setManual(next, now);
            tick();
        });
    }
})();

// Hoehe von Kopfzeile + Tabs fuer angeheftete Teile darunter (Startseite).
(function () {
    var top = document.getElementById('aeTop');
    if (!top) return;
    function setHeight() {
        document.documentElement.style.setProperty('--ae-top-h', top.offsetHeight + 'px');
    }
    setHeight();
    if (window.ResizeObserver) new ResizeObserver(setHeight).observe(top);
    window.addEventListener('resize', setHeight);
})();

// "Seit wann draußen": Text und Markierung für die Karten (Startseite,
// Übersicht). Einstellung in den Einstellungen, Text läuft jede Minute mit.
window.aeDauer = window.aeConfig.dauer;
(function () {
    function text(iso) {
        var min = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));
        if (min < 1) return 'gerade eben';
        if (min < 60) return 'seit ' + min + ' Min.';
        var std = Math.floor(min / 60);
        if (std < 24) return 'seit ' + std + ' Std.';
        var tage = Math.floor(std / 24);
        return tage === 1 ? 'seit 1 Tag' : 'seit ' + tage + ' Tagen';
    }
    // Farbstufe nach Dauer: die höchste erreichte zählt (0 = Stufe aus).
    var STUFEN = ['rot', 'orange', 'gelb'];
    function stufe(iso, aktiv) {
        if (!aktiv) return '';
        var std = (Date.now() - new Date(iso).getTime()) / 3600000;
        for (var i = 0; i < STUFEN.length; i++) {
            var ab = window.aeDauer[STUFEN[i]];
            if (ab > 0 && std >= ab) return STUFEN[i];
        }
        return '';
    }
    function setzeStufe(el, name) {
        STUFEN.forEach(function (n) { el.classList.toggle('ae-seit-' + n, n === name); });
    }
    // HTML für eine Karte; leer, wenn ausgeschaltet oder ohne Datum.
    window.aeSeitHtml = function (s) {
        // seit: aktiv ab dem letzten In-Arbeit-Setzen, unterbrochen ab der Unterbrechung.
        var seit = s.seit || s.ausgabedatum;
        if (!window.aeDauer.an || !seit) return '';
        var aktiv = s.status === 'ausgegeben' || s.status === 'in arbeit';
        var st = stufe(seit, aktiv);
        return '<span class="ae-seit' + (st ? ' ae-seit-' + st : '') +
            '" data-seit="' + seit + '" data-aktiv="' + (aktiv ? 1 : 0) + '">' +
            text(seit) + '</span>';
    };
    setInterval(function () {
        document.querySelectorAll('[data-seit]').forEach(function (el) {
            el.textContent = text(el.dataset.seit);
            setzeStufe(el, stufe(el.dataset.seit, el.dataset.aktiv === '1'));
        });
    }, 60000);
})();

// Von Hand aufgeklappte Karten (Startseite, Übersicht) nach einer Minute
// wieder zuklappen. zuklappen() entscheidet selbst, ob die Karte zu geht
// (bei einer Suche bleiben die Treffer offen).
window.aeSpaeterZuklappen = (function () {
    var ZUKLAPPEN_MS = 60000;
    var timer = {};
    return function (ae, zuklappen) {
        clearTimeout(timer[ae]);
        if (!zuklappen) { delete timer[ae]; return; }   // von Hand zugeklappt
        timer[ae] = setTimeout(function () {
            delete timer[ae];
            zuklappen();
        }, ZUKLAPPEN_MS);
    };
})();

// Rückmeldung nach "Jetzt PDF erzeugen": ob das PDF auch auf der
// Backup-SSD liegt. Schreibt den Text in das übergebene Element.
window.aePdfSsdHinweis = function (el, data) {
    if (!el) return;
    el.className = 'small mt-2 fw-semibold';
    if (data.extern === true) {
        el.textContent = 'PDF erstellt und auf die Backup-SSD kopiert.';
        el.classList.add('text-success');
    } else if (data.extern === false) {
        el.textContent = 'PDF erstellt, aber nicht auf die Backup-SSD kopiert: ' +
            (data.extern_error || 'unbekannter Fehler') + '.';
        el.classList.add('text-danger');
    } else {
        el.textContent = 'PDF erstellt (keine Backup-SSD eingerichtet).';
        el.classList.add('text-body-secondary');
    }
};

// Reinigungsmodus: 30 Sekunden lang schluckt ein schwarzer Vorhang jede
// Beruehrung und jeden Tastendruck. Kein Knopf zum vorzeitigen Beenden,
// den wuerde man beim Wischen treffen. Liegt am Ende noch ein Finger auf
// dem Display, bleibt der Vorhang, bis er weg ist, sonst wuerde das
// Loslassen etwas darunter antippen.
(function () {
    var CLEAN_SECONDS = 30;
    var btn = document.getElementById('cleanButton');
    var overlay = document.getElementById('cleanOverlay');
    var count = document.getElementById('cleanCount');
    var bar = document.getElementById('cleanBar');
    if (!btn || !overlay) return;
    var active = false;
    var endAt = 0;
    var timer = null;
    var pointersDown = 0;

    function swallow(e) {
        if (!active) return;
        e.preventDefault();
        e.stopImmediatePropagation();
    }

    function finish() {
        // Erst wenn der Finger weg ist. Geht ein Loslassen verloren,
        // gibt der Vorhang nach 10 Sekunden Nachlauf trotzdem frei.
        if (pointersDown > 0 && Date.now() < endAt + 10000) return;
        active = false;
        clearInterval(timer);
        overlay.classList.remove('show');
        overlay.setAttribute('aria-hidden', 'true');
    }

    function update() {
        var left = Math.max(0, endAt - Date.now());
        count.textContent = Math.ceil(left / 1000);
        bar.style.transform = 'scaleX(' + (left / (CLEAN_SECONDS * 1000)) + ')';
        if (left <= 0) finish();
    }

    function start() {
        if (window.aeHideKeyboard) window.aeHideKeyboard();
        if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
        active = true;
        pointersDown = 0;
        endAt = Date.now() + CLEAN_SECONDS * 1000;
        overlay.classList.add('show');
        overlay.setAttribute('aria-hidden', 'false');
        update();
        clearInterval(timer);
        timer = setInterval(update, 200);
    }

    btn.addEventListener('click', start);
    overlay.addEventListener('pointerdown', function (e) { pointersDown += 1; swallow(e); });
    ['pointerup', 'pointercancel'].forEach(function (type) {
        overlay.addEventListener(type, function (e) {
            pointersDown = Math.max(0, pointersDown - 1);
            swallow(e);
            if (active && pointersDown === 0 && Date.now() >= endAt) {
                // Kurz warten, damit der Klick des Loslassens noch hier landet.
                setTimeout(finish, 300);
            }
        });
    });
    ['click', 'dblclick', 'contextmenu', 'touchstart', 'touchmove', 'touchend', 'wheel', 'mousedown', 'mouseup']
        .forEach(function (type) {
            overlay.addEventListener(type, swallow, { passive: false });
        });
    // Tastatur und Scanner: waehrend der Reinigung nichts durchlassen.
    ['keydown', 'keypress', 'keyup'].forEach(function (type) {
        window.addEventListener(type, swallow, true);
    });
})();

// Enter bestaetigt das aktuell offene Bootstrap-Modal (klickt den
// primaeren Button), damit Popups auch ohne Maus/Touch per Tastatur
// oder Scanner bedienbar sind. Ausnahmen:
// - Fokus auf einem Knopf oder Link (z.B. "Abbrechen"): der reagiert selbst.
// - Seit dem Oeffnen kamen Zeichen, die in kein Feld gingen: das war ein
//   Scan (Ziffern + Enter), keine Bestaetigung. Sonst wuerde ein zweiter
//   Scan den Status des ersten Scheins aendern.
// Reine Hinweisfenster (Mappe, Meldung) schliessen sich bei einem Scan
// und geben ihn an das Suchfeld weiter, damit der naechste Schein nicht
// ins Leere gescannt wird.
var INFO_MODALS = ['mappeModal', 'aeMessageModal', 'eingezogenModal'];
var typedIntoModal = '';
document.addEventListener('shown.bs.modal', function () { typedIntoModal = ''; });
document.addEventListener('keydown', function (e) {
    if (!e.key || e.key.length !== 1 || !document.querySelector('.modal.show')) return;
    var t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
    typedIntoModal += e.key;
}, true);
document.addEventListener('keydown', function(e) {
    if (e.key !== 'Enter') return;
    const openModal = document.querySelector('.modal.show');
    if (!openModal) return;
    if (e.target.closest && e.target.closest('button, a, select')) return;
    if (typedIntoModal) {
        const typed = typedIntoModal;
        typedIntoModal = '';
        e.preventDefault();
        const field = document.getElementById('ae_nummer');
        if (INFO_MODALS.indexOf(openModal.id) >= 0) {
            if (field) {
                openModal.addEventListener('hidden.bs.modal', function () {
                    field.focus();
                    field.value = typed;
                    field.dispatchEvent(new Event('input', { bubbles: true }));
                    field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
                }, { once: true });
            }
            bootstrap.Modal.getOrCreateInstance(openModal).hide();
        }
        return;
    }
    const confirmBtn = openModal.querySelector('.btn-primary, .btn-danger');
    if (confirmBtn) {
        e.preventDefault();
        confirmBtn.click();
    }
});

// Echte Enter-Taste oder Scanner in Formularen mit mehreren Feldern
// (Neuer Schein, Bearbeiten) schickt nicht ab, sonst speichert ein Scan
// einen halben Schein. Formulare mit nur einem Feld (Login) schon.
document.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter') return;
    var t = e.target;
    if (!t || t.tagName !== 'INPUT' || !t.form) return;
    var textTypes = ['text', 'number', 'tel', 'password', 'search', 'email', ''];
    var fields = Array.prototype.filter.call(t.form.elements, function (el) {
        if (el.disabled || el.readOnly) return false;
        return el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && textTypes.indexOf(el.type) >= 0);
    });
    if (fields.length > 1) e.preventDefault();
});

// Seite kommt aus dem Zurueck-Cache des Browsers (z.B. Wischgeste):
// neu laden, sonst ist der Speichern-Knopf noch gesperrt und die Liste alt.
window.addEventListener('pageshow', function (e) {
    if (e.persisted) location.reload();
});

// Nach 10 Minuten ohne Tippen oder Antippen zurueck auf die Startseite.
// Offene Fenster zu, Suchfeld leer. Einstellungen werden dabei abgemeldet.
window.aeIdleMs = 10 * 60 * 1000;
(function () {
    var timer = null;

    function arm() {
        if (timer) clearTimeout(timer);
        timer = setTimeout(window.aeReturnToStart, window.aeIdleMs);
    }

    window.aeReturnToStart = function () {
        if (window.aeHideKeyboard) window.aeHideKeyboard();
        var path = location.pathname;
        if (path === '/einstellungen') {
            location.replace('/logout');
            return;
        }
        if (path !== '/') {
            location.replace('/');
            return;
        }
        window.aeShowMappeAfterClose = null;
        document.querySelectorAll('.modal.show').forEach(function (el) {
            var inst = bootstrap.Modal.getInstance(el);
            if (inst) inst.hide();
        });
        var field = document.getElementById('ae_nummer');
        if (field) {
            field.value = '';
            if (typeof filterListe === 'function') filterListe();
            field.focus();
        }
        arm();
    };

    ['pointerdown', 'keydown', 'input', 'touchstart', 'scroll'].forEach(function (name) {
        document.addEventListener(name, arm, true);
    });
    arm();
})();
